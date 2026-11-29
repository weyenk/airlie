"""The line, as rows for the Vue app (planning-line P5b, D11, 2026-10-25): `GET /v1/airlie/line` and its event
tail. Nothing here changes anything, and only half the row still measures something. `queue_hours` and
`blocked` come from the board and the diagnoses on disk, so they say what is true now. The rest is a
placeholder: the gates, `last_tick` and `line` were read from `line/status.json`, and only the beat ever
wrote that file. The beat is retired (`story/line.py`, deleted by `29313f01`, with serve's ticker and the
launchd tick that started it), so nothing writes it, every gate reads `unknown`, and both other fields are
None. The keys stay in the response: a client that reads them should get a key rather than a KeyError, and a
rebuilt scheduler is meant to fill them again rather than redefine the row.

What used to sit here beside them — what each lane was working, read from `line/lanes/<lane>.json` and
believed only while the lane's lock was held — went with the lane record itself: the beat that wrote it was
retired, and a reader of a file with no writer only shows a row that can never change."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from airlie.board import BoardStore
from airlie.config import AirlieConfig
from airlie.story.costs import queue_hours
from airlie.story.diagnosis import latest

GATES = ("engine", "github")


def _json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _events(path: Path) -> list[dict[str, Any]]:
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            out.append(event)
    return out


def line_events_tail(state_dir: Path, limit: int = 100) -> list[dict[str, Any]]:
    """The last `limit` events of the line's own log, oldest first."""
    return _events(state_dir / "line" / "events.jsonl")[-max(1, limit) :]


def line_row(cfg: AirlieConfig, store: BoardStore, *, last_tick: float | None, now: float) -> dict[str, Any]:
    """`{gates: {engine, github}, queue_hours, blocked, last_tick}`: a gate is `ok`, `down`, `mismatch` or
    `unknown` (not asked yet, or the beat stopped before it); `blocked` lists the stories in blocked with
    their diagnosis's class and kind and the fix card they wait for. The gates and `last_tick` read a status
    file nothing writes since the beat, so today they are `unknown` and None (see the module docstring)."""
    state = cfg.observability.state_dir.expanduser()
    status = _json(state / "line" / "status.json")
    raw = status.get("gates")
    gates: dict[str, Any] = raw if isinstance(raw, dict) else {}
    ticked = [t for t in (status.get("ts"), last_tick) if isinstance(t, int | float)]
    blocked: list[dict[str, Any]] = []
    for story in store.list(level="story", status="blocked"):
        d = latest(state, story.key)
        fix = next((x[len("blocked_by:") :] for x in story.labels if x.startswith("blocked_by:")), None)
        blocked.append(
            {
                "key": story.key,
                "class": d.classified.class_ if d else None,
                "kind": d.classified.kind if d else None,
                "fix": fix,
            }
        )
    return {
        "gates": {g: gates.get(g, "unknown") for g in GATES},
        "queue_hours": queue_hours(store, state),
        "blocked": blocked,
        "last_tick": max(ticked) if ticked else None,
        "line": status.get("line"),
    }
