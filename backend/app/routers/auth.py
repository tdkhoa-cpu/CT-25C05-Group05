"""Authentication router: signup, login, logout, and current-user profile."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, status

from app.config import Settings
from app.db import create_account
from app.dependencies import (
    AuthenticatedSession,
    get_clock,
    get_current_session,
    get_db,
    get_settings,
    row_to_user_public,
)
from app.schemas import (
    DetailResponse,
    LoginRequest,
    LoginResponse,
    SignupRequest,
    UserPublic,
)
from app.security import (
    format_iso,
    generate_session_token,
    hash_password,
    hash_session_token,
    parse_iso,
    verify_access_code,
    verify_dummy_password,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["auth"])


def _invalid_credentials_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="email, password, or role is incorrect",
    )


def _check_or_clear_lockout(
    conn: sqlite3.Connection, email: str, now: datetime
) -> sqlite3.Row | None:
    """Return active attempt row, raise 429 if locked, or clear expired lockouts."""
    attempt = conn.execute(
        "SELECT * FROM login_attempts WHERE email = ?",
        (email,),
    ).fetchone()
    if attempt is None or attempt["locked_until"] is None:
        return attempt

    locked_until = parse_iso(attempt["locked_until"])
    if now < locked_until:
        retry_after = max(1, int((locked_until - now).total_seconds()))
        conn.commit()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="too many failed login attempts; please try again later",
            headers={"Retry-After": str(retry_after)},
        )

    conn.execute("DELETE FROM login_attempts WHERE email = ?", (email,))
    return None


def _record_failed_attempt(
    conn: sqlite3.Connection,
    attempt: sqlite3.Row | None,
    email: str,
    now: datetime,
    settings: Settings,
) -> None:
    """Increment failure count within window and apply 15m lockout at threshold."""
    now_iso = format_iso(now)
    within_window = False
    if attempt is not None and attempt["first_failed_at"] is not None:
        elapsed = (now - parse_iso(attempt["first_failed_at"])).total_seconds()
        within_window = elapsed <= settings.lockout_window_seconds

    if within_window and attempt is not None:
        failed_count = int(attempt["failed_count"]) + 1
        first_failed_iso = attempt["first_failed_at"]
    else:
        failed_count = 1
        first_failed_iso = now_iso

    locked_until_iso: str | None = None
    if failed_count >= settings.lockout_max_attempts:
        locked_until_iso = format_iso(
            now + timedelta(seconds=settings.lockout_duration_seconds)
        )

    conn.execute(
        """
        INSERT INTO login_attempts (email, failed_count, first_failed_at, locked_until, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(email) DO UPDATE SET
            failed_count = excluded.failed_count,
            first_failed_at = excluded.first_failed_at,
            locked_until = excluded.locked_until,
            updated_at = excluded.updated_at
        """,
        (email, failed_count, first_failed_iso, locked_until_iso, now_iso),
    )


def _issue_session(
    conn: sqlite3.Connection,
    account: sqlite3.Row,
    now: datetime,
    settings: Settings,
) -> LoginResponse:
    """Create a server-side session row and return the raw bearer token once."""
    now_iso = format_iso(now)
    raw_token = generate_session_token()
    token_hash = hash_session_token(raw_token)
    expires_iso = format_iso(now + timedelta(seconds=settings.session_inactivity_seconds))

    conn.execute(
        """
        INSERT INTO sessions (token_hash, account_id, created_at, last_activity_at, expires_at, revoked_at)
        VALUES (?, ?, ?, ?, ?, NULL)
        """,
        (token_hash, int(account["id"]), now_iso, now_iso, expires_iso),
    )
    return LoginResponse(
        session_token=raw_token,
        expires_at=expires_iso,
        user=row_to_user_public(account),
    )


@router.post("/signup", response_model=UserPublic, status_code=status.HTTP_201_CREATED)
def signup(
    payload: SignupRequest,
    conn: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> UserPublic:
    """Create a new student or instructor account (instructor signup requires an access code)."""
    if payload.role == "instructor" and not verify_access_code(
        payload.access_code, settings.instructor_access_code
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="invalid or missing instructor access code",
        )

    password_hash = hash_password(payload.password)
    try:
        account_row = create_account(
            conn,
            email=payload.email,
            password_hash=password_hash,
            name=payload.name,
            role=payload.role,
            now=clock(),
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="an account with this email already exists",
        ) from exc

    return row_to_user_public(account_row)


@router.post("/login", response_model=LoginResponse)
def login(
    payload: LoginRequest,
    conn: sqlite3.Connection = Depends(get_db),
    settings: Settings = Depends(get_settings),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> LoginResponse:
    """Authenticate an account, verify chosen role, enforce lockout limits, and issue a session token."""
    email = payload.email
    now = clock()

    conn.execute("BEGIN IMMEDIATE;")
    try:
        attempt = _check_or_clear_lockout(conn, email, now)
        account = conn.execute(
            "SELECT * FROM accounts WHERE email = ?",
            (email,),
        ).fetchone()

        if account is None:
            verify_dummy_password(payload.password)
            authenticated = False
        else:
            password_ok = verify_password(payload.password, account["password_hash"])
            authenticated = (
                int(account["is_active"]) == 1
                and password_ok
                and account["role"] == payload.role
            )

        if not authenticated:
            _record_failed_attempt(conn, attempt, email, now, settings)
            conn.commit()
            raise _invalid_credentials_error()

        conn.execute("DELETE FROM login_attempts WHERE email = ?", (email,))
        response = _issue_session(conn, account, now, settings)
        conn.commit()
        return response
    except HTTPException:
        raise
    except Exception:
        conn.rollback()
        raise


@router.post("/logout", response_model=DetailResponse)
def logout(
    auth: AuthenticatedSession = Depends(get_current_session),
    conn: sqlite3.Connection = Depends(get_db),
    clock: Callable[[], datetime] = Depends(get_clock),
) -> DetailResponse:
    """Revoke the current server-side session token."""
    revoked_iso = format_iso(clock())
    with conn:
        conn.execute(
            "UPDATE sessions SET revoked_at = ? WHERE id = ?",
            (revoked_iso, auth.session_id),
        )
    return DetailResponse(detail="signed out")


@router.get("/me", response_model=UserPublic)
def me(auth: AuthenticatedSession = Depends(get_current_session)) -> UserPublic:
    """Return the signed-in user's id, student_id, email, name, and role."""
    return auth.user
