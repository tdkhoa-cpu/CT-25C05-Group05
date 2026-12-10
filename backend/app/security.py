"""Cryptographic hashing, session token helpers, and time utilities."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


VIETNAM_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

try:
    import bcrypt as _bcrypt
except (ImportError, OSError):
    _bcrypt = None

try:
    from argon2 import PasswordHasher
    from argon2.exceptions import InvalidHashError, VerifyMismatchError

    _argon2_hasher: PasswordHasher | None = PasswordHasher()
except (ImportError, OSError):
    _argon2_hasher = None
    InvalidHashError = ValueError  # type: ignore[misc, assignment]
    VerifyMismatchError = ValueError  # type: ignore[misc, assignment]


def _scrypt_hash(plain_password: str, salt: bytes | None = None) -> str:
    """Hash a password using Python's built-in OpenSSL-backed scrypt."""
    raw_salt = salt if salt is not None else secrets.token_bytes(16)
    dk = hashlib.scrypt(
        plain_password.encode("utf-8"),
        salt=raw_salt,
        n=16384,
        r=8,
        p=1,
        dklen=32,
    )
    salt_b64 = base64.b64encode(raw_salt).decode("ascii")
    dk_b64 = base64.b64encode(dk).decode("ascii")
    return f"$scrypt$n=16384,r=8,p=1${salt_b64}${dk_b64}"


def _scrypt_verify(plain_password: str, password_hash: str) -> bool:
    """Verify a password against a $scrypt$ hash in constant time."""
    try:
        _, _, params, salt_b64, dk_b64 = password_hash.split("$")
        param_map = dict(part.split("=") for part in params.split(","))
        n = int(param_map["n"])
        r = int(param_map["r"])
        p = int(param_map["p"])
        raw_salt = base64.b64decode(salt_b64)
        expected_dk = base64.b64decode(dk_b64)
        actual_dk = hashlib.scrypt(
            plain_password.encode("utf-8"),
            salt=raw_salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected_dk),
        )
        return hmac.compare_digest(actual_dk, expected_dk)
    except (ValueError, KeyError):
        return False


def hash_password(plain_password: str) -> str:
    """Hash a password with Argon2id (or stdlib scrypt if CFFI DLLs are blocked)."""
    if _argon2_hasher is not None:
        return _argon2_hasher.hash(plain_password)
    return _scrypt_hash(plain_password)


# Used during login when an email does not exist so timing stays uniform.
_DUMMY_PASSWORD_HASH = hash_password("dummy-constant-time-verification-secret")


def utc_now() -> datetime:
    """Return the current UTC datetime."""
    return datetime.now(timezone.utc)


def format_iso(dt: datetime) -> str:
    """Serialize a timezone-aware datetime as an ISO-8601 UTC string."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def parse_iso(value: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime."""
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def normalize_email(email: str) -> str:
    """Canonicalize an email address for storage and lookup."""
    return email.strip().lower()


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a password against an Argon2id, bcrypt, or scrypt hash."""
    if not password_hash:
        return False
    if password_hash.startswith("$scrypt$"):
        return _scrypt_verify(plain_password, password_hash)
    if password_hash.startswith(("$2a$", "$2b$", "$2y$")):
        if _bcrypt is None:
            return False
        try:
            return _bcrypt.checkpw(
                plain_password.encode("utf-8"),
                password_hash.encode("utf-8"),
            )
        except ValueError:
            return False
    if _argon2_hasher is None:
        return False
    try:
        return _argon2_hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def verify_dummy_password(plain_password: str) -> None:
    """Perform a dummy hash check when an account is missing to mitigate timing leaks."""
    verify_password(plain_password, _DUMMY_PASSWORD_HASH)


def generate_session_token() -> str:
    """Generate a high-entropy URL-safe session token."""
    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> str:
    """Return the SHA-256 digest of a raw session token for server-side lookup."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_access_code(provided: str | None, expected: str) -> bool:
    """Verify an instructor signup access code in constant time; fail closed if unconfigured."""
    clean_expected = expected.strip()
    if not clean_expected or not provided:
        return False
    return hmac.compare_digest(provided.strip(), clean_expected)