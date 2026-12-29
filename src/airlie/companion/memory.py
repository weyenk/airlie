"""The companion's memory surface: the content disciplines a knowledge write obeys.

F4 (security review 2026-12-28): the digest is a persistent prompt-injection channel — its text
is derived from threads that contain tool output, web results and peer messages, and is later
replayed as the person's own durable knowledge. The disciplines that bound it live here: a write
whose text matches a secret shape is refused, not stored (a trigram index makes a stored API key
more findable, not less), and a recall is rendered with the peer-message discipline so a digest
row never presents as the person's own words. The shapes are deliberately crude: this refuses
credential shapes, it does not prove absence.
"""

from __future__ import annotations

import re

_SECRET_SHAPES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "credential assignment",
        re.compile(r"(?i)\b(api[_-]?key|token|secret|password|passwd|credential)s?\b\s*[:=]\s*\S"),
    ),
    (
        "provider key",
        re.compile(
            r"\b(?:sk|pk|rk|ghp|gho|ghu|ghs|github_pat|xox[baprs]|ptr|ya29|AIza)[-_][A-Za-z0-9_\-]{16,}"
        ),
    ),
    (
        "a DSN with credentials",
        re.compile(r"(?i)\b(?:postgres|postgresql|mysql|redis|amqp|mongodb)://[^\s/:@]+:[^\s@]+@"),
    ),
    ("a long opaque blob", re.compile(r"\b[A-Za-z0-9+/]{40,}={0,2}\b")),
    ("a long hex run", re.compile(r"\b[0-9a-fA-F]{32,}\b")),
)


def refuse_secret_shaped(text: str) -> str | None:
    """None when the text is safe to store as knowledge; the name of the shape it matches when it
    is not. The caller refuses the write and says which shape caught it — a secret written into
    knowledge would be replayed into every future recall, and made more findable by the very
    indexes that make the memory useful."""
    for name, pattern in _SECRET_SHAPES:
        if pattern.search(text):
            return name
    return None
