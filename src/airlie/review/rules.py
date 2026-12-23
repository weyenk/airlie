"""Load project review rules from AGENTS.md / QWEN.md Code Review sections or a native rules file."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from airlie.subproc import NO_HOOKS_ARGS, agent_env

_SECTION = re.compile(r"^##\s+Code Review\s*$", re.M | re.I)
_NEXT_H2 = re.compile(r"^##\s+\S", re.M)


@dataclass(frozen=True)
class ProjectRules:
    source: str
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {"source": self.source, "text": self.text, "empty": not self.text.strip()}


def load_rules(worktree: Path, *, base_ref: str | None = None) -> ProjectRules:
    """Prefer a native review-rules file, then AGENTS.md / QWEN.md `## Code Review`.

    For a pull-request review, pass `base_ref` so rules are read from that commit (the change under
    review cannot rewrite them).
    """
    worktree = worktree.resolve()
    return _from_reads(lambda rel: _read(worktree, rel, base_ref), base_ref)


async def load_rules_async(
    read: Callable[[str], Awaitable[str | None]], *, base_ref: str | None = None
) -> ProjectRules:
    """Same preference order as `load_rules`, with a boxed or host reader."""

    async def _one(rel: str) -> str | None:
        return await read(rel)

    for rel in ("review-rules.md", ".airlie/review-rules.md", ".qwen/review-rules.md"):
        text = await _one(rel)
        if text is not None and text.strip():
            return ProjectRules(source=rel if base_ref is None else f"{rel}@{base_ref}", text=text.strip())
    for rel in ("AGENTS.md", "QWEN.md", "CLAUDE.md"):
        body = await _one(rel)
        if body is None:
            continue
        section = _code_review_section(body)
        if section.strip():
            return ProjectRules(
                source=f"{rel}##Code Review" if base_ref is None else f"{rel}@{base_ref}##Code Review",
                text=section.strip(),
            )
    return ProjectRules(source="", text="")


def _from_reads(read: Any, base_ref: str | None) -> ProjectRules:
    for rel in ("review-rules.md", ".airlie/review-rules.md", ".qwen/review-rules.md"):
        text = read(rel)
        if text is not None and text.strip():
            return ProjectRules(source=rel if base_ref is None else f"{rel}@{base_ref}", text=text.strip())
    for rel in ("AGENTS.md", "QWEN.md", "CLAUDE.md"):
        body = read(rel)
        if body is None:
            continue
        section = _code_review_section(body)
        if section.strip():
            return ProjectRules(
                source=f"{rel}##Code Review" if base_ref is None else f"{rel}@{base_ref}##Code Review",
                text=section.strip(),
            )
    return ProjectRules(source="", text="")


def _code_review_section(text: str) -> str:
    m = _SECTION.search(text)
    if not m:
        return ""
    start = m.end()
    end = len(text)
    in_fence = False
    offset = start
    for line in text[start:].splitlines(keepends=True):
        stripped = line.lstrip()
        if stripped.startswith("```"):
            in_fence = not in_fence
        elif not in_fence and _NEXT_H2.match(line):
            end = offset
            break
        offset += len(line)
    return text[start:end].strip()


def _read(worktree: Path, rel: str, base_ref: str | None) -> str | None:
    if base_ref:
        out = subprocess.run(
            ["git", *NO_HOOKS_ARGS, "show", f"{base_ref}:{rel}"],
            cwd=worktree,
            capture_output=True,
            text=True,
            check=False,
            env=agent_env(),
        )
        if out.returncode != 0:
            return None
        return out.stdout
    path = worktree / rel
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None
