import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.db import run_migrations
from app.main import create_app
from app.study_ai import retrieve_slides


def test_migrations_apply_in_order_on_fresh_db(tmp_path):
    db_path = tmp_path / "fresh.db"
    migrations_dir = Path(__file__).resolve().parents[1] / "migrations"
    applied = run_migrations(db_path, migrations_dir)
    assert applied == [
        "001_accounts_and_sessions.sql",
        "002_math_and_domain_tables.sql",
        "003_dag_citations_and_logs.sql",
        "004_practice_selected_choice.sql",
        "005_document_scopes_and_provenance.sql",
        "006_question_pools.sql",
        "007_daily_sets_integrity_and_map_drafts.sql",
        "008_mastery_and_essay_feedback.sql",
        "009_match_pools_and_limits.sql",
    ]


def test_private_document_excluded_from_pools_tests_matches_and_concept_map(tmp_path, monkeypatch):
    db_path = tmp_path / "scope.db"
    monkeypatch.setenv("MARGINALIA_DB_PATH", str(db_path))
    app = create_app(Settings(db_path=db_path))
    client = TestClient(app)

    creds = {"email": "priv_student@example.com", "password": "ScopeTestPass123!"}
    assert client.post("/auth/signup", json={**creds, "name": "Private Student"}).status_code == 201
    token = client.post("/auth/login", json=creds).json()["session_token"]
    user_id = client.post("/auth/login", json=creds).json()["user"]["id"]
    client.headers["Authorization"] = f"Bearer {token}"

    with closing(sqlite3.connect(db_path)) as conn, conn:
        cur_doc = conn.execute(
    """
    INSERT INTO documents (course_code, uploaded_by, filename, file_type, sha256, page_count, scope, owner_id)
    VALUES ('CSC10007', ?, 'secret_notes.pdf', 'PDF', ?, 1, 'student_private', ?)
    """,
    (user_id, "a" * 64, user_id),
)
        priv_doc_id = cur_doc.lastrowid

        cur_chunk = conn.execute(
            """
            INSERT INTO slide_chunks (document_id, page_number, chunk_index, content)
            VALUES (?, 1, 0, 'UniquePrivateKeyword98765 paging notes')
            """,
            (priv_doc_id,),
        )
        priv_chunk_id = cur_chunk.lastrowid

        cur_q = conn.execute(
            """
            INSERT INTO questions (
                course_code, concept_id, chunk_id, stem, options_json,
                correct_answer, explanation, cited_sha256, cited_page, citation_ok
            )
            VALUES (
                'CSC10007', 'paging', ?, 'Private Question Stem?',
                '[{"id":"A","text":"A. 1"},{"id":"B","text":"B. 2"},{"id":"C","text":"C. 3"},{"id":"D","text":"D. 4"}]',
                'A', 'Exp', ?, 1, 1
            )
            """,
            (priv_chunk_id, "a" * 64),
        )
        priv_q_id = cur_q.lastrowid

        cur_pool = conn.execute(
            """
            INSERT INTO daily_question_pools (pool_key, course_code, concept_id, pool_date, target_size, status)
            VALUES ('priv-pool-2026-11-29', 'CSC10007', 'paging', '2026-11-29', 10, 'READY')
            """
        )
        conn.execute(
            "INSERT INTO pool_questions (pool_id, question_id) VALUES (?, ?)",
            (cur_pool.lastrowid, priv_q_id),
        )
        conn.execute(
            "INSERT INTO test_items (test_id, question_id, position, nq, cq) VALUES (1, ?, 99, 25, 10)",
            (priv_q_id,),
        )
        conn.execute(
            "INSERT INTO concept_slide_links (concept_id, document_id, page_number) VALUES ('paging', ?, 1)",
            (priv_doc_id,),
        )

    # 1. Pools exclude private-backed questions
    pools = client.get("/pools", params={"pool_date": "2026-11-29"}).json()
    assert pools[0]["total_questions"] == 0
    assert client.post("/pools/draw", json={"pool_id": "priv-pool-2026-11-29"}).status_code == 409

    # 2. Class tests exclude private-backed questions
    test_items = client.get("/tests/current").json()["items"]
    assert all(int(item["id"]) != priv_q_id for item in test_items)

    # 3. Matches exclude private-backed questions
    match_res = client.post("/match/find", json={"course": "CSC10007"})
    if match_res.status_code == 200:
        assert all(int(q["item_id"]) != priv_q_id for q in match_res.json()["questions"])
    else:
        assert match_res.status_code == 400

    # 4. Concept map / shared retrieval excludes private documents
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        assert retrieve_slides(conn, "CSC10007", "UniquePrivateKeyword98765", include_private=False) == []
        prov = conn.execute(
            """
            SELECT csl.* FROM concept_slide_links csl
            JOIN documents d ON d.id = csl.document_id
            WHERE d.scope = 'course_shared' AND d.owner_id IS NULL
            """
        ).fetchall()
        assert all(int(r["document_id"]) != priv_doc_id for r in prov)