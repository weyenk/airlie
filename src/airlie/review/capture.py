"""Capture the diff under review from a session tree (local/file) or a prepared worktree (PR)."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from airlie.subproc import NO_HOOKS_ARGS, agent_env


@dataclass(frozen=True)
class CapturedScope:
    """What the review will read: a unified diff, changed paths, and an empty-diff stop signal."""

    kind: str
    label: str
    diff: str
    paths: tuple[str, ...]
    empty: bool
    worktree: str
    base_ref: str = "HEAD"
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "label": self.label,
            "diff": self.diff,
            "paths": list(self.paths),
            "empty": self.empty,
            "worktree": self.worktree,
            "base_ref": self.base_ref,
            "notes": self.notes,
        }


def capture_local(worktree: Path) -> CapturedScope:
    """Uncommitted changes: staged, unstaged, and untracked (as a synthetic diff of new files)."""
    worktree = worktree.resolve()
    staged = _git(worktree, "diff", "--cached")
    unstaged = _git(worktree, "diff")
    untracked = _untracked_diff(worktree)
    parts = [p for p in (staged, unstaged, untracked) if p.strip()]
    diff = "\n".join(parts).strip()
    paths = _changed_paths(worktree, include_untracked=True)
    return CapturedScope(
        kind="local",
        label="local",
        diff=diff,
        paths=paths,
        empty=not diff.strip(),
        worktree=str(worktree),
        notes="session tree (chat box working copy)",
    )


def capture_file(worktree: Path, path: str) -> CapturedScope:
    """One file relative to the session tree: its diff against HEAD, or the whole file if untracked."""
    worktree = worktree.resolve()
    rel = path.lstrip("./")
    target = worktree / rel
    if not target.exists():
        return CapturedScope(
            kind="file",
            label=f"file:{rel}",
            diff="",
            paths=(),
            empty=True,
            worktree=str(worktree),
            notes=f"file not found: {rel}",
        )
    tracked = _git(worktree, "ls-files", "--", rel).strip()
    if tracked:
        diff = _git(worktree, "diff", "HEAD", "--", rel).strip()
        if not diff:
            # Clean vs HEAD: still show the file as context with an empty-diff stop.
            return CapturedScope(
                kind="file",
                label=f"file:{rel}",
                diff="",
                paths=(rel,),
                empty=True,
                worktree=str(worktree),
                notes="no uncommitted changes in this file",
            )
    else:
        diff = _file_as_added_diff(rel, target.read_text(encoding="utf-8", errors="replace"))
    return CapturedScope(
        kind="file",
        label=f"file:{rel}",
        diff=diff,
        paths=(rel,),
        empty=not diff.strip(),
        worktree=str(worktree),
    )


def capture_worktree_range(worktree: Path, base: str, head: str = "HEAD", *, label: str) -> CapturedScope:
    """Diff `base..head` in an isolated worktree (PR reviews)."""
    worktree = worktree.resolve()
    diff = _git(worktree, "diff", f"{base}...{head}").strip()
    paths = tuple(
        p for p in _git(worktree, "diff", "--name-only", f"{base}...{head}").splitlines() if p.strip()
    )
    return CapturedScope(
        kind="pr",
        label=label,
        diff=diff,
        paths=paths,
        empty=not diff.strip(),
        worktree=str(worktree),
        base_ref=base,
    )


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", *NO_HOOKS_ARGS, *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
        env=agent_env(),
    )
    if out.returncode != 0 and "diff" not in args[:1]:
        return ""
    return out.stdout


def _changed_paths(worktree: Path, *, include_untracked: bool) -> tuple[str, ...]:
    names = set()
    for line in _git(worktree, "diff", "--name-only", "HEAD").splitlines():
        if line.strip():
            names.add(line.strip())
    for line in _git(worktree, "diff", "--cached", "--name-only").splitlines():
        if line.strip():
            names.add(line.strip())
    if include_untracked:
        for line in _git(worktree, "ls-files", "--others", "--exclude-standard").splitlines():
            if line.strip():
                names.add(line.strip())
    return tuple(sorted(names))


def _untracked_diff(worktree: Path) -> str:
    parts: list[str] = []
    for rel in _git(worktree, "ls-files", "--others", "--exclude-standard").splitlines():
        rel = rel.strip()
        if not rel:
            continue
        path = worktree / rel
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        parts.append(_file_as_added_diff(rel, text))
    return "\n".join(parts)


def _file_as_added_diff(rel: str, text: str) -> str:
    lines = text.splitlines()
    body = "\n".join(f"+{line}" for line in lines)
    return f"diff --git a/{rel} b/{rel}\nnew file mode 100644\n--- /dev/null\n+++ b/{rel}\n@@\n{body}\n"
