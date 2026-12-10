import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


def _make_app_client(tmp_path, monkeypatch, access_code: str = "INST-SECRET-2026"):
    db_path = tmp_path / "marginalia_m4.db"
    monkeypatch.setenv("MARGINALIA_DB_PATH", str(db_path))
    monkeypatch.setenv("MARGINALIA_INSTRUCTOR_ACCESS_CODE", access_code)
    from app.config import Settings
    from app.main import create_app

    app = create_app(Settings())
    return TestClient(app), db_path


def _seed_pool_questions(
    conn: sqlite3.Connection,
    *,
    course_code: str = "CSC10007",
    concept_id: str = "paging",
    pool_key: str = "paging-2026-11-26",
    pool_date: str = "2026-11-26",
    total_per_type: int = 15,
) -> tuple[int, list[int]]:
    chunk = conn.execute(
        """
        SELECT sc.id AS chunk_id, sc.page_number, d.sha256
        FROM slide_chunks sc
        JOIN documents d ON d.id = sc.document_id
        WHERE d.course_code = ?
        ORDER BY sc.id
        LIMIT 1
        """,
        (course_code,),
    ).fetchone()
    assert chunk is not None
    chunk_id, page_number, sha256 = int(chunk[0]), int(chunk[1]), str(chunk[2])

    cur = conn.execute(
        """
        INSERT INTO daily_question_pools (pool_key, course_code, concept_id, pool_date, target_size, status)
        VALUES (?, ?, ?, ?, 50, 'READY')
        """,
        (pool_key, course_code, concept_id, pool_date),
    )
    pool_id = int(cur.lastrowid)

    difficulties = ("easy", "medium", "hard")
    question_ids: list[int] = []
    idx = 0
    for q_type in ("mcq", "fill_blank", "short_essay"):
        for n in range(total_per_type):
            idx += 1
            diff = difficulties[n % len(difficulties)]
            if q_type == "mcq":
                options_json = json.dumps(
                    [
                        {"id": "A", "text": f"A. Option {idx}A"},
                        {"id": "B", "text": f"B. Option {idx}B"},
                        {"id": "C", "text": f"C. Option {idx}C"},
                        {"id": "D", "text": f"D. Option {idx}D"},
                    ]
                )
                correct_answer = "A"
                accepted_json = None
                rubric_json = None
            elif q_type == "fill_blank":
                options_json = "[]"
                correct_answer = f"answer-{idx}"
                accepted_json = json.dumps([f"answer-{idx}", f"ans-{idx}"])
                rubric_json = None
            else:
                options_json = "[]"
                correct_answer = f"rubric-model-answer-{idx}"
                accepted_json = None
                rubric_json = json.dumps({"criteria": ["Mentions page tables"]})

            q_cur = conn.execute(
                """
                INSERT INTO questions (
                    course_code, concept_id, chunk_id, stem, options_json,
                    correct_answer, explanation, cited_sha256, cited_page,
                    citation_ok, question_type, accepted_answers_json, rubric_json, difficulty
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
                """,
                (
                    course_code,
                    concept_id,
                    chunk_id,
                    f"[{q_type}/{diff}] Pool question #{idx}?",
                    options_json,
                    correct_answer,
                    f"Secret explanation #{idx} (p. {page_number}).",
                    sha256,
                    page_number,
                    q_type,
                    accepted_json,
                    rubric_json,
                    diff,
                ),
            )
            qid = int(q_cur.lastrowid)
            question_ids.append(qid)
            conn.execute(
                "INSERT INTO pool_questions (pool_id, question_id) VALUES (?, ?)",
                (pool_id, qid),
            )
    return pool_id, question_ids


def test_login_role_check_matches_wrong_password_error_and_lockout(tmp_path, monkeypatch):
    client, _ = _make_app_client(tmp_path, monkeypatch)

    student_creds = {
        "email": "stu_role@example.com",
        "password": "StrongPassword123!",
        "name": "Role Student",
        "role": "student",
    }
    assert client.post("/auth/signup", json=student_creds).status_code == 201

    wrong_pw = client.post(
        "/auth/login",
        json={"email": student_creds["email"], "password": "WrongPassword!", "role": "student"},
    )
    wrong_role = client.post(
        "/auth/login",
        json={"email": student_creds["email"], "password": student_creds["password"], "role": "instructor"},
    )
    unknown_email = client.post(
        "/auth/login",
        json={"email": "nobody@example.com", "password": "WrongPassword!", "role": "student"},
    )
    assert wrong_pw.status_code == 401
    assert wrong_role.status_code == 401
    assert unknown_email.status_code == 401
    assert wrong_role.json() == wrong_pw.json() == unknown_email.json()
    assert wrong_role.json()["detail"] == "email, password, or role is incorrect"

    # Case-insensitive role label works for valid login, but student cannot access instructor endpoints
    student_login = client.post(
        "/auth/login",
        json={"email": student_creds["email"], "password": student_creds["password"], "role": "Student"},
    )
    assert student_login.status_code == 200
    student_body = student_login.json()
    assert student_body["user"]["role"] == "student"
    assert student_body["user"]["student_id"] == student_body["user"]["id"]

    stu_headers = {"Authorization": f"Bearer {student_body['session_token']}"}
    assert client.post("/parameters", json={"K": 24}, headers=stu_headers).status_code == 403
    assert client.post("/tests/1/close", headers=stu_headers).status_code == 403
    assert client.post("/auth/unlock", json={"email": student_creds["email"]}, headers=stu_headers).status_code == 403

    # Instructor signup and login role check
    inst_creds = {
        "email": "prof@example.com",
        "password": "InstructorPass123!",
        "name": "Prof. Ada",
        "role": "Instructor",
        "access_code": "INST-SECRET-2026",
    }
    assert client.post("/auth/signup", json=inst_creds).status_code == 201

    inst_as_student = client.post(
        "/auth/login",
        json={"email": inst_creds["email"], "password": inst_creds["password"], "role": "student"},
    )
    inst_omitted_role = client.post(
        "/auth/login",
        json={"email": inst_creds["email"], "password": inst_creds["password"]},
    )
    assert inst_as_student.status_code == 401
    assert inst_omitted_role.status_code == 401
    assert inst_as_student.json() == wrong_pw.json()
    assert inst_omitted_role.json() == wrong_pw.json()

    inst_login = client.post(
        "/auth/login",
        json={"email": inst_creds["email"], "password": inst_creds["password"], "role": "Instructor"},
    )
    assert inst_login.status_code == 200
    inst_body = inst_login.json()
    assert inst_body["user"]["role"] == "instructor"
    assert inst_body["user"]["student_id"] is None

    inst_headers = {"Authorization": f"Bearer {inst_body['session_token']}"}
    assert client.post("/parameters", json={"K": 24}, headers=inst_headers).status_code == 200
    assert client.post("/auth/unlock", json={"email": student_creds["email"]}, headers=inst_headers).status_code == 200
    assert client.post("/tests/1/close", headers=inst_headers).status_code == 200

    # Lockout parity: 5 role-mismatch failures trigger 429 just like wrong passwords
    lock_student = {
        "email": "lockout_role@example.com",
        "password": "StrongPassword123!",
        "name": "Lockout Student",
        "role": "student",
    }
    assert client.post("/auth/signup", json=lock_student).status_code == 201
    for _ in range(4):
        r = client.post(
            "/auth/login",
            json={"email": lock_student["email"], "password": lock_student["password"], "role": "instructor"},
        )
        assert r.status_code == 401
    fifth = client.post(
        "/auth/login",
        json={"email": lock_student["email"], "password": lock_student["password"], "role": "instructor"},
    )
    assert fifth.status_code == 401
    locked = client.post(
        "/auth/login",
        json={"email": lock_student["email"], "password": lock_student["password"], "role": "student"},
    )
    assert locked.status_code == 429


def test_instructor_signup_requires_valid_access_code(tmp_path, monkeypatch):
    # 1. Fail closed when MARGINALIA_INSTRUCTOR_ACCESS_CODE is unset/empty
    unconfigured_dir = tmp_path / "unconfigured"
    unconfigured_dir.mkdir()
    client_no_cfg, db_no_cfg = _make_app_client(unconfigured_dir, monkeypatch, access_code="")

    for code in (None, "", "   ", "ANY-CODE"):
        res = client_no_cfg.post(
            "/auth/signup",
            json={
                "email": "prof_unconfigured@example.com",
                "password": "InstructorPass123!",
                "name": "Prof Blocked",
                "role": "instructor",
                "access_code": code,
            },
        )
        assert res.status_code == 403
        assert res.json()["detail"] == "invalid or missing instructor access code"
    with closing(sqlite3.connect(db_no_cfg)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0

    # 2. Enforced when configured
    configured_dir = tmp_path / "configured"
    configured_dir.mkdir()
    client, db_path = _make_app_client(configured_dir, monkeypatch, access_code="FACULTY-2026")

    for bad_code in (None, "", "   ", "faculty-2026", "WRONG"):
        res = client.post(
            "/auth/signup",
            json={
                "email": "prof1@example.com",
                "password": "InstructorPass123!",
                "name": "Prof One",
                "role": "instructor",
                "access_code": bad_code,
            },
        )
        assert res.status_code == 403

    # Valid access code creates instructor account without student_elo row
    ok = client.post(
        "/auth/signup",
        json={
            "email": "prof1@example.com",
            "password": "InstructorPass123!",
            "name": "Prof One",
            "role": "instructor",
            "access_code": "  FACULTY-2026  ",
        },
    )
    assert ok.status_code == 201
    body = ok.json()
    assert body["role"] == "instructor"
    assert body["student_id"] is None

    # Duplicate email with wrong code must still return 403, not 409
    dup_wrong_code = client.post(
        "/auth/signup",
        json={
            "email": "prof1@example.com",
            "password": "InstructorPass123!",
            "name": "Prof One",
            "role": "instructor",
            "access_code": "WRONG",
        },
    )
    assert dup_wrong_code.status_code == 403

    # Student signup does not require access_code and creates student_elo
    stu = client.post(
        "/auth/signup",
        json={
            "email": "stu1@example.com",
            "password": "StudentPass123!",
            "name": "Stu One",
        },
    )
    assert stu.status_code == 201
    assert stu.json()["role"] == "student"

    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM student_elo WHERE student_id = ?", (body["id"],)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM student_elo WHERE student_id = ?", (stu.json()["id"],)).fetchone()[0] == 1

    # Validation error (422) strips/redacts password and access_code
    secret_code = "TOP-SECRET-CODE-" + ("X" * 130)
    bad_val = client.post(
        "/auth/signup",
        json={
            "email": "prof2@example.com",
            "password": "badpw12",
            "name": "Prof Two",
            "role": "instructor",
            "access_code": secret_code,
        },
    )
    assert bad_val.status_code == 422
    assert "TOP-SECRET-CODE" not in bad_val.text
    assert "badpw12" not in bad_val.text


def test_migration_005_applies_to_fresh_and_existing_db(tmp_path):
    from app.db import run_migrations

    migrations_dir = Path(__file__).resolve().parent.parent / "migrations"
    fresh_db = tmp_path / "fresh.db"
    applied_fresh = run_migrations(fresh_db, migrations_dir)
    assert "006_question_pools.sql" in applied_fresh

    with closing(sqlite3.connect(fresh_db)) as conn:
        q_rows = conn.execute("SELECT id, question_type, difficulty FROM questions ORDER BY id").fetchall()
        assert q_rows == [(1, "mcq", "medium"), (2, "mcq", "medium"), (3, "mcq", "medium")]

        # Trigger: invalid concept_id for course is rejected
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO daily_question_pools (pool_key, course_code, concept_id, pool_date)
                VALUES ('bad-pool', 'CSC10007', 'trees', '2026-11-26')
                """
            )

        # ALL_COURSE is allowed
        conn.execute(
            """
            INSERT INTO daily_question_pools (pool_key, course_code, concept_id, pool_date)
            VALUES ('all-os-2026-11-26', 'CSC10007', 'ALL_COURSE', '2026-11-26')
            """
        )
        # Concept-specific pool rejects question from another concept
        conn.execute(
            """
            INSERT INTO daily_question_pools (pool_key, course_code, concept_id, pool_date)
            VALUES ('paging-only', 'CSC10007', 'paging', '2026-11-26')
            """
        )
        paging_pool_id = conn.execute(
            "SELECT id FROM daily_question_pools WHERE pool_key = 'paging-only'"
        ).fetchone()[0]
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO pool_questions (pool_id, question_id) VALUES (?, 1)",
                (paging_pool_id,),
            )

   # Apply migration 007 onto a copy of a pre-007 database
    existing_copy = tmp_path / "existing_copy.db"
    pre_007 = [
        m.name for m in sorted(migrations_dir.glob("*.sql"))
        if m.name < "007_daily_sets_integrity_and_map_drafts.sql"
    ]
    for name in pre_007:
        with closing(sqlite3.connect(existing_copy)) as conn, conn:
            conn.executescript((migrations_dir / name).read_text(encoding="utf-8"))
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, '2026-01-01T00:00:00Z')",
                (name,),
            )
    applied_existing = run_migrations(existing_copy, migrations_dir)
    assert applied_existing == [
        "007_daily_sets_integrity_and_map_drafts.sql",
        "008_mastery_and_essay_feedback.sql",
        "009_match_pools_and_limits.sql",
    ]
    with closing(sqlite3.connect(existing_copy)) as conn:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert {"daily_question_pools", "pool_questions", "pool_draws", "pool_draw_items"}.issubset(tables)


def test_pool_draw_no_repeats_balanced_and_isolated(tmp_path, monkeypatch):
    client, db_path = _make_app_client(tmp_path, monkeypatch)

    with closing(sqlite3.connect(db_path)) as conn, conn:
        _, seeded_ids = _seed_pool_questions(conn, total_per_type=15)
        assert len(seeded_ids) == 45

    # Student A signs up & logs in
    stu_a = {"email": "pool_a@example.com", "password": "StudentPass123!", "name": "Student A"}
    assert client.post("/auth/signup", json=stu_a).status_code == 201
    token_a = client.post("/auth/login", json={**stu_a, "role": "student"}).json()["session_token"]
    headers_a = {"Authorization": f"Bearer {token_a}"}

    seen_a: list[int] = []
    expected_sizes = [10, 10, 10, 10, 5]
    expected_remaining = [35, 25, 15, 5, 0]
    for idx, (size, rem) in enumerate(zip(expected_sizes, expected_remaining)):
        res = client.post(
            "/pools/draw",
            json={"course": "CSC10007", "concept": "paging", "pool_date": "2026-11-26"},
            headers=headers_a,
        )
        assert res.status_code == 200
        body = res.json()
        assert body["pool_id"] == "paging-2026-11-26"
        assert len(body["draw"]) == size
        assert len(body["items"]) == size
        assert body["remaining_unseen"] == rem
        assert [it["item_id"] for it in body["items"]] == body["draw"]

        if idx < 4:
            types_seen = {it["question_type"] for it in body["items"]}
            assert types_seen == {"mcq", "fill_blank", "short_essay"}

        for it in body["items"]:
            assert "correct_answer" not in it
            assert "explanation" not in it
            assert "accepted_answers" not in it
            assert "accepted_answers_json" not in it
            assert "rubric" not in it
            assert "rubric_json" not in it
            if it["question_type"] == "mcq":
                assert len(it["choices"]) == 4
                assert it["time_limit_s"] == 60
            elif it["question_type"] == "fill_blank":
                assert it["choices"] is None
                assert it["time_limit_s"] == 90
            else:
                assert it["choices"] is None
                assert it["time_limit_s"] == 300
        seen_a.extend(body["draw"])

    assert len(seen_a) == 45
    assert len(set(seen_a)) == 45
    assert set(seen_a) == set(seeded_ids)

    # Exhausted pool returns 409 and does not create an empty draw row
    exhausted = client.post(
        "/pools/draw",
        json={"pool_id": "paging-2026-11-26"},
        headers=headers_a,
    )
    assert exhausted.status_code == 409

    # Student B has an independent unseen set from the same pool
    stu_b = {"email": "pool_b@example.com", "password": "StudentPass123!", "name": "Student B"}
    assert client.post("/auth/signup", json=stu_b).status_code == 201
    token_b = client.post("/auth/login", json={**stu_b, "role": "student"}).json()["session_token"]
    headers_b = {"Authorization": f"Bearer {token_b}"}

    draw_b = client.post(
        "/pools/draw",
        json={"course": "CSC10007", "concept": "Paging & Tables", "pool_date": "2026-11-26"},
        headers=headers_b,
    )
    assert draw_b.status_code == 200
    assert len(draw_b.json()["draw"]) == 10
    assert draw_b.json()["remaining_unseen"] == 35

    # Pool summaries & draw history match per student
    pools_a = client.get("/pools", params={"course": "CSC10007"}, headers=headers_a).json()
    assert pools_a == [
        {
            "pool_id": "paging-2026-11-26",
            "course_code": "CSC10007",
            "concept_id": "paging",
            "pool_date": "2026-11-26",
            "target_size": 50,
            "status": "READY",
            "total_questions": 45,
            "seen_count": 45,
            "remaining_unseen": 0,
        }
    ]
    pools_b = client.get("/pools", params={"course": "CSC10007"}, headers=headers_b).json()
    assert pools_b[0]["seen_count"] == 10
    assert pools_b[0]["remaining_unseen"] == 35

    draws_a = client.get("/pools/draws", headers=headers_a).json()
    draws_b = client.get("/pools/draws", headers=headers_b).json()
    assert len(draws_a) == 5
    assert len(draws_b) == 1

def test_pool_draw_all_course_and_citation_integrity(tmp_path, monkeypatch):
    client, db_path = _make_app_client(tmp_path, monkeypatch)

    with closing(sqlite3.connect(db_path)) as conn, conn:
        cur = conn.execute(
            """
            INSERT INTO daily_question_pools (pool_key, course_code, concept_id, pool_date, target_size, status)
            VALUES ('all-os-2026-11-26', 'CSC10007', 'ALL_COURSE', '2026-11-26', 50, 'READY')
            """
        )
        pool_id = int(cur.lastrowid)
        # Seeded questions 1, 2, 3 span page_repl, tlb, virtual_mem
        for qid in (1, 2, 3):
            conn.execute(
                "INSERT INTO pool_questions (pool_id, question_id) VALUES (?, ?)",
                (pool_id, qid),
            )
        # Tamper question 2's cited slide page number in slide_chunks
        conn.execute("UPDATE slide_chunks SET page_number = 99 WHERE id = 2")

    stu = {"email": "allcourse@example.com", "password": "StudentPass123!", "name": "All Course"}
    assert client.post("/auth/signup", json=stu).status_code == 201
    token = client.post("/auth/login", json={**stu, "role": "student"}).json()["session_token"]
    headers = {"Authorization": f"Bearer {token}"}

    res = client.post(
        "/pools/draw",
        json={"course": "CSC10007", "concept": "ALL_COURSE", "pool_date": "2026-11-26"},
        headers=headers,
    )
    assert res.status_code == 200
    body = res.json()
    # Question 2 was excluded due to citation mismatch; only 1 and 3 remain
    assert set(body["draw"]) == {1, 3}
    assert body["remaining_unseen"] == 0
    assert {it["concept_id"] for it in body["items"]} == {"page_repl", "virtual_mem"}

def test_cross_student_access_returns_403(tmp_path, monkeypatch):
    client, _ = _make_app_client(tmp_path, monkeypatch)

    stu_a = {"email": "student.a@example.com", "password": "StudentPass123!", "name": "Student A"}
    stu_b = {"email": "student.b@example.com", "password": "StudentPass123!", "name": "Student B"}

    res_a = client.post("/auth/signup", json=stu_a)
    res_b = client.post("/auth/signup", json=stu_b)
    assert res_a.status_code == 201
    assert res_b.status_code == 201

    id_a = res_a.json()["id"]
    id_b = res_b.json()["id"]

    login_a = client.post("/auth/login", json={**stu_a, "role": "student"})
    assert login_a.status_code == 200
    headers_a = {"Authorization": f"Bearer {login_a.json()['session_token']}"}

    # Student A can read their own protected endpoints (200 OK)
    for own_path in (
        f"/students/{id_a}/mastery",
        f"/students/{id_a}/elo",
        f"/students/{id_a}/matches",
        f"/students/{id_a}/test-scores",
        f"/mastery/{id_a}",
        f"/standing/{id_a}",
    ):
        ok_res = client.get(own_path, headers=headers_a)
        assert ok_res.status_code == 200, f"Expected 200 for own route {own_path}, got {ok_res.status_code}"

    # Student A accessing Student B's protected endpoints must fail with 403 Forbidden
    for other_path in (
        f"/students/{id_b}/mastery",
        f"/students/{id_b}/elo",
        f"/students/{id_b}/matches",
        f"/students/{id_b}/test-scores",
        f"/mastery/{id_b}",
        f"/standing/{id_b}",
    ):
        forbidden_res = client.get(other_path, headers=headers_a)
        assert forbidden_res.status_code == 403, (
            f"Expected 403 for cross-student route {other_path}, got {forbidden_res.status_code}"
        )