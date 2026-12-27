"""A push or a pull request runs only when a passkey signed that exact request.

The Mac checks the signature against the passkeys saved when it was paired. A server that says
the request was approved is not enough.
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any


def canonical(detail: dict[str, Any]) -> bytes:
    return json.dumps(detail, sort_keys=True, separators=(",", ":")).encode()


def challenge_of(detail: dict[str, Any]) -> str:
    digest = hashlib.sha256(canonical(detail)).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def _keys(saved: str) -> list[dict[str, Any]]:
    if not saved:
        return []
    try:
        loaded = json.loads(saved)
    except json.JSONDecodeError:
        return []
    if isinstance(loaded, list):
        return [row for row in loaded if isinstance(row, dict) and row.get("public_key")]
    return []


def verify_push(
    assertion: dict[str, Any],
    detail: dict[str, Any],
    saved: str,
    rp_id: str,
    origin: str,
) -> bool:
    """True when the assertion signs this request's challenge with a passkey saved at pairing."""
    if not assertion or not rp_id or not origin:
        return False
    from webauthn import verify_authentication_response
    from webauthn.helpers import base64url_to_bytes
    from webauthn.helpers.exceptions import WebAuthnException

    try:
        expected = base64url_to_bytes(challenge_of(detail))
        raw_id = base64url_to_bytes(str(assertion.get("rawId") or assertion.get("id") or ""))
    except (ValueError, TypeError):
        return False
    want = base64.b64encode(raw_id).decode()
    for key in _keys(saved):
        if key.get("id") and key["id"] != want:
            continue
        try:
            verify_authentication_response(
                credential=assertion,
                expected_challenge=expected,
                expected_rp_id=rp_id,
                expected_origin=origin,
                credential_public_key=base64.b64decode(str(key["public_key"])),
                credential_current_sign_count=int(key.get("sign_count") or 0),
                require_user_verification=True,
            )
        except (WebAuthnException, ValueError, TypeError, KeyError):
            continue
        return True
    return False
