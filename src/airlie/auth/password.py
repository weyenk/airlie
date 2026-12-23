"""Email and password sign-in: how a password is hashed, and what an email and a password may be.

The hash is scrypt from the standard library, stored as `scrypt$n$r$p$salt$hash`. The password itself is never
stored and never logged.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets

MIN_PASSWORD = 8
MAX_PASSWORD = 1024
_N, _R, _P = 2**14, 8, 1
_EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


def normalize_email(email: str) -> str | None:
    """The email as it is stored and looked up: trimmed and lowercased. None when it is not an email."""
    text = email.strip().lower()
    if len(text) > 254 or not _EMAIL.match(text):
        return None
    return text


def password_problem(password: str) -> str | None:
    """Why this password cannot be used, or None when it can."""
    if len(password) < MIN_PASSWORD:
        return f"the password needs at least {MIN_PASSWORD} characters"
    if len(password) > MAX_PASSWORD:
        return f"the password is longer than {MAX_PASSWORD} characters"
    return None


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32, maxmem=64 * 1024 * 1024)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, _N, _R, _P)
    return f"scrypt${_N}${_R}${_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    """Whether `password` is the one `stored` was made from. A malformed hash is a no, never an error."""
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        got = _scrypt(password, base64.b64decode(salt), int(n), int(r), int(p))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, expected)


_DUMMY = hash_password(secrets.token_urlsafe(16))


def spend_password_check(password: str) -> None:
    """Do the work of a check for an email nobody has, so a miss costs what a wrong password costs."""
    verify_password(password, _DUMMY)
