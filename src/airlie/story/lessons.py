"""The lesson a layer leaves: what it was trying to do, how big it was, how it ran out. `briefs` and
`amigos` render a list of them into the architect's briefs (`_lesson_line`), and the hub's
`brief-layers-lessons` rule heads that section.

Nothing records them. The store that persisted them under `state_dir / "lessons"` was deleted with the
story pipeline that wrote them (the 2026-11-21 engine swap, d264d04c), so every `lessons` argument below
is left at its default and the section never appears in a brief: the renderers are kept for the rebuild,
and the hub rule with them."""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class Lesson:
    """What a size-blocked layer's lesson records (AC1): what it was trying to do, how big it was, and how
    it ran out. `recorded_at` is the timestamp for recency ordering."""

    title: str
    acceptance: list[str] = field(default_factory=list)
    source_files: int = 0
    test_files: int = 0
    steps: int = 0
    context_tokens: int = 0
    ending: str = "out_of_steps"
    timestamp: float = field(default_factory=time.time)
    detail: str = ""
    """The finding kinds of a rejected package, or the gate's first failing step."""
