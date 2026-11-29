"""A fix card for a block that is airlie's own fault (planning-line P5a, D5), and the line's bookkeeping
after it (D6).

A block of class `process` (a bug in airlie's code, a hold that trapped a role) or `config` (a role's caps
are too small for its task) is not the model's work, so resuming the story would meet the same bug. The line
filed a card on airlie's own board, `todo`, deduplicated by the block's signature, written so that either a
Claude session or the line itself could take it. The line never merged its own fixes (N4): the card waited
for a person to approve it, and the story it blocked waited for the fix. That filing is gone: `29313f01`
deleted `bookkeep` and its helpers with the beat that called them, and what is left here is what still has a
caller.

What used to build that card's text — the per-class acceptance templates, the traceback template, the excerpt
length and the release-check state — went with `story/package_checks.py`, the readiness check the 2026-11-21
engine swap (d264d04c) orphaned.

A card's text is data from traces; it is stored on the board and never reaches a shell. The repository it was
built in came from the checkout's remote, never from a card, and the key that could name it instead
(`line.home_repo`) went with the beat."""

from __future__ import annotations

import contextlib
import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path

from airlie.obs import EventSink

FIX = "fix"
"""The label every fix card carries."""
FIX_AUTHOR = "airlie"
"""Who comments on a fix card: airlie's own notes, which a story brief leaves out."""


def home_checkout() -> Path | None:
    """The checkout this airlie runs from (the git top level of its source), or None when it is not one."""
    here = Path(__file__).resolve().parent
    try:
        out = subprocess.run(
            ["git", "-C", str(here), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(out) if out else None


GhRun = Callable[[list[str]], Awaitable[str]]
"""Runs `gh` with these arguments and returns its stdout (a recorded fake in tests)."""


def line_event(state_dir: Path, kind: str, **fields: object) -> None:
    """One event on the line's own log, `<state_dir>/line/events.jsonl` (planning-line D11). Never raises: a
    log that cannot be written must not stop the bookkeeping."""
    with contextlib.suppress(OSError):
        EventSink(state_dir / "line" / "events.jsonl", "line").emit(kind, **fields)
