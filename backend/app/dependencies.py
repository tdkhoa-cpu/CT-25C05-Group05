"""FastAPI dependencies for DB sessions, authentication, and authorization."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import datetime, timedelta

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings
from app.db import get_connection
from app.schemas import UserPublic
from app.security import format_iso, hash_session_token, parse_iso

_bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthenticatedSession:
    """Verified user account and current server-side session metadata."""

    user: UserPublic
    session_id: int
    token_hash: str


def get_settings(request: Request) -> Settings:
    """Return active application settings."""
    return request.app.state.settings


def get_clock(request: Request) -> Callable[[], datetime]:
    """Return active UTC clock callable."""
    return request.app.state.clock


def get_db(request: Request) -> Generator[sqlite3.Connection, None, None]:
    """Yield a per-request SQLite connection and close it afterwards."""
    settings: Settings = request.app.state.settings
    conn = get_connection(settings.db_path)
    try:
        yield conn
    finally:
        conn.close()


def _not_signed_in_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="not signed in",
        headers={"WWW-Authenticate": "Bearer"},
    )


def row_to_user_public(row: sqlite3.Row) -> UserPublic:
    """Map an accounts row to UserPublic with student_id aligned to math tables."""
    role = row["role"]
    account_id = int(row["id"])
    return UserPublic(
        id=account_id,
        student_id=account_id if role == "student" else None,
        email=row["email"],
        name=row["name"],
        role=role,
    )


def get_current_session(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    conn: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> AuthenticatedSession:
    """Validate the Bearer session token and enforce inactivity expiration."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _not_signed_in_error()

    raw_token = credentials.credentials.strip()
    if not raw_token:
        raise _not_signed_in_error()

    token_hash = hash_session_token(raw_token)
    row = conn.execute(
        """
        SELECT
            s.id AS session_id,
            s.expires_at AS expires_at,
            s.revoked_at AS revoked_at,
            a.id AS id,
            a.email AS email,
            a.name AS name,
            a.role AS role,
            a.is_active AS is_active
        FROM sessions s
        JOIN accounts a ON a.id = s.account_id
        WHERE s.token_hash = ?
        """,
        (token_hash,),
    ).fetchone()

    if row is None or row["revoked_at"] is not None or int(row["is_active"]) != 1:
        raise _not_signed_in_error()

    now = clock()
    expires_at = parse_iso(row["expires_at"])
    if now >= expires_at:
        raise _not_signed_in_error()

    new_expires_at = now + timedelta(seconds=settings.session_inactivity_seconds)
    with conn:
        conn.execute(
            """
            UPDATE sessions
            SET last_activity_at = ?, expires_at = ?
            WHERE id = ?
            """,
            (format_iso(now), format_iso(new_expires_at), int(row["session_id"])),
        )

    return AuthenticatedSession(
        user=row_to_user_public(row),
        session_id=int(row["session_id"]),
        token_hash=token_hash,
    )


def get_current_user(
    auth: AuthenticatedSession = Depends(get_current_session),
) -> UserPublic:
    """Convenience dependency returning the authenticated user."""
    return auth.user


def require_instructor(
    auth: AuthenticatedSession = Depends(get_current_session),
) -> AuthenticatedSession:
    """Reject non-instructor users with 403 Forbidden."""
    if auth.user.role != "instructor":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="forbidden: instructor role required",
        )
    return auth


def require_student_access(
    student_id: int,
    auth: AuthenticatedSession = Depends(get_current_session),
) -> AuthenticatedSession:
    """Enforce that students may only inspect their own student_id data."""
    if auth.user.role == "student" and auth.user.id != student_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="forbidden: you can only access your own data",
        )
    return auth
