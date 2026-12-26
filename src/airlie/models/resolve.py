"""Resolving a model id a chat or a subagent names to the exact id the engine serves: an exact match
wins, and a request that differs only by case or surrounding whitespace resolves when it names exactly
one allowed model — a pick stored as `uncensored` keeps running on an engine that serves `Uncensored`."""

from __future__ import annotations

from collections.abc import Sequence


def resolve_model(requested: str, allowed: Sequence[str]) -> str | None:
    """The allowed id `requested` names, or None when it matches none, or matches more than one
    case-insensitively (ambiguous: the caller 400s rather than guess)."""
    name = requested.strip()
    if name in allowed:
        return name
    matches = [m for m in allowed if m.lower() == name.lower()]
    return matches[0] if len(matches) == 1 else None
