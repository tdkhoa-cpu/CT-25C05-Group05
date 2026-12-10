"""Integration tests for the maths through the real API.

These tests start the FastAPI app with a temporary SQLite database and check that
the routes produce the hand-calculated values from the proposal (Sections 3.1.4 and 3.2.4).

Run: python -m pytest tests/test_engine.py -v   (from the backend folder)
"""

import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client_and_db(tmp_path, monkeypatch):
    db_path = tmp_path / "marginalia_math.db"
    monkeypatch.setenv("MARGINALIA_DB_PATH", str(db_path))
    from app.config import Settings
    from app.main import create_app

    app = create_app(Settings(db_path=db_path))
    client = TestClient(app)
    creds = {"email": "math_student@example.com", "password": "MathUnitTest123!"}
    assert client.post("/auth/signup", json={**creds, "name": "Math Tester"}).status_code == 201
    login = client.post("/auth/login", json=creds)
    assert login.status_code == 200
    body = login.json()
    client.headers["Authorization"] = f"Bearer {body['session_token']}"
    return client, db_path, int(body["user"]["id"])


class _FixedRandom:
    """Stands in for the random module inside app.routers.engine only.

    Patching this name in the router (not the global random module) keeps the
    rest of the test process unaffected.
    """
    @staticmethod
    def shuffle(x):
        pass
    
    @staticmethod
    def choice(seq):
        return 60  # opponent offset: R_B = R_A + 60 = 1560

    @staticmethod
    def random():
        return 0.99  # opponent answers nothing correctly


def test_bkt_posterior_update_matches_hand_calculation(client_and_db):
    client, db_path, student_id = client_and_db
    # Prior 0.30, guess 0.25, slip 0.10, learning 0.15.
    # Correct (x_t = 1):
    #   P(L|1) = (0.30 * 0.90) / (0.30 * 0.90 + 0.70 * 0.25) = 0.27 / 0.445 = 0.6067
    #   P(L_1) = 0.6067 + (1 - 0.6067) * 0.15 = 0.6657 -> 0.67
    res_ok = client.post("/quiz/submit", json={"item_id": "1", "choice": "A", "confidence": "High"})
    assert res_ok.status_code == 200
    data_ok = res_ok.json()
    assert data_ok["correct"] is True
    assert data_ok["updated_mastery"] == {"prior": 0.30, "posterior": 0.67}

    # Reset mastery to the prior, then answer wrong (x_t = 0):
    #   P(L|0) = (0.30 * 0.10) / (0.30 * 0.10 + 0.70 * 0.75) = 0.03 / 0.555 = 0.0541
    #   P(L_1) = 0.0541 + (1 - 0.0541) * 0.15 = 0.1960 -> 0.20
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("DELETE FROM student_mastery WHERE student_id = ?", (student_id,))

    res_wrong = client.post("/quiz/submit", json={"item_id": "1", "choice": "B", "confidence": "Low"})
    assert res_wrong.status_code == 200
    data_wrong = res_wrong.json()
    assert data_wrong["correct"] is False
    assert data_wrong["updated_mastery"] == {"prior": 0.30, "posterior": 0.20}


def test_dfs_diagnosis_confirmed_gap_vs_slip_noise(client_and_db):
    client, db_path, student_id = client_and_db
    # Item 3 tests 'virtual_mem', whose prerequisite is 'phys_mem'.
    # phys_mem = 0.25 is below tau_gap = 0.50 -> Confirmed Gap, root Physical Memory.
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            "INSERT OR REPLACE INTO student_mastery (student_id, concept_id, p_learn, updated_at) "
            "VALUES (?, 'phys_mem', 0.25, datetime('now'))",
            (student_id,),
        )
    gap_res = client.post("/quiz/submit", json={"item_id": "3", "choice": "B", "confidence": "Low"})
    assert gap_res.status_code == 200
    assert gap_res.json()["diagnosis"]["status"] == "Confirmed Gap"
    assert gap_res.json()["diagnosis"]["root_concept"] == "Physical Memory"

    # phys_mem = 0.90 is at or above tau_slip = 0.70 -> every ancestor is strong -> Slip Noise.
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            "INSERT OR REPLACE INTO student_mastery (student_id, concept_id, p_learn, updated_at) "
            "VALUES (?, 'phys_mem', 0.90, datetime('now'))",
            (student_id,),
        )
    slip_res = client.post("/quiz/submit", json={"item_id": "3", "choice": "B", "confidence": "High"})
    assert slip_res.status_code == 200
    assert slip_res.json()["diagnosis"]["status"] == "Slip Noise"


def test_laplace_class_test_scoring_matches_hand_calculation(client_and_db):
    client, db_path, _ = client_and_db
    # Test 1, gamma = 1.0, B = 10:
    #   Q1: n = 10 (< 20) -> equal weight -> correct = +10.0
    #   Q2: n = 28, c = 19 (>= 20) -> p = 20/30 = 0.667, d = 0.333
    #       wrong = -10 * (1 + 0.667) = -16.7
    #   Total = 10.0 - 16.7 = -6.7
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("DELETE FROM test_items WHERE test_id = 1")
        conn.execute(
            "INSERT INTO test_items (test_id, question_id, position, nq, cq) "
            "VALUES (1, 1, 1, 10, 6), (1, 2, 2, 28, 19)"
        )

    sub = client.post("/tests/1/submit", json={"answers": {"1": "A", "2": "A"}})
    assert sub.status_code == 200
    body = sub.json()
    assert body["total"] == -6.7
    assert body["breakdown"] == [
        {"item_id": "1", "status": "Right", "weight_mode": "Equal", "points": 10.0},
        {"item_id": "2", "status": "Wrong", "weight_mode": "Difficulty", "points": -16.7},
    ]


def test_elo_match_update_and_score_isolation(client_and_db, monkeypatch):
    client, db_path, student_id = client_and_db
    from app.routers import engine

    # Replace the random module only inside the router, so the opponent is fixed:
    # R_B = 1560 (offset +60), opponent answers nothing correctly.
    monkeypatch.setattr(engine, "random", _FixedRandom)

    match = client.post("/match/find", json={"course": "CSC10007"}).json()
    assert match["expected_score"] == 0.415

    with closing(sqlite3.connect(db_path)) as conn:
        q_ids = [int(q["item_id"]) for q in match["questions"]]
        answers = [
            conn.execute("SELECT correct_answer FROM questions WHERE id = ?", (qid,)).fetchone()[0]
            for qid in q_ids
        ]

    res = client.post(f"/match/{match['match_id']}/submit", json={"answers": answers})
    assert res.status_code == 200
    body = res.json()
    assert body["elo_before"] == 1500
    assert body["elo_after"] == 1509
    assert body["elo_delta"] == 9

    # A match must never create mastery rows (score-stream isolation).
    with closing(sqlite3.connect(db_path)) as conn:
        mastery_rows = conn.execute(
            "SELECT COUNT(*) FROM student_mastery WHERE student_id = ?", (student_id,)
        ).fetchone()[0]
    assert mastery_rows == 0