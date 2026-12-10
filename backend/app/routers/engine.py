import hashlib
import json
import random
import secrets
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

from ai_agent import ask_tutor, generate_flashcards, generate_quiz as generate_ai_quiz, write_explanation
from ai_agent.config import FALLBACK_NOT_ENOUGH_MATERIAL, FALLBACK_UNVERIFIED_CITATION
from ai_agent.modules.citation_check import extract_cited_pages
from ai_agent.utils.llm_client import LLMUnavailable
from app import engine
from app.dependencies import get_current_user, require_instructor, get_db
from app.security import format_iso, normalize_email, parse_iso, utc_now
from app.slide_text import MAX_UPLOAD_BYTES, extract_page_text
from app.study_ai import citations_for_answer, get_slide, reload_slides, retrieve_slides

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
MATCH_POOL_SIZE = 30
DEFAULT_MAX_DAILY_MATCHES = 3
DEFAULT_MATCH_QUESTIONS = 5  # Instructor-configurable between 5 and 10

router = APIRouter(tags=["engine"])


def today_vn() -> str:
    return datetime.now(VN_TZ).strftime("%Y-%m-%d")


def _ensure_match_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS match_daily_pools (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_code TEXT NOT NULL,
            pool_date TEXT NOT NULL,
            question_ids_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(course_code, pool_date)
        )
        """
    )
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(active_matches)").fetchall()}
    if "match_date" not in cols:
        conn.execute("ALTER TABLE active_matches ADD COLUMN match_date TEXT")


def get_or_build_daily_match_pool(conn: sqlite3.Connection, course_code: str, pool_date: str) -> list[dict]:
    """Return a 30-question MCQ pool sourced strictly from instructor course_shared slides across all concepts."""
    _ensure_match_tables(conn)

    def _load_existing_mcqs() -> list[dict]:
        rows = conn.execute(
            """
            SELECT q.id, q.stem, q.options_json, q.concept_id, c.label AS concept_label
            FROM questions q
            JOIN concepts c ON c.id = q.concept_id
            JOIN slide_chunks sc ON sc.id = q.chunk_id
            JOIN documents d ON d.id = sc.document_id
            WHERE q.course_code = ?
              AND c.course_code = q.course_code
              AND d.course_code = q.course_code
              AND q.citation_ok = 1
              AND q.question_type = 'mcq'
              AND d.scope = 'course_shared'
              AND d.owner_id IS NULL
            """,
            (course_code,),
        ).fetchall()

        seen_ids: set[int] = set()
        seen_stems: set[str] = set()
        by_concept: dict[str, list[dict]] = {}
        shuffled = [dict(r) for r in rows]
        random.shuffle(shuffled)

        for q in shuffled:
            qid = int(q["id"])
            stem_key = " ".join((q.get("stem") or "").lower().split())
            if qid in seen_ids or not stem_key or stem_key in seen_stems:
                continue
            seen_ids.add(qid)
            seen_stems.add(stem_key)
            by_concept.setdefault(q.get("concept_id") or "general", []).append(q)

        pool: list[dict] = []
        concepts = list(by_concept.keys())
        random.shuffle(concepts)
        while len(pool) < MATCH_POOL_SIZE and any(by_concept.values()):
            for c in concepts:
                if by_concept[c]:
                    pool.append(by_concept[c].pop())
                    if len(pool) == MATCH_POOL_SIZE:
                        break
        return pool

    # 1. Return today's cached pool if it already has at least 5 valid MCQs
    row = conn.execute(
        "SELECT question_ids_json FROM match_daily_pools WHERE course_code = ? AND pool_date = ?",
        (course_code, pool_date),
    ).fetchone()
    if row and row["question_ids_json"]:
        q_ids = [int(x) for x in json.loads(row["question_ids_json"])]
        if len(q_ids) >= 5:
            placeholders = ",".join("?" for _ in q_ids)
            cached_rows = conn.execute(
                f"""
                SELECT q.id, q.stem, q.options_json, q.concept_id, c.label AS concept_label
                FROM questions q
                JOIN concepts c ON c.id = q.concept_id
                WHERE q.id IN ({placeholders}) AND q.citation_ok = 1 AND q.question_type = 'mcq'
                """,
                q_ids,
            ).fetchall()
            by_id = {int(r["id"]): dict(r) for r in cached_rows}
            ordered = [by_id[qid] for qid in q_ids if qid in by_id]
            if len(ordered) >= 5:
                return ordered

    pool_30 = _load_existing_mcqs()

    # 2. If fewer than 30 MCQs exist in `questions`, auto-generate from instructor slide chunks across all concepts
    if len(pool_30) < MATCH_POOL_SIZE:
        concepts = conn.execute(
            "SELECT id, label FROM concepts WHERE course_code = ? ORDER BY id",
            (course_code,),
        ).fetchall()
        chunks = conn.execute(
            """
            SELECT sc.id AS slide_id, sc.page_number AS page, sc.content AS text,
                   d.filename, d.sha256 AS file_hash
            FROM slide_chunks sc
            JOIN documents d ON d.id = sc.document_id
            WHERE d.course_code = ? AND d.scope = 'course_shared' AND d.owner_id IS NULL
            ORDER BY d.id, sc.page_number
            """,
            (course_code,),
        ).fetchall()

        if concepts and chunks:
            needed = MATCH_POOL_SIZE - len(pool_30)
            for i in range(needed):
                topic = concepts[i % len(concepts)]
                chunk = dict(chunks[i % len(chunks)])
                slide_payload = {
                    "slide_id": int(chunk["slide_id"]),
                    "filename": chunk["filename"],
                    "page": int(chunk["page"]),
                    "file_hash": chunk["file_hash"],
                    "text": chunk["text"],
                    "concept": topic["label"],
                }
                try:
                    fresh = reload_slides(conn, course_code, [slide_payload])
                    quiz = generate_ai_quiz(slides=[slide_payload], db_records=fresh)
                    options_json = json.dumps(
                        [{"id": l, "text": f"{l}. {quiz['options'][l]}"} for l in "ABCD"],
                        ensure_ascii=False,
                    )
                    with conn:
                        conn.execute(
                            """
                            INSERT INTO questions (
                                course_code, concept_id, chunk_id, stem, options_json,
                                correct_answer, explanation, cited_sha256, cited_page
                            )
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                course_code,
                                topic["id"],
                                int(chunk["slide_id"]),
                                quiz["question"],
                                options_json,
                                quiz["correct_answer"],
                                quiz["explanation"],
                                chunk["file_hash"],
                                int(quiz["page"]),
                            ),
                        )
                except Exception:
                    break  # Stop AI generation if LLM is offline/rate-limited and use whatever was generated

            pool_30 = _load_existing_mcqs()

    if len(pool_30) >= 5:
        with conn:
            conn.execute(
                """
                INSERT INTO match_daily_pools (course_code, pool_date, question_ids_json)
                VALUES (?, ?, ?)
                ON CONFLICT(course_code, pool_date) DO UPDATE SET question_ids_json = excluded.question_ids_json
                """,
                (course_code, pool_date, json.dumps([int(q["id"]) for q in pool_30])),
            )

    return pool_30

NODE_COORDS = {
    "phys_mem": (100, 210), "paging": (250, 120), "tlb": (420, 90),
    "virtual_mem": (250, 300), "page_faults": (420, 260), "page_repl": (600, 200),
    "pointers": (120, 200), "trees": (300, 120), "avl": (500, 120),
    "graphs": (300, 280), "dag_sort": (500, 280),
    "ip_address": (140, 200), "tcp_handshake": (340, 140), "congestion": (540, 200),
}

def _check_owner(user, student_id: int):
    if user.role != "instructor" and int(user.id) != int(student_id):
        raise HTTPException(status_code=403, detail="You can only view your own records.")

# ---------------- 1. MASTERY GRAPH & STANDING ----------------
@router.get("/mastery/{student_id}")
def get_mastery(student_id: int, course: str = "CSC10007", user=Depends(get_current_user), conn=Depends(get_db)):
    _check_owner(user, student_id)
    c_row = conn.execute("SELECT code, title FROM courses WHERE code = ?", (course,)).fetchone()
    concepts = conn.execute(
        """
        SELECT c.id, c.label, c.description, c.slides, COALESCE(m.p_learn, 0.30) AS bkt
        FROM concepts c
        LEFT JOIN student_mastery m ON m.concept_id = c.id AND m.student_id = ?
        WHERE c.course_code = ?
        """,
        (student_id, course),
    ).fetchall()
    edges = conn.execute(
        """
        SELECT cp.prereq_id AS "from", cp.concept_id AS "to"
        FROM concept_prerequisites cp
        JOIN concepts c ON c.id = cp.concept_id
        WHERE c.course_code = ?
        """,
        (course,),
    ).fetchall()
    edge_list = [{"from": e["from"], "to": e["to"]} for e in edges]
    nodes = []
    for idx, c in enumerate(concepts):
        x, y = NODE_COORDS.get(c["id"], (140 + (idx % 3) * 200, 140 + (idx // 3) * 140))
        nodes.append({
            "id": c["id"],
            "label": c["label"],
            "bkt": round(float(c["bkt"]), 2),
            "x": x,
            "y": y,
            "prereqs": [e["from"] for e in edge_list if e["to"] == c["id"]],
            "slides": c["slides"],
            "desc": c["description"],
        })
    return {
        "title": f"{c_row['code']}: {c_row['title']}" if c_row else course,
        "nodes": nodes,
        "edges": edge_list,
    }

@router.get("/standing/{student_id}")
def get_standing(student_id: int, request: Request, user=Depends(get_current_user), conn=Depends(get_db)):
    _check_owner(user, student_id)
    params = conn.execute("SELECT half_life_days, display_policy FROM model_parameters WHERE id = 1").fetchone()
    half_life = float(params["half_life_days"]) if params else 30.0
    clock = getattr(request.app.state, "clock", None) or utc_now
    now = clock()

    elo_rows = conn.execute("SELECT student_id, elo, updated_at FROM student_elo").fetchall()
    decayed_by_id: dict[int, float] = {}
    for r in elo_rows:
        idle_days = max(0.0, (now - parse_iso(r["updated_at"])).total_seconds() / 86400.0)
        decayed_by_id[int(r["student_id"])] = engine.decay_elo(
            float(r["elo"]), idle_days, half_life_days=half_life
        )

    last_m = conn.execute(
        "SELECT (elo_after - elo_before) AS delta FROM match_history WHERE student_id = ? ORDER BY id DESC LIMIT 1",
        (student_id,),
    ).fetchone()

    if student_id not in decayed_by_id:
        return {
            "elo": 1500,
            "percentile_band": "Top 50%",
            "exact_rank": 1,
            "cohort_size": max(1, len(decayed_by_id)),
            "display_policy": params["display_policy"] if params else "relative",
            "last_delta": round(last_m["delta"]) if last_m else 0,
        }

    my_elo = decayed_by_id[student_id]
    cohort_size = len(decayed_by_id)
    exact_rank = sum(1 for val in decayed_by_id.values() if val > my_elo) + 1
    top_pct = max(1, round(100.0 * exact_rank / cohort_size))
    return {
        "elo": round(my_elo),
        "percentile_band": f"Top {top_pct}%",
        "exact_rank": exact_rank,
        "cohort_size": cohort_size,
        "display_policy": params["display_policy"] if params else "relative",
        "last_delta": round(last_m["delta"]) if last_m else 0,
    }

# ---------------- 2. PRACTICE QUIZ & BKT DIAGNOSIS ----------------
def _quiz_response(item):
    return {
        "item_id": str(item["id"]),
        "concept": item["concept_label"],
        "difficulty": "Slide-Grounded",
        "title": item["stem"],
        "context": f"Grounded in {item['filename']} (p. {item['cited_page']})",
        "choices": json.loads(item["options_json"]),
        "citation": f"{item['filename']} p. {item['cited_page']}",
    }


@router.get("/quiz/generate")
def generate_quiz(concept: str = "", course: str = "CSC10007", user=Depends(get_current_user), conn=Depends(get_db)):
    concept = concept.strip()
    topic = conn.execute(
        """
        SELECT id, label FROM concepts
        WHERE course_code = ? AND (id = ? OR label = ? COLLATE NOCASE)
        """,
        (course, concept, concept),
    ).fetchone()
    if concept and topic is None:
        raise HTTPException(status_code=404, detail="Concept not found in this course.")

    rows = conn.execute(
        """
        SELECT q.id, q.stem, q.options_json, q.cited_page, q.chunk_id, q.concept_id,
               c.label AS concept_label, d.filename
        FROM questions q
        JOIN concepts c ON c.id = q.concept_id
        JOIN slide_chunks sc ON sc.id = q.chunk_id
        JOIN documents d ON d.id = sc.document_id
        WHERE q.course_code = ? AND c.course_code = q.course_code
          AND d.course_code = q.course_code
          AND d.scope = 'course_shared'
          AND d.owner_id IS NULL
          AND q.citation_ok = 1 AND q.question_type = 'mcq'
          AND (q.cited_page, q.cited_sha256) = (sc.page_number, d.sha256)
          AND (? = '' OR q.concept_id = ?)
        """,
        (course, concept, topic["id"] if topic else ""),
    ).fetchall()
    fallback = random.choice(rows) if rows else None
    source = get_slide(conn, course, fallback["chunk_id"]) if fallback else None
    if topic is None and fallback:
        topic = {"id": fallback["concept_id"], "label": fallback["concept_label"]}
    if topic:
        sources = retrieve_slides(conn, course, topic["label"], uploads_only=source is not None)
        if sources:
            source = sources[0]
    if source is None and not concept:
        for candidate in conn.execute("SELECT id, label FROM concepts WHERE course_code = ? ORDER BY id", (course,)):
            sources = retrieve_slides(conn, course, candidate["label"])
            if sources:
                topic, source = candidate, sources[0]
                break
    if source is None:
        raise HTTPException(status_code=404, detail="No verified questions or slide content available for this topic.")

    fresh_records = reload_slides(conn, course, [source])
    try:
        quiz = generate_ai_quiz(slides=[{**source, "concept": topic["label"]}], db_records=fresh_records)
    except RuntimeError:
        if fallback:
            return _quiz_response(fallback)
        raise HTTPException(status_code=503, detail="AI quiz unavailable and no matching saved question exists.") from None

    options_json = json.dumps(
        [{"id": letter, "text": f"{letter}. {quiz['options'][letter]}"} for letter in "ABCD"],
        ensure_ascii=False,
    )
    with conn:
        if get_slide(conn, course, int(source["slide_id"])) != source:
            raise HTTPException(status_code=409, detail="Slide changed while the quiz was being generated. Retry.")
        cursor = conn.execute(
            """
            INSERT INTO questions (
                course_code, concept_id, chunk_id, stem, options_json, correct_answer,
                explanation, cited_sha256, cited_page
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                course, topic["id"], int(source["slide_id"]), quiz["question"], options_json,
                quiz["correct_answer"], quiz["explanation"], source["file_hash"], quiz["page"],
            ),
        )
    return _quiz_response({
        "id": cursor.lastrowid, "concept_label": topic["label"], "stem": quiz["question"],
        "options_json": options_json, "filename": source["filename"], "cited_page": quiz["page"],
    })

class QuizSubmitReq(BaseModel):
    item_id: str = Field(pattern=r"^[0-9]{1,18}$")
    choice: str
    confidence: str = "Low"

@router.post("/quiz/submit")
def submit_quiz(payload: QuizSubmitReq, user=Depends(get_current_user), conn=Depends(get_db)):
    q = conn.execute(
        """
        SELECT q.*, c.label AS concept_label, c.slides, d.filename
        FROM questions q
        JOIN concepts c ON c.id = q.concept_id
        JOIN slide_chunks sc ON sc.id = q.chunk_id
        JOIN documents d ON d.id = sc.document_id
        WHERE q.id = ?
        """,
        (int(payload.item_id),),
    ).fetchone()
    if not q:
        raise HTTPException(status_code=404, detail="Unknown question.")
    if q["question_type"] != "mcq":
        raise HTTPException(status_code=400, detail="Submit this question through a daily set.")
    if payload.choice not in ("A", "B", "C", "D"):
        raise HTTPException(status_code=400, detail="Choose one of A, B, C, or D.")

    now_iso = format_iso(utc_now())
    correct = engine.grade_mcq(payload.choice, q["correct_answer"]) == 1.0
    conf_upper = "HIGH" if payload.confidence.upper() == "HIGH" else "LOW"

    m_row = conn.execute(
        "SELECT p_learn FROM student_mastery WHERE student_id = ? AND concept_id = ?",
        (user.id, q["concept_id"]),
    ).fetchone()
    prior = float(m_row["p_learn"]) if m_row else 0.30
    posterior = round(engine.bkt_update(prior, correct), 2)

    params = conn.execute("SELECT tau_slip, tau_gap FROM model_parameters WHERE id = 1").fetchone()
    tau_slip = float(params["tau_slip"]) if params else 0.70
    tau_gap = float(params["tau_gap"]) if params else 0.50

    with conn:
        cur = conn.execute(
            """
            INSERT INTO answer_logs (student_id, question_id, concept_id, observed_xt, confidence, answered_at, selected_choice)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (user.id, q["id"], q["concept_id"], 1 if correct else 0, conf_upper, now_iso, payload.choice),
        )
        log_id = cur.lastrowid
        conn.execute(
            """
            INSERT INTO student_mastery (student_id, concept_id, p_learn, consecutive_wrong, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(student_id, concept_id) DO UPDATE SET
                p_learn = excluded.p_learn,
                consecutive_wrong = CASE WHEN ? = 1 THEN 0 ELSE student_mastery.consecutive_wrong + 1 END,
                updated_at = excluded.updated_at
            """,
            (user.id, q["concept_id"], posterior, 0 if correct else 1, now_iso, 1 if correct else 0),
        )
        conn.execute(
            "INSERT INTO mastery_history (log_id, student_id, concept_id, pl_before, pl_after) VALUES (?, ?, ?, ?, ?)",
            (log_id, user.id, q["concept_id"], prior, posterior),
        )

    conf_note = (
        ("High confidence matches an accurate answer." if correct else "High confidence with a wrong answer: probable misconception.")
        if conf_upper == "HIGH"
        else ("Low confidence noted; one more confirmation recommended." if correct else "Low confidence with a wrong answer: searching prerequisites.")
    )

    if correct:
        diagnosis = {
            "status": "Mastery Evidence",
            "root_concept": q["concept_label"],
            "confidence_note": conf_note,
            "message": f"Mastery on {q['concept_label']}: {prior:.2f} → {posterior:.2f}.",
        }
    else:
        edge_rows = conn.execute(
            """
            SELECT cp.prereq_id, cp.concept_id
            FROM concept_prerequisites cp
            JOIN concepts c ON c.id = cp.concept_id
            WHERE c.course_code = ?
            """,
            (q["course_code"],),
        ).fetchall()
        anc_ids = engine.ancestors([(r["prereq_id"], r["concept_id"]) for r in edge_rows], q["concept_id"])

        anc_meta: dict[str, sqlite3.Row] = {}
        anc_mastery: dict[str, float] = {}
        if anc_ids:
            placeholders = ",".join("?" for _ in anc_ids)
            anc_rows = conn.execute(
                f"""
                SELECT c.id, c.label, c.slides, COALESCE(m.p_learn, 0.30) AS pl
                FROM concepts c
                LEFT JOIN student_mastery m ON m.concept_id = c.id AND m.student_id = ?
                WHERE c.id IN ({placeholders})
                """,
                (user.id, *anc_ids),
            ).fetchall()
            for row in anc_rows:
                cid = str(row["id"])
                anc_meta[cid] = row
                anc_mastery[cid] = float(row["pl"])

        diag_type, root_id, p_root = engine.diagnose(
            q["concept_id"], anc_mastery, tau_slip=tau_slip, tau_gap=tau_gap
        )
        root_row = anc_meta.get(root_id)
        root_lbl = root_row["label"] if root_row else q["concept_label"]
        root_pl = p_root if p_root is not None else posterior

        status_labels = {
            "SLIP_NOISE": "Slip Noise",
            "CONFIRMED_GAP": "Confirmed Gap",
            "UNCERTAIN_GAP": "Uncertain Gap",
        }
        status_lbl = status_labels[diag_type]

        if not anc_mastery or root_row is None:
            msg = f"{q['concept_label']} has no recorded prerequisites. Review {q['slides']}."
        elif diag_type == "SLIP_NOISE":
            msg = f"All prerequisites are >= {tau_slip:.2f}; likely a slip rather than a missing foundation."
        elif diag_type == "CONFIRMED_GAP":
            msg = f"{q['concept_label']} builds on {root_lbl} (P(L) = {root_pl:.2f} < τ_gap = {tau_gap:.2f}). Review {root_row['slides']}."
        else:
            msg = f"{root_lbl} (P(L) = {root_pl:.2f}) is the weakest upstream prerequisite."

        with conn:
            conn.execute(
                """
                INSERT INTO diagnoses (log_id, failed_concept_id, root_concept_id, diagnosis_type, pl_failed, pl_root, remediation_chunk_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (log_id, q["concept_id"], root_id, diag_type, posterior, root_pl, q["chunk_id"]),
            )
        diagnosis = {"status": status_lbl, "root_concept": root_lbl, "confidence_note": conf_note, "message": msg}

    return {
        "correct": correct,
        "correct_choice": q["correct_answer"],
        "explanation": q["explanation"] or "",
        "citation": f"{q['filename']} p. {q['cited_page']}",
        "updated_mastery": {"prior": prior, "posterior": posterior},
        "diagnosis": diagnosis,
    }

# ---------------- 3. REMEDIATION & FTS5 AI TUTOR ----------------
class RemediationReq(BaseModel):
    concept: str = ""
    root_concept: str = ""
    item_id: str | None = Field(default=None, pattern=r"^[0-9]{1,18}$")

@router.post("/explain/remediation")
def explain_remediation(payload: RemediationReq, user=Depends(get_current_user), conn=Depends(get_db)):
    row = conn.execute(
        """
        SELECT q.*, a.selected_choice, a.observed_xt, c.label AS concept_label
        FROM answer_logs a
        JOIN questions q ON q.id = a.question_id
        JOIN concepts c ON c.id = q.concept_id
        WHERE a.student_id = ? AND a.question_id = ?
        ORDER BY a.id DESC
        LIMIT 1
        """,
        (user.id, payload.item_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Submit the practice item before requesting remediation.")
    course = row["course_code"]
    source = get_slide(conn, course, row["chunk_id"])
    if source is None or (source["file_hash"], source["page"]) != (row["cited_sha256"], row["cited_page"]):
        return {"explanation": FALLBACK_UNVERIFIED_CITATION, "citation": ""}

    citation = f"{source['filename']} p. {source['page']}"
    fallback = {"explanation": row["explanation"] or source["text"], "citation": citation}
    if row["observed_xt"] or not row["selected_choice"]:
        return fallback

    options = {choice["id"]: choice["text"] for choice in json.loads(row["options_json"])}
    fresh_records = reload_slides(conn, course, [source])
    try:
        answer = write_explanation(
            question=row["stem"], options=options, student_answer=row["selected_choice"],
            correct_answer=row["correct_answer"],
            slides=[{**source, "concept": row["concept_label"]}], db_records=fresh_records,
        )
    except LLMUnavailable:
        return fallback
    citations = citations_for_answer(conn, course, answer, [source])
    if citations:
        return {"explanation": answer, "citation": citations[0]}
    if get_slide(conn, course, row["chunk_id"]) != source:
        return {"explanation": FALLBACK_UNVERIFIED_CITATION, "citation": ""}
    return fallback

class TutorReq(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    concept: str = Field(default="", max_length=200)
    course: str = Field(default="CSC10007", min_length=1, max_length=32)

@router.post("/tutor/ask")
def tutor_ask(payload: TutorReq, user=Depends(get_current_user), conn=Depends(get_db)):
    student_id = user.id if user.role == "student" else None
    include_private = student_id is not None
    sources = retrieve_slides(
        conn, payload.course, f"{payload.question} {payload.concept}",
        include_private=include_private, student_id=student_id,
    )
    if not sources:
        return {"answer": FALLBACK_NOT_ENOUGH_MATERIAL, "citations": []}
    fresh_records = reload_slides(
        conn, payload.course, sources, include_private=include_private, student_id=student_id,
    )
    try:
        answer = ask_tutor(payload.question, slides=sources, db_records=fresh_records, student_id=student_id)
    except LLMUnavailable as error:
        raise HTTPException(status_code=503, detail=f"{error}. Check the server's Gemini configuration.") from None
    citations = citations_for_answer(
        conn, payload.course, answer, sources,
        include_private=include_private, student_id=student_id,
    )
    if not citations and extract_cited_pages(answer):
        answer = FALLBACK_UNVERIFIED_CITATION
    return {"answer": answer, "citations": citations}

class FlashcardRequest(BaseModel):
    course: str = Field(min_length=1, max_length=32)
    concept: str = Field(min_length=1, max_length=120)
    max_cards: int = Field(default=6, ge=1, le=30)


@router.post("/flashcards/generate")
def create_flashcards(payload: FlashcardRequest, user=Depends(get_current_user), conn=Depends(get_db)):
    student_id = user.student_id
    scope = {"include_private": student_id is not None, "student_id": student_id}
    slides = retrieve_slides(conn, payload.course, payload.concept, **scope)
    if not slides:
        raise HTTPException(status_code=404, detail="No matching study material for flashcards.")
    try:
        cards = generate_flashcards(
            slides, student_id=student_id, db_records=reload_slides(conn, payload.course, slides, **scope),
            concept=payload.concept, max_cards=payload.max_cards,
        )
    except LLMUnavailable as exc:
        raise HTTPException(status_code=503, detail="Gemini is unavailable. Try again later.") from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Gemini did not produce verified flashcards.") from exc
    if reload_slides(conn, payload.course, slides, **scope) != slides:
        raise HTTPException(status_code=409, detail="Study material changed. Generate the cards again.")

    names = {slide["slide_id"]: slide["filename"] for slide in slides}
    return {"cards": [{**card, "source": f"{names[card['slide_id']]} p. {card['page']}"} for card in cards]}


# ---------------- 4. SLIDE LIBRARY SEARCH & UPLOAD ----------------
@router.get("/slides/search")
def search_slides(q: str = "", course: str = "CSC10007", user=Depends(get_current_user), conn=Depends(get_db)):
    rows = conn.execute(
        """
        SELECT id, filename AS name, COALESCE(page_count, 0) AS slides, sha256 AS hash,
               scope, owner_id, 'Verified Citation' AS status
        FROM documents
        WHERE course_code = ?
          AND (scope = 'course_shared' OR (scope = 'student_private' AND owner_id = ?))
          AND (filename LIKE ? OR sha256 LIKE ?)
        ORDER BY uploaded_at DESC
        """,
        (course, int(user.id), f"%{q}%", f"%{q}%"),
    ).fetchall()
    all_docs = [dict(r) for r in rows]
    return {
        "results": all_docs,
        "course_shared": [d for d in all_docs if d["scope"] == "course_shared"],
        "student_private": [d for d in all_docs if d["scope"] == "student_private"],
    }
@router.get("/slides/{doc_id}/pages")
def get_slide_pages(doc_id: int, user=Depends(get_current_user), conn=Depends(get_db)):
    doc = conn.execute(
        "SELECT id, filename, sha256, page_count, scope, owner_id FROM documents WHERE id = ?",
        (doc_id,),
    ).fetchone()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")
    if doc["scope"] == "student_private" and int(doc["owner_id"] or 0) != int(user.id):
        raise HTTPException(status_code=403, detail="You do not have access to this private document.")

    rows = conn.execute(
        """
        SELECT page_number, content
        FROM slide_chunks
        WHERE document_id = ?
        ORDER BY page_number ASC, chunk_index ASC
        """,
        (doc_id,),
    ).fetchall()

    by_page: dict[int, list[str]] = {}
    for r in rows:
        p = int(r["page_number"])
        by_page.setdefault(p, []).append((r["content"] or "").strip())

    total = max(int(doc["page_count"] or 0), max(by_page.keys(), default=1))
    pages = []
    for p in range(1, total + 1):
        text = "\n\n".join(part for part in by_page.get(p, []) if part)
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        slide_title = lines[0][:100] if lines else f"{doc['filename']} — Slide {p}"
        chunk_hash = hashlib.sha256(f"{doc['sha256']}:{p}:{text}".encode("utf-8")).hexdigest()
        pages.append({
            "page": p,
            "title": slide_title,
            "content": text,
            "chunk_hash": chunk_hash,
        })

    return {
        "id": int(doc["id"]),
        "name": doc["filename"],
        "hash": doc["sha256"],
        "total_slides": total,
        "pages": pages,
    }

@router.post("/slides/upload")
def upload_slides(
    file: UploadFile = File(...),
    course: str = Form("CSC10007"),
    scope: str | None = Form(None),
    user=Depends(get_current_user),
    conn=Depends(get_db),
):
    resolved_scope = scope or ("course_shared" if user.role == "instructor" else "student_private")
    if resolved_scope == "course_shared" and user.role != "instructor":
        raise HTTPException(status_code=403, detail="Only instructors can upload shared course slides.")
    if resolved_scope not in {"course_shared", "student_private"}:
        raise HTTPException(status_code=400, detail="Invalid document scope.")

    owner_id = None if resolved_scope == "course_shared" else int(user.id)
    filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    ext = Path(filename).suffix.lstrip(".").upper()
    if ext not in {"PDF", "PPTX"}:
        raise HTTPException(status_code=415, detail="Upload a PDF or PPTX slide file.")
    if not conn.execute("SELECT 1 FROM courses WHERE code = ?", (course,)).fetchone():
        raise HTTPException(status_code=404, detail="Course not found.")
    raw = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Slide files must be at most 20 MB.")
    try:
        pages = extract_page_text(raw, ext)
    except Exception:
        raise HTTPException(status_code=422, detail="Unable to extract text from this slide file.") from None
    if not any(pages):
        raise HTTPException(status_code=422, detail="No selectable text found in the slide file.")

    digest = hashlib.sha256(raw).hexdigest()
    with conn:
        existing = conn.execute(
            """
            SELECT id FROM documents
            WHERE course_code = ? AND sha256 = ? AND scope = ?
              AND ((owner_id IS NULL AND ? IS NULL) OR owner_id = ?)
            """,
            (course, digest, resolved_scope, owner_id, owner_id),
        ).fetchone()
        if existing:
            doc_id = int(existing["id"])
            conn.execute("UPDATE documents SET page_count = ? WHERE id = ?", (len(pages), doc_id))
        else:
            cur = conn.execute(
                """
                INSERT INTO documents (course_code, uploaded_by, filename, file_type, sha256, page_count, scope, owner_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (course, int(user.id), filename, ext, digest, len(pages), resolved_scope, owner_id),
            )
            doc_id = int(cur.lastrowid)

        conn.execute("DELETE FROM slide_chunks WHERE document_id = ?", (doc_id,))
        for idx, text in enumerate(pages, start=1):
            if text.strip():
                conn.execute(
                    "INSERT INTO slide_chunks (document_id, page_number, chunk_index, content) VALUES (?, ?, 0, ?)",
                    (doc_id, idx, text),
                )

    notice = (
        "The concept map may be out of date. Build a draft when you are ready."
        if resolved_scope == "course_shared"
        else "Saved to your private notes. Only you can access this document."
    )
    return {
        "id": doc_id,
        "name": filename,
        "slides": len(pages),
        "hash": digest,
        "scope": resolved_scope,
        "owner_id": owner_id,
        "status": "Verified Citation",
        "notice": notice,
    }
@router.delete("/slides/{doc_id}")
def delete_slide(doc_id: int, user=Depends(get_current_user), conn=Depends(get_db)):
    doc = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")
    if doc["scope"] == "course_shared" and user.role != "instructor":
        raise HTTPException(status_code=403, detail="Only instructors can delete shared course slides.")
    if doc["scope"] == "student_private" and int(doc["owner_id"] or 0) != int(user.id):
        raise HTTPException(status_code=403, detail="You can only delete your own private notes.")

    if doc["scope"] == "course_shared":
        in_use = conn.execute(
            """
            SELECT 1 FROM questions q
            JOIN slide_chunks sc ON sc.id = q.chunk_id
            WHERE sc.document_id = ?
            LIMIT 1
            """,
            (doc_id,),
        ).fetchone()
        if in_use:
            raise HTTPException(
                status_code=409,
                detail="Cannot delete this slide deck because existing quiz or test questions cite it.",
            )

    with conn:
        conn.execute("DELETE FROM slide_chunks WHERE document_id = ?", (doc_id,))
        conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        has_fts = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='slide_chunks_fts'"
        ).fetchone()
        if has_fts:
            conn.execute("INSERT INTO slide_chunks_fts(slide_chunks_fts) VALUES('rebuild')")

    return {"ok": True, "deleted_id": doc_id}
# ---------------- 5. CLASS-WIDE TESTS ----------------
def _ensure_test_columns(conn: sqlite3.Connection) -> set[str]:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(class_tests)").fetchall()}
    if "duration_minutes" not in cols:
        conn.execute("ALTER TABLE class_tests ADD COLUMN duration_minutes INTEGER NOT NULL DEFAULT 0")
    if "opened_at" not in cols:
        conn.execute("ALTER TABLE class_tests ADD COLUMN opened_at TEXT")
    if "scoreboard_public" not in cols:
        conn.execute("ALTER TABLE class_tests ADD COLUMN scoreboard_public INTEGER NOT NULL DEFAULT 0")
    if "selected_docs_json" not in cols:
        conn.execute("ALTER TABLE class_tests ADD COLUMN selected_docs_json TEXT NOT NULL DEFAULT '[]'")
    return {r["name"] for r in conn.execute("PRAGMA table_info(class_tests)").fetchall()}


def _get_or_create_latest_test(conn: sqlite3.Connection, course: str) -> sqlite3.Row:
    cols = _ensure_test_columns(conn)
    if "course_code" in cols:
        test = conn.execute(
            "SELECT * FROM class_tests WHERE course_code = ? ORDER BY id DESC LIMIT 1",
            (course,),
        ).fetchone()
    else:
        test = conn.execute("SELECT * FROM class_tests ORDER BY id DESC LIMIT 1").fetchone()

    if not test:
        now_iso = format_iso(utc_now())
        insert_cols = ["title", "status", "duration_minutes", "scoreboard_public", "selected_docs_json"]
        insert_vals: list = [f"{course} — Class-Wide Benchmark Test", "CLOSED", 0, 0, "[]"]
        if "course_code" in cols:
            insert_cols.append("course_code")
            insert_vals.append(course)
        if "created_at" in cols:
            insert_cols.append("created_at")
            insert_vals.append(now_iso)
        placeholders = ", ".join("?" for _ in insert_cols)
        with conn:
            conn.execute(
                f"INSERT INTO class_tests ({', '.join(insert_cols)}) VALUES ({placeholders})",
                insert_vals,
            )
        if "course_code" in cols:
            test = conn.execute(
                "SELECT * FROM class_tests WHERE course_code = ? ORDER BY id DESC LIMIT 1",
                (course,),
            ).fetchone()
        else:
            test = conn.execute("SELECT * FROM class_tests ORDER BY id DESC LIMIT 1").fetchone()
    return test


def _list_course_lectures(conn: sqlite3.Connection, course: str) -> list[dict]:
    rows = conn.execute(
        """
        SELECT d.id, d.filename,
               COUNT(DISTINCT sc.id) AS slide_count,
               COUNT(DISTINCT CASE WHEN q.question_type = 'mcq' AND q.citation_ok = 1 THEN q.id END) AS mcq_count
        FROM documents d
        LEFT JOIN slide_chunks sc ON sc.document_id = d.id
        LEFT JOIN questions q ON q.chunk_id = sc.id AND q.course_code = d.course_code
        WHERE d.course_code = ? AND d.scope = 'course_shared' AND d.owner_id IS NULL
        GROUP BY d.id, d.filename
        ORDER BY d.filename ASC, d.id ASC
        """,
        (course,),
    ).fetchall()
    return [
        {
            "id": int(r["id"]),
            "filename": r["filename"],
            "slide_count": int(r["slide_count"] or 0),
            "mcq_count": int(r["mcq_count"] or 0),
        }
        for r in rows
    ]


def _build_lecture_question_set(
    conn: sqlite3.Connection,
    course: str,
    doc_ids: list[int],
    target_count: int,
) -> list[dict]:
    """Fetch or generate `target_count` (20-30) unique MCQs restricted to the selected lecture document IDs."""
    if not doc_ids:
        return []
    placeholders = ",".join("?" for _ in doc_ids)

    def _fetch_existing() -> list[dict]:
        rows = conn.execute(
            f"""
            SELECT q.id, q.stem, q.concept_id, d.id AS doc_id
            FROM questions q
            JOIN slide_chunks sc ON sc.id = q.chunk_id
            JOIN documents d ON d.id = sc.document_id
            WHERE q.course_code = ?
              AND d.course_code = ?
              AND d.scope = 'course_shared'
              AND d.owner_id IS NULL
              AND d.id IN ({placeholders})
              AND q.question_type = 'mcq'
              AND q.citation_ok = 1
            """,
            (course, course, *doc_ids),
        ).fetchall()

        seen_ids: set[int] = set()
        seen_stems: set[str] = set()
        by_doc: dict[int, list[dict]] = {}
        shuffled = [dict(r) for r in rows]
        random.shuffle(shuffled)

        for r in shuffled:
            qid = int(r["id"])
            stem_key = " ".join((r.get("stem") or "").lower().split())
            if qid in seen_ids or not stem_key or stem_key in seen_stems:
                continue
            seen_ids.add(qid)
            seen_stems.add(stem_key)
            by_doc.setdefault(int(r["doc_id"]), []).append(r)

        picked: list[dict] = []
        active_docs = list(by_doc.keys())
        random.shuffle(active_docs)
        while len(picked) < target_count and any(by_doc.values()):
            for did in active_docs:
                if by_doc[did]:
                    picked.append(by_doc[did].pop())
                    if len(picked) == target_count:
                        break
        return picked

    picked = _fetch_existing()
    if len(picked) < target_count:
        concepts = conn.execute(
            "SELECT id, label FROM concepts WHERE course_code = ? ORDER BY id",
            (course,),
        ).fetchall()
        chunks = conn.execute(
            f"""
            SELECT sc.id AS slide_id, sc.page_number AS page, sc.content AS text,
                   d.filename, d.sha256 AS file_hash
            FROM slide_chunks sc
            JOIN documents d ON d.id = sc.document_id
            WHERE d.course_code = ?
              AND d.scope = 'course_shared'
              AND d.owner_id IS NULL
              AND d.id IN ({placeholders})
            ORDER BY d.id, sc.page_number
            """,
            (course, *doc_ids),
        ).fetchall()

        if concepts and chunks:
            needed = target_count - len(picked)
            for i in range(needed):
                topic = concepts[i % len(concepts)]
                chunk = dict(chunks[i % len(chunks)])
                slide_payload = {
                    "slide_id": int(chunk["slide_id"]),
                    "filename": chunk["filename"],
                    "page": int(chunk["page"]),
                    "file_hash": chunk["file_hash"],
                    "text": chunk["text"],
                    "concept": topic["label"],
                }
                try:
                    fresh = reload_slides(conn, course, [slide_payload])
                    quiz = generate_ai_quiz(slides=[slide_payload], db_records=fresh)
                    options_json = json.dumps(
                        [{"id": l, "text": f"{l}. {quiz['options'][l]}"} for l in "ABCD"],
                        ensure_ascii=False,
                    )
                    with conn:
                        conn.execute(
                            """
                            INSERT INTO questions (
                                course_code, concept_id, chunk_id, stem, options_json,
                                correct_answer, explanation, cited_sha256, cited_page
                            )
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                course,
                                topic["id"],
                                int(chunk["slide_id"]),
                                quiz["question"],
                                options_json,
                                quiz["correct_answer"],
                                quiz["explanation"],
                                chunk["file_hash"],
                                int(quiz["page"]),
                            ),
                        )
                except Exception:
                    break

            picked = _fetch_existing()

    return picked[:target_count]


def _account_display_col(conn: sqlite3.Connection) -> str:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(accounts)").fetchall()}
    if "full_name" in cols:
        return "COALESCE(NULLIF(TRIM(a.full_name), ''), a.email)"
    if "name" in cols:
        return "COALESCE(NULLIF(TRIM(a.name), ''), a.email)"
    return "a.email"


def _build_test_scoreboard(conn: sqlite3.Connection, test_title: str) -> list[dict]:
    name_expr = _account_display_col(conn)
    rows = conn.execute(
        f"""
        SELECT s.id, s.student_id, s.total_score, s.breakdown_json, s.submitted_at,
               {name_expr} AS student_name, a.email AS student_email
        FROM class_test_scores s
        JOIN accounts a ON a.id = s.student_id
        WHERE s.test_name = ?
        ORDER BY s.total_score DESC, s.submitted_at ASC
        """,
        (test_title,),
    ).fetchall()

    board = []
    for r in rows:
        breakdown = json.loads(r["breakdown_json"] or "[]")
        right_cnt = sum(1 for b in breakdown if b.get("status") == "Right")
        wrong_cnt = sum(1 for b in breakdown if b.get("status") == "Wrong")
        skip_cnt = sum(1 for b in breakdown if b.get("status") == "Skipped")
        board.append({
            "student_id": int(r["student_id"]),
            "student_name": r["student_name"],
            "student_email": r["student_email"],
            "right_count": right_cnt,
            "wrong_count": wrong_cnt,
            "skipped_count": skip_cnt,
            "total_questions": len(breakdown),
            "total_score": round(float(r["total_score"]), 1),
            "submitted_at": r["submitted_at"],
        })

    board.sort(key=lambda x: (-x["total_score"], -x["right_count"], x["submitted_at"] or ""))
    for idx, entry in enumerate(board, start=1):
        entry["rank"] = idx
    return board


@router.get("/tests/current")
def get_current_test(course: str = "CSC10007", user=Depends(get_current_user), conn=Depends(get_db)):
    test = _get_or_create_latest_test(conn, course)

    status = (test["status"] or "CLOSED").upper()
    duration_min = int(test["duration_minutes"] or 0)
    opened_at = test["opened_at"]
    remaining_seconds = None

    if status == "OPEN" and duration_min > 0 and opened_at:
        elapsed = (utc_now() - datetime.fromisoformat(opened_at)).total_seconds()
        rem = int(duration_min * 60 - elapsed)
        if rem <= 0:
            with conn:
                conn.execute(
                    "UPDATE class_tests SET status = 'CLOSED', snapshot_at = ? WHERE id = ?",
                    (format_iso(utc_now()), test["id"]),
                )
            status = "CLOSED"
            remaining_seconds = 0
        else:
            remaining_seconds = rem

    params = conn.execute("SELECT gamma FROM model_parameters WHERE id = 1").fetchone()
    gamma = float(params["gamma"]) if params else 1.0

    formatted_items = []
    if status == "OPEN" or user.role == "instructor":
        items = conn.execute(
            """
            SELECT ti.*, q.stem, q.options_json, c.label AS concept_label, d.filename AS lecture_filename
            FROM test_items ti
            JOIN questions q ON q.id = ti.question_id
            JOIN concepts c ON c.id = q.concept_id
            JOIN slide_chunks sc ON sc.id = q.chunk_id
            JOIN documents d ON d.id = sc.document_id
            WHERE ti.test_id = ?
              AND d.scope = 'course_shared'
              AND d.owner_id IS NULL
            ORDER BY ti.position
            """,
            (test["id"],),
        ).fetchall()

        for it in items:
            n = int(it["nq"])
            p = (int(it["cq"]) + 1) / (n + 2)
            if n < 20:
                r_pts, w_pts = 10.0, round(-gamma * 10.0, 1)
                w_lbl = f"Equal weight (<20): +10.0 · {w_pts}"
            else:
                r_pts, w_pts = round(10.0 * (2 - p), 1), round(-gamma * 10.0 * (1 + p), 1)
                w_lbl = f"Right +{r_pts} · Wrong {w_pts}"
            formatted_items.append({
                "id": str(it["question_id"]),
                "concept": it["concept_label"],
                "lecture": it["lecture_filename"],
                "title": it["stem"],
                "choices": json.loads(it["options_json"]),
                "pass_rate": f"{round(p * 100)}%",
                "responses": n,
                "weight_label": w_lbl,
                "points_right": r_pts,
                "points_wrong": w_pts,
            })

    submitted = conn.execute(
        "SELECT 1 FROM class_test_scores WHERE student_id = ? AND test_name = ?",
        (user.id, test["title"]),
    ).fetchone()

    lectures = _list_course_lectures(conn, course)
    saved_doc_ids = json.loads(test["selected_docs_json"] or "[]")
    if not saved_doc_ids:
        saved_doc_ids = [lec["id"] for lec in lectures]

    scoreboard_public = bool(int(test["scoreboard_public"] or 0))
    can_view_scoreboard = (user.role == "instructor") or scoreboard_public
    scoreboard = _build_test_scoreboard(conn, test["title"]) if can_view_scoreboard else []

    return {
        "id": str(test["id"]),
        "title": test["title"],
        "status": status.lower(),
        "duration_minutes": duration_min,
        "remaining_seconds": remaining_seconds,
        "snapshot_label": f"{len(formatted_items)} questions · Weights frozen from snapshot",
        "submitted": bool(submitted),
        "scoreboard_public": scoreboard_public,
        "can_view_scoreboard": can_view_scoreboard,
        "scoreboard": scoreboard,
        "available_lectures": lectures,
        "selected_document_ids": saved_doc_ids,
        "items": formatted_items,
    }


class TestOpenReq(BaseModel):
    course: str = "CSC10007"
    duration_minutes: int = Field(default=0, ge=0, le=180)
    question_count: int = Field(default=20, ge=10, le=30)
    document_ids: list[int] = Field(default_factory=list)


@router.post("/tests/{test_id}/open")
def open_test(
    test_id: int,
    payload: TestOpenReq,
    instructor=Depends(require_instructor),
    conn=Depends(get_db),
):
    _ensure_test_columns(conn)
    test = conn.execute("SELECT * FROM class_tests WHERE id = ?", (test_id,)).fetchone()
    if not test:
        raise HTTPException(status_code=404, detail="Unknown test.")

    lectures = _list_course_lectures(conn, payload.course)
    valid_ids = {lec["id"] for lec in lectures}
    chosen_ids = [int(did) for did in payload.document_ids if int(did) in valid_ids]
    if not chosen_ids:
        chosen_ids = [lec["id"] for lec in lectures]

    if not chosen_ids:
        raise HTTPException(
            status_code=400,
            detail="No shared lectures uploaded yet. Upload Course Shared PDFs in 01 Course Library first.",
        )

    picked = _build_lecture_question_set(conn, payload.course, chosen_ids, payload.question_count)
    if len(picked) < 10:
        raise HTTPException(
            status_code=400,
            detail=f"Only {len(picked)} MCQs available from the selected lectures (minimum 10 required).",
        )

    now_iso = format_iso(utc_now())
    with conn:
        conn.execute("DELETE FROM test_items WHERE test_id = ?", (test_id,))
        for pos, q in enumerate(picked, start=1):
            conn.execute(
                "INSERT INTO test_items (test_id, question_id, position, nq, cq) VALUES (?, ?, ?, 0, 0)",
                (test_id, int(q["id"]), pos),
            )
        conn.execute(
            """
            UPDATE class_tests
            SET status = 'OPEN',
                duration_minutes = ?,
                opened_at = ?,
                selected_docs_json = ?
            WHERE id = ?
            """,
            (payload.duration_minutes, now_iso, json.dumps(chosen_ids), test_id),
        )
    return {
        "ok": True,
        "status": "open",
        "question_count": len(picked),
        "duration_minutes": payload.duration_minutes,
        "selected_document_ids": chosen_ids,
    }


class ScoreboardVisibilityReq(BaseModel):
    public: bool


@router.post("/tests/{test_id}/scoreboard-visibility")
def set_scoreboard_visibility(
    test_id: int,
    payload: ScoreboardVisibilityReq,
    instructor=Depends(require_instructor),
    conn=Depends(get_db),
):
    _ensure_test_columns(conn)
    test = conn.execute("SELECT * FROM class_tests WHERE id = ?", (test_id,)).fetchone()
    if not test:
        raise HTTPException(status_code=404, detail="Unknown test.")
    with conn:
        conn.execute(
            "UPDATE class_tests SET scoreboard_public = ? WHERE id = ?",
            (1 if payload.public else 0, test_id),
        )
    return {
        "ok": True,
        "scoreboard_public": payload.public,
        "scoreboard": _build_test_scoreboard(conn, test["title"]),
    }


class TestSubmitReq(BaseModel):
    answers: dict[str, str | None]


@router.post("/tests/{test_id}/submit")
def submit_test(test_id: int, payload: TestSubmitReq, user=Depends(get_current_user), conn=Depends(get_db)):
    _ensure_test_columns(conn)
    test = conn.execute("SELECT * FROM class_tests WHERE id = ?", (test_id,)).fetchone()
    if not test:
        raise HTTPException(status_code=404, detail="Unknown test.")
    if (test["status"] or "").upper() == "CLOSED":
        raise HTTPException(status_code=409, detail="This test is closed.")
    existing = conn.execute(
        "SELECT 1 FROM class_test_scores WHERE student_id = ? AND test_name = ?",
        (user.id, test["title"]),
    ).fetchone()
    if existing:
        raise HTTPException(status_code=409, detail="You have already submitted this test.")

    params = conn.execute("SELECT gamma FROM model_parameters WHERE id = 1").fetchone()
    gamma = float(params["gamma"]) if params else 1.0
    items = conn.execute(
        """
        SELECT ti.*, q.correct_answer
        FROM test_items ti
        JOIN questions q ON q.id = ti.question_id
        JOIN slide_chunks sc ON sc.id = q.chunk_id
        JOIN documents d ON d.id = sc.document_id
        WHERE ti.test_id = ?
          AND d.scope = 'course_shared'
          AND d.owner_id IS NULL
        ORDER BY ti.position
        """,
        (test_id,),
    ).fetchall()

    total = 0.0
    breakdown = []
    db_rows = []
    for it in items:
        qid = str(it["question_id"])
        ans = payload.answers.get(qid)
        n = int(it["nq"])
        p = (int(it["cq"]) + 1) / (n + 2)
        mode = "Equal" if n < 20 else "Difficulty"
        r_pts = 10.0 if n < 20 else round(10.0 * (2 - p), 1)
        w_pts = round(-gamma * 10.0, 1) if n < 20 else round(-gamma * 10.0 * (1 + p), 1)

        if not ans:
            breakdown.append({"item_id": qid, "status": "Skipped", "weight_mode": mode, "points": 0.0})
            db_rows.append((it["question_id"], None, None, 0.0))
        else:
            ok = ans == it["correct_answer"]
            pts = r_pts if ok else w_pts
            total = round(total + pts, 1)
            breakdown.append({"item_id": qid, "status": "Right" if ok else "Wrong", "weight_mode": mode, "points": pts})
            db_rows.append((it["question_id"], ans, 1 if ok else 0, pts))

    now_iso = format_iso(utc_now())
    with conn:
        cur = conn.execute(
            "INSERT INTO class_test_scores (student_id, test_name, total_score, breakdown_json, submitted_at) VALUES (?, ?, ?, ?, ?)",
            (user.id, test["title"], total, json.dumps(breakdown), now_iso),
        )
        score_id = cur.lastrowid
        for q_int, ans_val, is_corr, pts_val in db_rows:
            conn.execute(
                "INSERT INTO test_responses (score_id, question_id, answer, is_correct, points) VALUES (?, ?, ?, ?, ?)",
                (score_id, q_int, ans_val, is_corr, pts_val),
            )
    return {"total": total, "breakdown": breakdown, "note": "Weights frozen from snapshot. Elo and BKT mastery unchanged."}


@router.post("/tests/{test_id}/close")
def close_test(test_id: int, instructor=Depends(require_instructor), conn=Depends(get_db)):
    with conn:
        conn.execute(
            "UPDATE class_tests SET status = 'CLOSED', snapshot_at = ? WHERE id = ?",
            (format_iso(utc_now()), test_id),
        )
    return {"ok": True, "status": "closed"}

# ---------------- 6. HEAD-TO-HEAD MATCHES ----------------
class MatchFindReq(BaseModel):
    course: str = "CSC10007"

@router.post("/match/find")
def find_match(payload: MatchFindReq, user=Depends(get_current_user), conn=Depends(get_db)):
    _ensure_match_tables(conn)
    course = payload.course
    match_date = today_vn()

    param_row = conn.execute("SELECT * FROM model_parameters WHERE id = 1").fetchone()
    p_keys = param_row.keys() if param_row else []
    max_matches = int(param_row["max_daily_matches"]) if "max_daily_matches" in p_keys and param_row["max_daily_matches"] is not None else DEFAULT_MAX_DAILY_MATCHES
    q_count = max(5, min(10, int(param_row["match_question_count"]) if "match_question_count" in p_keys and param_row["match_question_count"] is not None else DEFAULT_MATCH_QUESTIONS))

    # 1. Enforce max 3 head-to-head matches per day per course
    todays_matches = conn.execute(
        """
        SELECT match_id, question_ids
        FROM active_matches
        WHERE student_id = ? AND course_code = ? AND match_date = ?
        """,
        (user.id, course, match_date),
    ).fetchall()

    if len(todays_matches) >= max_matches:
        raise HTTPException(
            status_code=429,
            detail=f"Daily limit reached ({max_matches}/{max_matches} head-to-head matches used today).",
        )

    # 2. Collect question IDs already seen by this student in earlier matches today
    seen_today: set[int] = set()
    for m in todays_matches:
        if m["question_ids"]:
            seen_today.update(int(x) for x in json.loads(m["question_ids"]))

    # 3. Draw 5–10 distinct questions from today's 30-question instructor-slide pool
    pool_30 = get_or_build_daily_match_pool(conn, course, match_date)
    unseen = [q for q in pool_30 if int(q["id"]) not in seen_today]
    random.shuffle(unseen)

    picked = unseen[:q_count]
    if len(picked) < q_count:
        picked_ids = {int(x["id"]) for x in picked}
        remainder = [q for q in pool_30 if int(q["id"]) not in picked_ids]
        random.shuffle(remainder)
        picked.extend(remainder[: q_count - len(picked)])

    if len(picked) < 5:
        raise HTTPException(
            status_code=400,
            detail="Not enough instructor slide questions in the pool yet (minimum 5 MCQs required).",
        )

    elo_row = conn.execute("SELECT elo FROM student_elo WHERE student_id = ?", (user.id,)).fetchone()
    my_elo = float(elo_row["elo"]) if elo_row else 1500.0
    opp_elo = round(my_elo + random.choice([-45, 35, 60]))
    opp_label = f"Student #{1200 + secrets.randbelow(7800)}"
    expected = round(1.0 / (1.0 + 10 ** ((opp_elo - my_elo) / 400.0)), 3)

    match_id = "match_" + secrets.token_hex(6)
    with conn:
        conn.execute(
            """
            INSERT INTO active_matches (match_id, student_id, course_code, opponent_label, opponent_elo, expected_score, question_ids, match_date)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (match_id, user.id, course, opp_label, opp_elo, expected, json.dumps([int(q["id"]) for q in picked]), match_date),
        )

    return {
        "match_id": match_id,
        "matches_used": len(todays_matches) + 1,
        "max_daily_matches": max_matches,
        "pool_size": len(pool_30),
        "opponent": {"name": opp_label, "elo": opp_elo},
        "expected_score": expected,
        "questions": [
            {
                "item_id": str(q["id"]),
                "concept": q["concept_label"],
                "title": q["stem"],
                "choices": json.loads(q["options_json"]),
            }
            for q in picked
        ],
    }

class MatchSubmitReq(BaseModel):
    answers: list[str]

@router.post("/match/{match_id}/submit")
def submit_match(match_id: str, payload: MatchSubmitReq, user=Depends(get_current_user), conn=Depends(get_db)):
    am = conn.execute(
        "SELECT * FROM active_matches WHERE match_id = ? AND student_id = ?",
        (match_id, user.id),
    ).fetchone()
    if not am:
        raise HTTPException(status_code=404, detail="Match not found.")
    if am["status"] == "COMPLETED":
        raise HTTPException(status_code=409, detail="Match already finished.")

    q_ids = json.loads(am["question_ids"])
    if len(payload.answers) != len(q_ids):
        raise HTTPException(status_code=400, detail="Answer every question first.")

    yc, oc = 0, 0
    for idx, qid in enumerate(q_ids):
        q = conn.execute("SELECT correct_answer FROM questions WHERE id = ?", (qid,)).fetchone()
        if q and payload.answers[idx] == q["correct_answer"]:
            yc += 1
        if random.random() < 0.45:
            oc += 1

    s_val = 1.0 if yc > oc else (0.5 if yc == oc else 0.0)
    outcome = "Win" if s_val == 1.0 else ("Draw" if s_val == 0.5 else "Loss")

    elo_row = conn.execute("SELECT elo FROM student_elo WHERE student_id = ?", (user.id,)).fetchone()
    before = float(elo_row["elo"]) if elo_row else 1500.0
    params = conn.execute("SELECT k_factor FROM model_parameters WHERE id = 1").fetchone()
    k_val = float(params["k_factor"]) if params else 16.0

    delta = round(k_val * (s_val - float(am["expected_score"])))
    after = max(1000.0, before + delta)
    now_iso = format_iso(utc_now())

    with conn:
        conn.execute("UPDATE active_matches SET status = 'COMPLETED' WHERE match_id = ?", (match_id,))
        conn.execute(
            "INSERT INTO student_elo (student_id, elo, updated_at) VALUES (?, ?, ?) ON CONFLICT(student_id) DO UPDATE SET elo = excluded.elo, updated_at = excluded.updated_at",
            (user.id, after, now_iso),
        )
        conn.execute(
            "INSERT INTO match_history (student_id, opponent_label, student_score, opponent_score, elo_before, elo_after, outcome, played_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user.id, am["opponent_label"], yc, oc, before, after, outcome.lower(), now_iso),
        )

    return {
        "outcome": outcome,
        "your_score": yc,
        "opponent_score": oc,
        "expected_score": float(am["expected_score"]),
        "actual_score": s_val,
        "elo_before": round(before),
        "elo_after": round(after),
        "elo_delta": delta,
        "note": "Elo updated from head-to-head outcome.",
        "mastery_note": "Mastery unchanged: head-to-head matches update Elo only.",
    }

# ---------------- 7. INSTRUCTOR UNLOCK ----------------
class UnlockReq(BaseModel):
    email: str

@router.post("/auth/unlock")
def unlock_account(payload: UnlockReq, instructor=Depends(require_instructor), conn=Depends(get_db)):
    target = normalize_email(payload.email)
    with conn:
        conn.execute("DELETE FROM login_attempts WHERE email = ?", (target,))
        conn.execute("UPDATE accounts SET is_active = 1, updated_at = ? WHERE email = ?", (format_iso(utc_now()), target))
    return {"ok": True, "email": target}