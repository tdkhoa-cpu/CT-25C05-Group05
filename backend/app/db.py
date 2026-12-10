"""SQLite database connection helpers, migration runner, and account helpers."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from app.security import format_iso, normalize_email, utc_now


def get_connection(db_path: Path) -> sqlite3.Connection:
    """Open a SQLite connection configured with foreign keys and row dicts."""
    conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


def run_migrations(db_path: Path, migrations_dir: Path) -> list[str]:
    """Apply all unapplied *.sql migration scripts in filename order."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    applied_now: list[str] = []

    conn = get_connection(db_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL
            );
            """
        )
        conn.commit()

        existing = {
            row["version"]
            for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
        }

        for sql_file in sorted(migrations_dir.glob("*.sql")):
            version = sql_file.name
            if version in existing:
                continue
            sql_text = sql_file.read_text(encoding="utf-8")
            conn.executescript(sql_text)
            with conn:
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (version, format_iso(utc_now())),
                )
            applied_now.append(version)
    finally:
        conn.close()

    return applied_now


def create_account(
    conn: sqlite3.Connection,
    *,
    email: str,
    password_hash: str,
    name: str,
    role: str,
    now: datetime,
) -> sqlite3.Row:
    """Insert an account row and return the created record."""
    if role not in ("student", "instructor"):
        raise ValueError(f"Unsupported role: {role}")

    canonical_email = normalize_email(email)
    clean_name = name.strip()
    now_iso = format_iso(now)

    with conn:
        cursor = conn.execute(
            """
            INSERT INTO accounts (email, password_hash, name, role, is_active, created_at, updated_at)
            VALUES (?, ?, ?, ?, 1, ?, ?)
            """,
            (canonical_email, password_hash, clean_name, role, now_iso, now_iso),
        )
        account_id = cursor.lastrowid
        if role == "student":
            conn.execute(
                """
                INSERT OR IGNORE INTO student_elo (student_id, elo, updated_at)
                VALUES (?, 1500.0, ?)
                """,
                (account_id, now_iso),
            )

    row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    assert row is not None
    return row
