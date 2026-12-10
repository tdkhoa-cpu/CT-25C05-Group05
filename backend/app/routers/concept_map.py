"""Instructor concept map draft builder, diff viewer, and single-transaction approval."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ai_agent import propose_concept_map
from ai_agent.modules.concept_map_proposer import _is_valid_dag
from ai_agent.utils.llm_client import LLMUnavailable
from app.dependencies import get_clock, get_current_user, get_db, require_instructor
from app.security import format_iso
from app.study_ai import reload_slides

router = APIRouter(prefix="/concept-map", tags=["concept-map"])


class ConceptMapBuildRequest(BaseModel):
    use_ai: bool = True
    course: str = Field(default="CSC10007", min_length=1, max_length=32)


def _slugify_concept(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", label.strip().lower()).strip("_")
    return slug[:40] or "concept_node"


def _extract_candidate_graph(conn: sqlite3.Connection, course_code: str, use_ai: bool) -> dict:
    """Build candidate concepts, prerequisite edges, and slide provenance from course_shared documents."""
    shared_docs = conn.execute(
        """
        SELECT id, filename
        FROM documents
        WHERE course_code = ? AND scope = 'course_shared' AND owner_id IS NULL
        ORDER BY id
        """,
        (course_code,),
    ).fetchall()

    live_concepts = {
        r["id"]: {
            "id": r["id"],
            "label": r["label"],
            "description": r["description"],
            "slides": r["slides"],
        }
        for r in conn.execute(
            "SELECT id, label, description, slides FROM concepts WHERE course_code = ? ORDER BY id",
            (course_code,),
        ).fetchall()
    }
    live_edges = [
        {"from": r["prereq_id"], "to": r["concept_id"]}
        for r in conn.execute(
            """
            SELECT cp.prereq_id, cp.concept_id
            FROM concept_prerequisites cp
            JOIN concepts c ON c.id = cp.concept_id
            WHERE c.course_code = ?
            ORDER BY cp.prereq_id, cp.concept_id
            """,
            (course_code,),
        ).fetchall()
    ]

    concepts_map: dict[str, dict] = {}
    edges_set: set[tuple[str, str]] = set()
    links: list[dict] = []

    chunks = conn.execute(
        """
        SELECT CAST(sc.id AS TEXT) AS slide_id, sc.document_id, sc.page_number, sc.content,
               d.filename, d.sha256, d.scope, d.owner_id
        FROM slide_chunks sc
        JOIN documents d ON d.id = sc.document_id
        WHERE d.course_code = ? AND d.scope = 'course_shared' AND d.owner_id IS NULL
        ORDER BY d.id, sc.page_number
        """,
        (course_code,),
    ).fetchall()

    proposal = None
    if use_ai:
        usable_chunks = [
            ch for ch in chunks if ch["content"].strip()
            and ch["content"] != f"Indexed content from {ch['filename']}."
        ][:24]
        slides = [
            {"slide_id": ch["slide_id"], "page": ch["page_number"], "text": ch["content"],
             "file_hash": ch["sha256"], "filename": ch["filename"],
             "scope": ch["scope"], "owner_id": ch["owner_id"]}
            for ch in usable_chunks
        ]
        if slides:
            try:
                proposal = propose_concept_map(slides=slides, db_records=reload_slides(conn, course_code, slides))
            except LLMUnavailable:
                pass
            except (RuntimeError, ValueError) as exc:
                raise HTTPException(status_code=502, detail="Gemini did not produce a verified concept map.") from exc
        if proposal:
            fresh = reload_slides(conn, course_code, slides)
            if fresh != slides:
                raise HTTPException(status_code=409, detail="Course slides changed. Rebuild the draft.")
            by_slide = {ch["slide_id"]: ch for ch in usable_chunks}
            known_labels = {c["label"].casefold(): cid for cid, c in live_concepts.items()}
            used_ids = {row["id"] for row in conn.execute("SELECT id FROM concepts")}
            ids = {}
            for concept in proposal["concepts"]:
                label = concept["label"]
                label_key = label.casefold()
                cid = known_labels.get(label_key)
                if cid is None and concept["id"] in live_concepts:
                    cid = concept["id"]
                if cid is None:
                    prefix = f"{_slugify_concept(course_code)}_{_slugify_concept(concept['id'])}"
                    cid = prefix
                    suffix = 2
                    while cid in used_ids:
                        cid = f"{prefix}_{suffix}"
                        suffix += 1
                    used_ids.add(cid)
                known_labels[label_key] = cid
                ids[concept["id"]] = cid
                for slide_id in concept["slide_ids"]:
                    slide = by_slide[slide_id]
                    links.append({"concept_id": cid, "document_id": slide["document_id"],
                                  "page_number": slide["page_number"], "filename": slide["filename"]})
                first = by_slide[concept["slide_ids"][0]]
                concepts_map[cid] = {"id": cid, "label": label, "description": concept["description"],
                                     "slides": f"{first['filename']} (p. {first['page_number']})"}
            edges_set.update((ids[e["prereq_id"]], ids[e["concept_id"]]) for e in proposal["edges"])
            if not _is_valid_dag(set(concepts_map), sorted(edges_set)):
                raise HTTPException(status_code=409, detail="Proposed edges conflict with the existing concept map.")

    if not proposal and shared_docs:
        concepts_map = dict(live_concepts)
        edges_set = {(e["from"], e["to"]) for e in live_edges}
        for ch in chunks:
            text_lower = str(ch["content"]).lower()
            matched_ids = [
                cid
                for cid, c in concepts_map.items()
                if c["label"].lower() in text_lower or cid.replace("_", " ") in text_lower
            ]
            for cid in matched_ids:
                links.append(
                    {
                        "concept_id": cid,
                        "document_id": int(ch["document_id"]),
                        "page_number": int(ch["page_number"]),
                        "filename": ch["filename"],
                    }
                )
            # Extract explicit "Topic A -> Topic B" prerequisite lines if present in uploaded syllabus/slides
            for prereq_raw, target_raw in re.findall(
                r"([A-Za-z][A-Za-z0-9 &/-]{2,35})\s*(?:->|→)\s*([A-Za-z][A-Za-z0-9 &/-]{2,35})",
                str(ch["content"]),
            ):
                p_id = _slugify_concept(prereq_raw)
                t_id = _slugify_concept(target_raw)
                if p_id != t_id:
                    concepts_map.setdefault(
                        p_id,
                        {
                            "id": p_id,
                            "label": prereq_raw.strip(),
                            "description": f"Extracted from {ch['filename']} p. {ch['page_number']}",
                            "slides": f"{ch['filename']} (p. {ch['page_number']})",
                        },
                    )
                    concepts_map.setdefault(
                        t_id,
                        {
                            "id": t_id,
                            "label": target_raw.strip(),
                            "description": f"Extracted from {ch['filename']} p. {ch['page_number']}",
                            "slides": f"{ch['filename']} (p. {ch['page_number']})",
                        },
                    )
                    edges_set.add((p_id, t_id))

    dedup_links = list(
        {(lk["concept_id"], lk["document_id"], lk["page_number"]): lk for lk in links}.values()
    )
    candidate_edges = [{"from": a, "to": b} for a, b in sorted(edges_set)]

    added_concepts = [c for cid, c in concepts_map.items() if cid not in live_concepts]
    removed_concepts = [c for cid, c in live_concepts.items() if cid not in concepts_map]
    live_edge_pairs = {(e["from"], e["to"]) for e in live_edges}
    added_edges = [{"from": a, "to": b} for a, b in sorted(edges_set - live_edge_pairs)]
    removed_edges = [{"from": a, "to": b} for a, b in sorted(live_edge_pairs - edges_set)]

    return {
        "draft": {
            "course_code": course_code,
            "shared_document_count": len(shared_docs),
            "generation_method": "gemini" if proposal else "rules",
            "concepts": list(concepts_map.values()),
            "edges": candidate_edges,
            "slide_links": dedup_links,
        },
        "diff": {
            "added_concepts": added_concepts,
            "removed_concepts": removed_concepts,
            "added_edges": added_edges,
            "removed_edges": removed_edges,
            "slide_links_count": len(dedup_links),
        },
    }


@router.post("/build")
def build_concept_map_draft(
    payload: ConceptMapBuildRequest,
    auth=Depends(require_instructor),
    conn: sqlite3.Connection = Depends(get_db),
    clock: Callable[[], datetime] = Depends(get_clock),
):
    """Build a pending concept-map draft strictly from course_shared documents."""
    if not conn.execute("SELECT 1 FROM courses WHERE code = ?", (payload.course,)).fetchone():
        raise HTTPException(status_code=404, detail="Course not found.")

    built = _extract_candidate_graph(conn, payload.course, payload.use_ai)
    now_iso = format_iso(clock())
    with conn:
        # Supersede older pending drafts for this course
        conn.execute(
            "UPDATE concept_map_drafts SET status = 'REJECTED', reviewed_at = ? WHERE course_code = ? AND status = 'PENDING'",
            (now_iso, payload.course),
        )
        cur = conn.execute(
            """
            INSERT INTO concept_map_drafts (course_code, created_by, status, draft_json, diff_json, created_at)
            VALUES (?, ?, 'PENDING', ?, ?, ?)
            """,
            (
                payload.course,
                int(auth.user.id),
                json.dumps(built["draft"]),
                json.dumps(built["diff"]),
                now_iso,
            ),
        )
        draft_id = int(cur.lastrowid)

    return {
        "draft_id": draft_id,
        "course_code": payload.course,
        "status": "PENDING",
        "draft": built["draft"],
        "diff": built["diff"],
    }


@router.get("/draft")
def get_pending_concept_map_draft(
    course: str = "CSC10007",
    _user=Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_db),
):
    """Fetch the latest pending concept map draft and its diff."""
    row = conn.execute(
        """
        SELECT id, course_code, status, draft_json, diff_json, created_at
        FROM concept_map_drafts
        WHERE course_code = ? AND status = 'PENDING'
        ORDER BY id DESC LIMIT 1
        """,
        (course,),
    ).fetchone()
    if row is None:
        return {"draft": None, "diff": None}
    return {
        "draft_id": int(row["id"]),
        "course_code": row["course_code"],
        "status": row["status"],
        "created_at": row["created_at"],
        "draft": json.loads(row["draft_json"]),
        "diff": json.loads(row["diff_json"]),
    }


@router.get("/draft/{draft_id}/diff")
def get_concept_map_diff(
    draft_id: int,
    _user=Depends(get_current_user),
    conn: sqlite3.Connection = Depends(get_db),
):
    row = conn.execute(
        "SELECT id, course_code, status, diff_json FROM concept_map_drafts WHERE id = ?",
        (draft_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Concept map draft not found.")
    return {
        "draft_id": int(row["id"]),
        "course_code": row["course_code"],
        "status": row["status"],
        "diff": json.loads(row["diff_json"]),
    }


@router.post("/draft/{draft_id}/approve")
def approve_concept_map_draft(
    draft_id: int,
    _auth=Depends(require_instructor),
    conn: sqlite3.Connection = Depends(get_db),
    clock: Callable[[], datetime] = Depends(get_clock),
):
    """Apply concept map draft changes to live DAG and provenance tables in a single transaction."""
    row = conn.execute("SELECT * FROM concept_map_drafts WHERE id = ?", (draft_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Concept map draft not found.")
    if row["status"] != "PENDING":
        raise HTTPException(status_code=409, detail=f"Draft is already {row['status']}.")

    course_code = str(row["course_code"])
    draft = json.loads(row["draft_json"])
    diff = json.loads(row["diff_json"])
    now_iso = format_iso(clock())

    conn.execute("BEGIN IMMEDIATE;")
    try:
        for rem in diff.get("removed_concepts", []):
            conn.execute(
                "DELETE FROM concept_prerequisites WHERE prereq_id = ? OR concept_id = ?",
                (rem["id"], rem["id"]),
            )
            conn.execute("DELETE FROM concept_slide_links WHERE concept_id = ?", (rem["id"],))
            in_use = conn.execute(
                """
                SELECT 1 FROM questions WHERE concept_id = ?
                UNION ALL SELECT 1 FROM answer_logs WHERE concept_id = ?
                UNION ALL SELECT 1 FROM diagnoses WHERE root_concept_id = ? OR failed_concept_id = ?
                UNION ALL SELECT 1 FROM daily_sets WHERE concept_id = ?
                UNION ALL SELECT 1 FROM daily_question_pools WHERE concept_id = ?
                UNION ALL SELECT 1 FROM student_mastery WHERE concept_id = ?
                LIMIT 1
                """,
                (rem["id"], rem["id"], rem["id"], rem["id"], rem["id"], rem["id"], rem["id"]),
            ).fetchone()
            if in_use is None:
                conn.execute("DELETE FROM concepts WHERE id = ? AND course_code = ?", (rem["id"], course_code))

        for c in draft.get("concepts", []):
            updated = conn.execute(
                """
                INSERT INTO concepts (id, course_code, label, description, slides)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    label = excluded.label,
                    description = excluded.description,
                    slides = excluded.slides
                WHERE concepts.course_code = excluded.course_code
                """,
                (c["id"], course_code, c["label"], c.get("description", ""), c.get("slides", "")),
            )

            if updated.rowcount != 1:
                raise HTTPException(status_code=409, detail="A draft concept ID belongs to another course.")

        for rem_e in diff.get("removed_edges", []):
            conn.execute(
                "DELETE FROM concept_prerequisites WHERE prereq_id = ? AND concept_id = ?",
                (rem_e["from"], rem_e["to"]),
            )

        for edge in draft.get("edges", []):
            conn.execute(
                "INSERT OR IGNORE INTO concept_prerequisites (prereq_id, concept_id) VALUES (?, ?)",
                (edge["from"], edge["to"]),
            )

        for lk in draft.get("slide_links", []):
            shared_doc = conn.execute(
                "SELECT id FROM documents WHERE id = ? AND course_code = ? AND scope = 'course_shared' AND owner_id IS NULL",
                (int(lk["document_id"]), course_code),
            ).fetchone()
            if shared_doc is not None:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO concept_slide_links (concept_id, document_id, page_number)
                    VALUES (?, ?, ?)
                    """,
                    (lk["concept_id"], int(lk["document_id"]), int(lk["page_number"])),
                )

        conn.execute(
            "UPDATE concept_map_drafts SET status = 'APPROVED', reviewed_at = ? WHERE id = ?",
            (now_iso, draft_id),
        )
        conn.commit()
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise HTTPException(status_code=409, detail=f"Concept map approval rolled back: {exc}") from exc
    except Exception:
        conn.rollback()
        raise

    return {"ok": True, "draft_id": draft_id, "status": "APPROVED"}


@router.post("/draft/{draft_id}/reject")
def reject_concept_map_draft(
    draft_id: int,
    _auth=Depends(require_instructor),
    conn: sqlite3.Connection = Depends(get_db),
    clock: Callable[[], datetime] = Depends(get_clock),
):
    row = conn.execute("SELECT * FROM concept_map_drafts WHERE id = ?", (draft_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Concept map draft not found.")
    if row["status"] != "PENDING":
        raise HTTPException(status_code=409, detail=f"Draft is already {row['status']}.")

    with conn:
        conn.execute(
            "UPDATE concept_map_drafts SET status = 'REJECTED', reviewed_at = ? WHERE id = ?",
            (format_iso(clock()), draft_id),
        )
    return {"ok": True, "draft_id": draft_id, "status": "REJECTED"}