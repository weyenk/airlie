"""What the build lane is doing, read by the line's status row.

The build lane writes its phase to a file, `stories/build.phase`: `decoding` while a role's turn is in
flight, `gap` during the gate, the review, the publish and between layers, `idle` with no story building.
`decode_state` turns that record plus the run's own `step` events into the tokens-a-second figure
`GET /v1/airlie/line` shows.

A file is stale when no one has touched it for `stale_s`: a build that died mid-decode must not be reported
as decoding forever, and a live build refreshes the file while it decodes.

The writing side of this went with the beat: nothing in airlie starts a build lane pass on a timer any more,
so the phase file is read where an older build left it and no longer maintained."""

from __future__ import annotations

import json
import time
from pathlib import Path

PHASE_FILE = "build.phase"
STALE_S = 600.0
WINDOW = 5
"""The build run's last steps the decode rate is read from."""


def phase_path(stories_dir: Path) -> Path:
    return stories_dir / PHASE_FILE


def _read(stories_dir: Path) -> dict[str, object] | None:
    try:
        data = json.loads(phase_path(stories_dir).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def read_phase(stories_dir: Path, *, stale_s: float = STALE_S, now: float | None = None) -> str:
    """The build lane's phase, or `idle` when the file is missing, unreadable, malformed or older than
    `stale_s`: a build that wrote `decoding` and died is not one."""
    data = _read(stories_dir)
    if data is None:
        return "idle"
    phase = data.get("phase")
    ts = data.get("ts")
    if phase not in ("decoding", "gap", "idle") or not isinstance(ts, int | float):
        return "idle"
    age = max(0.0, (time.time() if now is None else now) - float(ts))
    return phase if age <= stale_s else "idle"


def decode_state(stories_dir: Path, *, stale_s: float = STALE_S) -> dict[str, float | int] | None:
    """How the build lane is decoding right now: `{"step", "tps"}` from the last `WINDOW` `step` events of the
    studio run it named in the phase file (the step number of the latest, the completion tokens over the
    generation seconds of the window). None when the build is not decoding, names no run, or the run has no
    step yet."""
    if read_phase(stories_dir, stale_s=stale_s) != "decoding":
        return None
    run_dir = (_read(stories_dir) or {}).get("run_dir")
    if not isinstance(run_dir, str):
        return None
    try:
        lines = (Path(run_dir) / "events.jsonl").read_text().splitlines()
    except OSError:
        return None
    steps = []
    for line in reversed(lines):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("kind") == "step":
            steps.append(event)
            if len(steps) == WINDOW:
                break
    tokens = sum(float(e.get("completion_tokens") or 0) for e in steps)
    gen_ms = sum(float(e.get("gen_ms") or 0) for e in steps)
    if not steps or gen_ms <= 0:
        return None
    return {"step": int(steps[0].get("step") or 0), "tps": round(tokens / (gen_ms / 1000.0), 1)}
