"""Application configuration settings for Marginalia."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional if python-dotenv is absent
    load_dotenv = None

BASE_DIR = Path(__file__).resolve().parent.parent
if load_dotenv is not None:
    load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    """Runtime settings for database, sessions, and login lockout protection."""

    db_path: Path = field(
        default_factory=lambda: Path(os.environ.get("MARGINALIA_DB_PATH", str(BASE_DIR / "marginalia.db")))
    )
    migrations_dir: Path = BASE_DIR / "migrations"
    session_inactivity_seconds: int = 12 * 60 * 60
    lockout_max_attempts: int = 5
    lockout_window_seconds: int = 10 * 60
    lockout_duration_seconds: int = 15 * 60
    instructor_access_code: str = field(
        default_factory=lambda: os.environ.get("MARGINALIA_INSTRUCTOR_ACCESS_CODE", "").strip()
    )
    allow_origins: tuple[str, ...] = ("*",)
