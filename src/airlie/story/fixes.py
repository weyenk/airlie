"""A fix card for a block that is airlie's own fault (planning-line P5a, D5), and the line's bookkeeping after
it (D6: the release once the fix is in the code the line runs, and transient retries).

A block of class `process` (a bug in airlie's code, a hold that trapped a role) or `config` (a role's caps are
too small for its task) is not the model's work, so resuming the story would meet the same bug. The line files
a card on airlie's own board instead, `todo`, deduplicated by the block's signature, written so that either a
Claude session or the line itself can take it. The line never merges its own fixes (N4): the card waits for a
person to approve it, and the story it blocks waits for the fix.

A card's text is data from traces; it is stored on the board and never reaches a shell. The repository it is
built in is `line.home_repo` or the checkout's remote, never read from a card."""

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
EXCERPT_LINES = 40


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


_ACCEPTANCE = {
    "hold_trap": (
        "Given a layer whose coder has missed a write deadline ({where}), when the deadline passes and "
        "the coder asks to read, then no hold refuses its reads until it loops: it is told what to "
        "write, or the read is served."
    ),
    "cut_off": (
        "Given the {where} role working a task like {story}'s, when it reaches its token cap, then it "
        "finishes inside the cap or stops with a reason a person can act on, without cutting the work "
        "off silently."
    ),
    "max_steps": (
        "Given the {where} role working a task like {story}'s, when it reads and plans, then it reaches its "
        "answer inside its step cap, or the cap is raised for the task."
    ),
    "unhandled": (
        "Given the inputs of the run named under Reproduce, when the pipeline runs the step that "
        "raised, then it ends in a stop with a reason (StoryBlocked) and not in an unhandled error."
    ),
}
_TRACEBACK_ACCEPTANCE = (
    "Given the inputs of the run named under Reproduce at the step that raised, when the pipeline runs that "
    "step, then it does not raise {kind} in {where} and the layer continues."
)


# ---- after the fix: the release, and transient retries (D6) ----------------------------------------------

AWAITING_DEPLOY = "awaiting_deploy"
GhRun = Callable[[list[str]], Awaitable[str]]
"""Runs `gh` with these arguments and returns its stdout (a recorded fake in tests)."""


def line_event(state_dir: Path, kind: str, **fields: object) -> None:
    """One event on the line's own log, `<state_dir>/line/events.jsonl` (planning-line D11). Never raises: a
    log that cannot be written must not stop the bookkeeping."""
    with contextlib.suppress(OSError):
        EventSink(state_dir / "line" / "events.jsonl", "line").emit(kind, **fields)
