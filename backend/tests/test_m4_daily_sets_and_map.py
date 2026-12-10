import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient


class MutableClock:
    def __init__(self, current: datetime):
        self.current = current

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **kwargs) -> datetime:
        self.current = self.current + timedelta(**kwargs)
        return self.current


def _setup_client(tmp_path, monkeypatch, start_time: datetime):
    db_path = tmp_path / "m4_daily_sets.db"
    monkeypatch.setenv("MARGINALIA_DB_PATH", str(db_path))
    monkeypatch.setenv("MARGINALIA_INSTRUCTOR_ACCESS_CODE", "INST-2026")
    clock = MutableClock(start_time)

    from app.config import Settings
    from app.main import create_app

    app = create_app(Settings(db_path=db_path), clock=clock)
    return TestClient(app), db_path, clock


def _seed_shared_questions(conn: sqlite3.Connection, count: int = 12) -> None:
    chunk = conn.execute(
        """
        SELECT sc.id, sc.page_number, d.sha256
        FROM slide_chunks sc
        JOIN documents d ON d.id = sc.document_id
        WHERE d.course_code = 'CSC10007' AND d.scope = 'course_shared'
        ORDER BY sc.id LIMIT 1
        """
    ).fetchone()
    chunk_id, page_num, sha = int(chunk[0]), int(chunk[1]), str(chunk[2])

    for i in range(1, count + 1):
        conn.execute(
            """
            INSERT INTO questions (
                course_code, concept_id, chunk_id, stem, options_json,
                correct_answer, explanation, cited_sha256, cited_page,
                citation_ok, question_type, difficulty
            )
            VALUES (
                'CSC10007', 'paging', ?, ?,
                '[{"id":"A","text":"A. Yes"},{"id":"B","text":"B. No"},{"id":"C","text":"C. Maybe"},{"id":"D","text":"D. None"}]',
                'A', 'Verified explanation.', ?, ?, 1, 'mcq', 'medium'
            )
            """,
            (chunk_id, f"Daily set question #{i}?", sha, page_num),
        )


def test_daily_set_timer_grace_timeout_and_4_day_mastery_gate(tmp_path, monkeypatch):
    t0 = datetime(2026, 11, 20, 10, 0, 0, tzinfo=timezone.utc)
    client, db_path, clock = _setup_client(tmp_path, monkeypatch, t0)

    with closing(sqlite3.connect(db_path)) as conn, conn:
        _seed_shared_questions(conn, count=55)

    creds = {"email": "daily@example.com", "password": "StudentPass123!", "name": "Daily Student"}
    assert client.post("/auth/signup", json=creds).status_code == 201
    login = client.post("/auth/login", json={**creds, "role": "student"}).json()
    student_id = login["user"]["id"]
    headers = {"Authorization": f"Bearer {login['session_token']}"}

    # Start Day 1 set (10 items, closes at 23:59:59 Vietnam time)
    started = client.post(
        "/daily-sets/start",
        json={"course": "CSC10007", "concept": "paging"},
        headers=headers,
    )
    assert started.status_code == 200
    body = started.json()
    assert body["resumed"] is False
    assert body["total_items"] == 10
    assert body["closes_at"] == "2026-11-20T16:59:59+00:00"
    set_id = body["set_id"]

    # Re-calling /start resumes the same open set
    resumed = client.post(
        "/daily-sets/start",
        json={"course": "CSC10007", "concept": "paging"},
        headers=headers,
    ).json()
    assert resumed["set_id"] == set_id
    assert resumed["resumed"] is True

    # Item 1: answered within 60s + 2s grace -> updates mastery
    clock.advance(seconds=61)
    r1 = client.post(
        f"/daily-sets/{set_id}/items/1/submit",
        json={"answer": "A", "confidence": "HIGH"},
        headers=headers,
    ).json()
    assert r1["timed_out"] is False
    assert r1["correct"] is True
    assert r1["updated_mastery"]["posterior"] > 0.30
    prior_before_timeout = r1["updated_mastery"]["posterior"]

    # Item 2: submitted after 63s (> 60s + 2s grace) -> timed_out=True, mastery unchanged
    clock.advance(seconds=63)
    r2 = client.post(
        f"/daily-sets/{set_id}/items/2/submit",
        json={"answer": "A", "confidence": "LOW"},
        headers=headers,
    ).json()
    assert r2["timed_out"] is True
    assert r2["updated_mastery"]["posterior"] == prior_before_timeout

    # Record 3 integrity events -> flags set for instructor audit
    for ev in ("tab_blur", "visibility_hidden", "paste_blocked"):
        ev_res = client.post(
            f"/daily-sets/{set_id}/integrity",
            json={"item_position": 3, "event_type": ev},
            headers=headers,
        ).json()
    assert ev_res["flagged"] is True

    # Complete remaining items 3..10 on Day 1
    for pos in range(3, 11):
        clock.advance(seconds=5)
        client.post(
            f"/daily-sets/{set_id}/items/{pos}/submit",
            json={"answer": "A", "confidence": "HIGH"},
            headers=headers,
        )

    # After 1 complete day with high P(L) >= 0.85, status must still be "Developing" (1/4 days)
    m1 = client.get(f"/students/{student_id}/mastery", headers=headers).json()["mastery"][0]
    assert m1["p_learn"] >= 0.85
    assert m1["complete_days"] == 1
    assert m1["days_required"] == 4
    assert m1["mastery_label"] == "Developing"

    # Day 2: complete only 7/10 items (incomplete day) -> complete_days must remain 1
    clock.advance(days=1)
    refreshed = client.post("/auth/login", json={**creds, "role": "student"}).json()
    headers = {"Authorization": f"Bearer {refreshed['session_token']}"}
    s_inc = client.post(
        "/daily-sets/start",
        json={"course": "CSC10007", "concept": "paging"},
        headers=headers,
    ).json()
    for pos in range(1, 8):
        clock.advance(seconds=5)
        client.post(
            f"/daily-sets/{s_inc['set_id']}/items/{pos}/submit",
            json={"answer": "A", "confidence": "HIGH"},
            headers=headers,
        )
    m_inc = client.get(f"/students/{student_id}/mastery", headers=headers).json()["mastery"][0]
    assert m_inc["complete_days"] == 1
    assert m_inc["mastery_label"] == "Developing"

    # Complete 3 more full days -> reaches 4/4 days and unlocks "Mastered"
    for _ in range(3):
        clock.advance(days=1)
        refreshed = client.post("/auth/login", json={**creds, "role": "student"}).json()
        headers = {"Authorization": f"Bearer {refreshed['session_token']}"}
        s_day = client.post(
            "/daily-sets/start",
            json={"course": "CSC10007", "concept": "paging"},
            headers=headers,
        ).json()
        for pos in range(1, 11):
            clock.advance(seconds=5)
            client.post(
                f"/daily-sets/{s_day['set_id']}/items/{pos}/submit",
                json={"answer": "A", "confidence": "HIGH"},
                headers=headers,
            )

    m_done = client.get(f"/students/{student_id}/mastery", headers=headers).json()["mastery"][0]
    assert m_done["complete_days"] == 4
    assert m_done["mastery_label"] == "Mastered"


def test_concept_map_draft_excludes_private_docs_and_approves_atomically(tmp_path, monkeypatch):
    t0 = datetime(2026, 11, 20, 12, 0, 0, tzinfo=timezone.utc)
    client, db_path, _ = _setup_client(tmp_path, monkeypatch, t0)

    inst = {
        "email": "inst_map@example.com",
        "password": "InstructorPass123!",
        "name": "Prof. Map",
        "role": "instructor",
        "access_code": "INST-2026",
    }
    assert client.post("/auth/signup", json=inst).status_code == 201
    inst_token = client.post(
        "/auth/login",
        json={"email": inst["email"], "password": inst["password"], "role": "instructor"},
    ).json()["session_token"]
    inst_headers = {"Authorization": f"Bearer {inst_token}"}

    stu = {"email": "stu_map@example.com", "password": "StudentPass123!", "name": "Stu Map"}
    assert client.post("/auth/signup", json=stu).status_code == 201
    stu_login = client.post("/auth/login", json={**stu, "role": "student"}).json()
    stu_id = stu_login["user"]["id"]

    # Insert one student_private doc (must be ignored) and one course_shared doc with "Paging -> Demand Paging"
    with closing(sqlite3.connect(db_path)) as conn, conn:
        priv_doc = conn.execute(
            """
            INSERT INTO documents (course_code, uploaded_by, filename, file_type, sha256, page_count, scope, owner_id)
            VALUES ('CSC10007', ?, 'private.pdf', 'PDF', ?, 1, 'student_private', ?)
            """,
            (stu_id, "b" * 64, stu_id),
        ).lastrowid
        conn.execute(
            "INSERT INTO slide_chunks (document_id, page_number, chunk_index, content) VALUES (?, 1, 0, 'SecretTopic -> HiddenNode')",
            (priv_doc,),
        )

        shared_doc = conn.execute(
            """
            INSERT INTO documents (course_code, uploaded_by, filename, file_type, sha256, page_count, scope, owner_id)
            VALUES ('CSC10007', 1, 'lecture_new.pdf', 'PDF', ?, 1, 'course_shared', NULL)
            """,
            ("c" * 64,),
        ).lastrowid
        conn.execute(
            "INSERT INTO slide_chunks (document_id, page_number, chunk_index, content) VALUES (?, 1, 0, 'Paging -> Demand Paging')",
            (shared_doc,),
        )

    built = client.post("/concept-map/build", json={"course": "CSC10007"}, headers=inst_headers)
    assert built.status_code == 200
    draft_data = built.json()
    draft_id = draft_data["draft_id"]
    concept_ids = {c["id"] for c in draft_data["draft"]["concepts"]}
    assert any(cid == "demand_paging" or cid.endswith("_demand_paging") for cid in concept_ids)
    assert "hidden_node" not in concept_ids

    approved = client.post(f"/concept-map/draft/{draft_id}/approve", headers=inst_headers)
    assert approved.status_code == 200
    assert approved.json()["status"] == "APPROVED"

    with closing(sqlite3.connect(db_path)) as conn:
        live = conn.execute("SELECT id FROM concepts WHERE id = 'demand_paging' OR id LIKE '%_demand_paging'").fetchone()
        assert live is not None

def test_mastery_threshold_is_separate_from_retrieval(tmp_path, monkeypatch):
    client, db_path, _ = _setup_client(
        tmp_path, monkeypatch, datetime(2026, 11, 20, 10, tzinfo=timezone.utc)
    )
    creds = {"email": "mastery@example.com", "password": "StudentPass123!", "name": "Mastery Student"}
    assert client.post("/auth/signup", json=creds).status_code == 201
    login = client.post("/auth/login", json=creds).json()
    user_id = login["user"]["id"]
    headers = {"Authorization": f"Bearer {login['session_token']}"}
    params = client.get("/parameters", headers=headers).json()
    assert params["tauMastery"] == 0.85
    assert params["tau"] == 0.60
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            "INSERT INTO student_mastery (student_id, concept_id, p_learn, updated_at) VALUES (?, 'paging', 0.75, ?)",
            (user_id, "2026-11-20T10:00:00+00:00"),
        )
        for day in range(16, 20):
            ts = f"2026-11-{day}T10:00:00+00:00"
            conn.execute(
                """INSERT INTO daily_sets (student_id, course_code, concept_id, set_date, closes_at,
                                          status, resolved_count, created_at)
                   VALUES (?, 'CSC10007', 'paging', ?, ?, 'complete', 10, ?)""",
                (user_id, ts[:10], ts, ts),
            )
    mastery = client.get(f"/students/{user_id}/mastery", headers=headers).json()["mastery"]
    assert mastery[0]["complete_days"] == 4
    assert mastery[0]["mastery_label"] == "Developing"
    update = client.put("/parameters", json={"tauMastery": 0.70}, headers=_instructor_headers(client))
    assert update.status_code == 200
    assert update.json()["tauMastery"] == 0.70 and update.json()["tau"] == 0.60
    mastery = client.get(f"/students/{user_id}/mastery", headers=headers).json()["mastery"]
    assert mastery[0]["mastery_label"] == "Mastered"



def test_daily_set_crosses_vietnam_midnight(tmp_path, monkeypatch):
    client, db_path, clock = _setup_client(
        tmp_path, monkeypatch, datetime(2026, 11, 20, 16, 59, 58, tzinfo=timezone.utc)
    )
    with closing(sqlite3.connect(db_path)) as conn, conn:
        _seed_shared_questions(conn)
    creds = {"email": "midnight@example.com", "password": "StudentPass123!", "name": "Midnight Student"}
    assert client.post("/auth/signup", json=creds).status_code == 201
    token = client.post("/auth/login", json=creds).json()["session_token"]
    headers = {"Authorization": f"Bearer {token}"}
    payload = {"course": "CSC10007", "concept": "paging"}
    first = client.post("/daily-sets/start", json=payload, headers=headers).json()
    assert first["set_date"] == "2026-11-20"
    assert first["closes_at"] == "2026-11-20T16:59:59+00:00"
    clock.advance(seconds=2)
    second = client.post("/daily-sets/start", json=payload, headers=headers).json()
    assert second["set_date"] == "2026-11-21"
    assert second["set_id"] != first["set_id"]
    assert client.get(f"/daily-sets/{first['set_id']}", headers=headers).json()["status"] == "expired"

def _instructor_headers(client):
    creds = {"email": "instructor-ai@example.com", "password": "InstructorPass123!", "role": "instructor"}
    signup = {**creds, "name": "AI Instructor", "access_code": "INST-2026"}
    assert client.post("/auth/signup", json=signup).status_code == 201
    return {"Authorization": "Bearer " + client.post("/auth/login", json=creds).json()["session_token"]}


def test_generated_daily_pool_is_persisted_and_reused(tmp_path, monkeypatch):
    from ai_agent.modules import quiz_maker

    client, db_path, _ = _setup_client(
        tmp_path, monkeypatch, datetime(2026, 11, 20, 19, tzinfo=timezone.utc)
    )
    headers = _instructor_headers(client)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        doc = conn.execute(
            """INSERT INTO documents (course_code, filename, file_type, sha256)
               VALUES ('CSC10007', 'Paging lecture.pdf', 'PDF', ?)""",
            ("b" * 64,),
        ).lastrowid
        conn.execute(
            "INSERT INTO slide_chunks (document_id, page_number, content) VALUES (?, 4, 'Paging tables and paging policy')",
            (doc,),
        )
    calls = []

    def fake_generate(**kwargs):
        calls.append(kwargs)
        assert all(s["scope"] == "course_shared" for s in kwargs["slides"])
        source = kwargs["slides"][0]
        return {"items": [
            {"question_type": "fill_blank", "difficulty": "medium", "question": f"Item {i} ____",
             "options": None, "correct_answer": "paging", "accepted_answers": ["paging"],
             "rubric": None, "explanation": f"See (p. {source['page']}).",
             "slide_id": source["slide_id"], "page": source["page"]}
            for i in range(40)
        ]}

    monkeypatch.setattr(quiz_maker, "generate_question_pool", fake_generate)
    payload = {"course": "CSC10007", "concept": "paging"}
    first = client.post("/pools/generate", json=payload, headers=headers)
    assert first.status_code == 200
    assert first.json()["question_count"] == 40
    assert first.json()["pool_date"] == "2026-11-21"
    second = client.post("/pools/generate", json=payload, headers=headers)
    assert second.json()["reused"] is True
    assert len(calls) == 1
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT count(*) FROM pool_questions").fetchone()[0] == 40

def test_reviewable_essay_and_cited_ai_map_use_shared_slides(tmp_path, monkeypatch):
    from app.routers import concept_map, daily_sets

    client, db_path, _ = _setup_client(
        tmp_path, monkeypatch, datetime(2026, 11, 20, 10, tzinfo=timezone.utc)
    )
    instructor = _instructor_headers(client)
    creds = {"email": "essay@example.com", "password": "StudentPass123!", "name": "Essay Student"}
    student = client.post("/auth/signup", json=creds).json()
    login = client.post("/auth/login", json=creds).json()
    headers = {"Authorization": f"Bearer {login['session_token']}"}
    with closing(sqlite3.connect(db_path)) as conn, conn:
        doc_id = conn.execute(
            "INSERT INTO documents (course_code, filename, file_type, sha256) VALUES ('CSC10007','Paging.pdf','PDF',?)",
            ("f" * 64,),
        ).lastrowid
        chunk_id = conn.execute(
            "INSERT INTO slide_chunks (document_id, page_number, content) VALUES (?, 3, 'Paging divides memory into pages.')",
            (doc_id,),
        ).lastrowid
        question_id = conn.execute(
            """INSERT INTO questions (course_code, concept_id, chunk_id, stem, options_json, correct_answer,
                                      cited_sha256, cited_page, question_type, rubric_json)
               VALUES ('CSC10007', 'paging', ?, 'Explain paging', '[]', 'Divide memory into pages.',
                       ?, 3, 'short_essay', ?)""",
            (chunk_id, "f" * 64, '{"criteria":["Define paging","Explain pages"]}'),
        ).lastrowid
        set_id = conn.execute(
            """INSERT INTO daily_sets (student_id, course_code, concept_id, set_date, closes_at, created_at)
               VALUES (?, 'CSC10007', 'paging', '2026-11-20', '2026-11-20T16:59:59+00:00', '2026-11-20T10:00:00+00:00')""",
            (student["id"],),
        ).lastrowid
        for position in (1, 2):
            if position == 2:
                question_id = conn.execute(
                    """INSERT INTO questions (course_code, concept_id, chunk_id, stem, options_json, correct_answer,
                                              cited_sha256, cited_page, question_type, rubric_json)
                       SELECT course_code, concept_id, chunk_id, stem, options_json, correct_answer,
                              cited_sha256, cited_page, question_type, rubric_json FROM questions WHERE id = ?""",
                    (question_id,),
                ).lastrowid
            conn.execute(
                """INSERT INTO daily_set_items (set_id, position, question_id, time_limit_s, started_at)
                   VALUES (?, ?, ?, 300, ?)""",
                (set_id, position, question_id, "2026-11-20T10:00:00+00:00" if position == 1 else None),
            )

    def map_proposal(slides, db_records):
        assert slides == db_records
        assert all(s["scope"] == "course_shared" for s in slides)
        return {
    "concepts": [
        {"id": "paging", "label": "Paging", "description": "Memory paging", "slide_ids": [str(chunk_id)], "page_range": [3, 3]},
        {"id": "new_concept", "label": "Page Units", "description": "Fixed-size pages", "slide_ids": [str(chunk_id)], "page_range": [3, 3]},
    ],
    "edges": [],
}

    monkeypatch.setattr(concept_map, "propose_concept_map", map_proposal)
    draft = client.post("/concept-map/build", json={"course": "CSC10007"}, headers=instructor)
    assert draft.status_code == 200, draft.text
    assert draft.json()["draft"]["generation_method"] == "gemini"
    assert any(link["page_number"] == 3 for link in draft.json()["draft"]["slide_links"])
    draft_id = draft.json()["draft_id"]
    res = client.post(f"/concept-map/draft/{draft_id}/approve", headers=instructor)
    assert res.status_code == 200, res.text

    def essay_proposal(**kwargs):
        assert kwargs["slides"] == kwargs["db_records"]
        assert kwargs["slides"][0]["scope"] == "course_shared"
        accepted = kwargs["student_answer"] == "A serious answer"
        return {"score": 0.8, "citation_verified": accepted, "needs_instructor_review": not accepted,
                "comment": "Cited grading feedback (p. 3)."}

    monkeypatch.setattr(daily_sets, "propose_essay_grade", essay_proposal)
    first = client.post(f"/daily-sets/{set_id}/items/1/submit", json={"answer": "A serious answer"}, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["score"] == 0.8
    assert first.json()["explanation"] == "Cited grading feedback (p. 3)."
    second = client.post(f"/daily-sets/{set_id}/items/2/submit", json={"answer": "Ungraded"}, headers=headers)
    assert second.status_code == 200, second.text
    feedback = second.json()
    assert feedback["needs_instructor_review"] and feedback["score"] is None
    assert feedback["updated_mastery"]["prior"] == feedback["updated_mastery"]["posterior"]


def test_flashcard_api_excludes_other_courses_and_private_owners(tmp_path, monkeypatch):
    from ai_agent.modules import flashcard_writer

    client, db_path, _ = _setup_client(
        tmp_path, monkeypatch, datetime(2026, 11, 20, 10, tzinfo=timezone.utc)
    )
    students = []
    for name in ("owner", "other"):
        creds = {"email": f"{name}@example.com", "password": "StudentPass123!", "name": name}
        assert client.post("/auth/signup", json=creds).status_code == 201
        students.append(client.post("/auth/login", json=creds).json())
    owner, other = (s["user"]["id"] for s in students)

    with closing(sqlite3.connect(db_path)) as conn, conn:
        chunk_ids = {}
        for course, filename, scope, student_id, digest in (
            ("CSC10007", "Class.pdf", "course_shared", None, "1"),
            ("CSC10007", "Mine.pdf", "student_private", owner, "2"),
            ("CSC10007", "Other.pdf", "student_private", other, "3"),
            ("CSC10002", "ForeignCourse.pdf", "course_shared", None, "4"),
        ):
            doc_id = conn.execute(
                '''INSERT INTO documents (course_code, filename, file_type, sha256, scope, owner_id)
                   VALUES (?, ?, 'PDF', ?, ?, ?)''',
                (course, filename, digest * 64, scope, student_id),
            ).lastrowid
            chunk_ids[filename] = str(conn.execute(
                "INSERT INTO slide_chunks (document_id, page_number, content) VALUES (?, ?, ?)",
                (doc_id, int(digest), f"FlashcardKeyword {filename}"),
            ).lastrowid)

    def fake_model(**kwargs):
        prompt = kwargs["user_prompt"]
        assert "Class.pdf" in prompt and "Mine.pdf" in prompt
        assert "Other.pdf" not in prompt and "ForeignCourse.pdf" not in prompt
        return json.dumps({"cards": [
            {"front": filename, "back": f"Source (p. {page}).", "slide_id": chunk_ids[filename], "page": page}
            for page, filename in enumerate(chunk_ids, 1)
        ]})

    monkeypatch.setattr(flashcard_writer, "generate_llm_response", fake_model)
    headers = {"Authorization": f"Bearer {students[0]['session_token']}"}
    result = client.post("/flashcards/generate",
                         json={"course": "CSC10007", "concept": "FlashcardKeyword"}, headers=headers)
    assert result.status_code == 200, result.text
    assert [(card["source"], card["owner_id"]) for card in result.json()["cards"]] == [
        ("Class.pdf p. 1", None), ("Mine.pdf p. 2", owner),
    ]
