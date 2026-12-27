"""Auth and RBAC -- NFR-9 (Detailed Design Document Section 9).

Passwords are stored as salted scrypt (hashlib, no extra dependency). Accounts created
before that have a bare SHA-256 hex digest: verify_password still accepts it, and
/auth/login replaces it with a scrypt hash on the next successful login.

Tokens are opaque and stop working TOKEN_HOURS after login. Failed logins and new accounts are
limited per client address.

# ponytail: the counters are in memory, one process; a restart clears them. No server-side logout.
"""
import hashlib
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from fastapi import Header, HTTPException


# OWASP's 16MB scrypt profile: slow enough to matter, small enough for a 512MB instance.
# The parameters are stored in every hash, so raising them here never locks anyone out.
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 5
MIN_PASSWORD = 8  # for new accounts; older shorter passwords still log in


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> str:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32).hex()


TOKEN_HOURS = 12
_events: dict[str, list[float]] = {}  # key -> times of recent events


def too_many(key: str, limit: int, seconds: int) -> bool:
    recent = [t for t in _events.get(key, []) if t > time.monotonic() - seconds]
    _events[key] = recent
    return len(recent) >= limit


def count(key: str) -> None:
    _events.setdefault(key, []).append(time.monotonic())


def normalise_email(email: str) -> str:
    """One account per address, however it is typed."""
    return email.strip().lower()


def is_email(email: str) -> bool:
    return re.fullmatch(r"[^@\s]+@[^@\s]+", email) is not None


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${digest}"


def verify_password(password: str, password_hash: str) -> bool:
    if needs_rehash(password_hash):
        digest = hashlib.sha256(password.encode()).hexdigest()
        return secrets.compare_digest(digest, password_hash)
    _, n, r, p, salt, expected = password_hash.split("$")
    return secrets.compare_digest(_scrypt(password, bytes.fromhex(salt), int(n), int(r), int(p)), expected)


def needs_rehash(password_hash: str) -> bool:
    """True for the unsalted SHA-256 digests stored before scrypt."""
    return not password_hash.startswith("scrypt$")


def new_token() -> str:
    return secrets.token_hex(24)


def get_current_user(conn: sqlite3.Connection, authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing bearer token")
    token = authorization.removeprefix("Bearer ")
    row = conn.execute(
        """SELECT u.id, u.email, u.role FROM sessions s
           JOIN users u ON u.id = s.user_id WHERE s.token = ? AND s.created_at > ?""",
        (token, (datetime.now(timezone.utc) - timedelta(hours=TOKEN_HOURS)).isoformat()),
    ).fetchone()
    if row is None:
        raise HTTPException(401, "invalid or expired token")
    return dict(row)


def require_admin(user: dict) -> None:
    if user["role"] != "admin":
        raise HTTPException(403, "admin role required")
