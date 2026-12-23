"""Capture the diff under review from a session tree (local/file) or a prepared worktree (PR)."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from airlie.subproc import NO_HOOKS_ARGS, agent_env
from airlie.tools.sandbox import secret_like

UNTRACKED_MAX_BYTES = 256 * 1024
"""Skip untracked files larger than this: a review is not a dump of node_modules or data files."""


class CaptureError(ValueError):
    """Git could not produce the diff under review. An empty string is a clean tree, not a failure."""


def contained_path(worktree: Path, path: str) -> Path:
    """Resolve `path` inside `worktree`, refusing escapes and secret-like names."""
    if secret_like(Path(path).name):
        raise CaptureError(f"refusing to review a likely secret file: {path}")
    root = worktree.resolve()
    candidate = (root / path).resolve()
    if candidate != root and root not in candidate.parents:
        raise CaptureError(f"path escapes the session tree: {path}")
    return candidate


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
    target = contained_path(worktree, path)
    rel = str(target.relative_to(worktree))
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
        text = _read_untracked(target)
        if text is None:
            return CapturedScope(
                kind="file",
                label=f"file:{rel}",
                diff="",
                paths=(rel,),
                empty=True,
                worktree=str(worktree),
                notes=f"untracked file skipped (unreadable or over {UNTRACKED_MAX_BYTES} bytes): {rel}",
            )
        diff = _file_as_added_diff(rel, text)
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
    try:
        out = subprocess.run(
            ["git", *NO_HOOKS_ARGS, *args],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
            env=agent_env(),
            timeout=120,
        )
    except subprocess.TimeoutExpired as e:
        raise CaptureError(f"git {' '.join(args)} timed out") from e
    if out.returncode != 0:
        detail = (out.stderr or out.stdout or "").strip() or f"git {' '.join(args)} failed"
        raise CaptureError(detail)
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
        if secret_like(Path(rel).name):
            continue
        try:
            path = contained_path(worktree, rel)
        except CaptureError:
            continue
        if not path.is_file():
            continue
        text = _read_untracked(path)
        if text is None:
            continue
        parts.append(_file_as_added_diff(rel, text))
    return "\n".join(parts)


def _read_untracked(path: Path) -> str | None:
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size > UNTRACKED_MAX_BYTES:
        return None
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _file_as_added_diff(rel: str, text: str) -> str:
    body_src = text
    lines = body_src.splitlines()
    body = "\n".join(f"+{line}" for line in lines)
    count = len(lines)
    hunk = f"@@ -0,0 +1,{count} @@" if count else "@@ -0,0 +1,0 @@"
    suffix = f"{hunk}\n{body}\n" if body else f"{hunk}\n"
    return f"diff --git a/{rel} b/{rel}\nnew file mode 100644\n--- /dev/null\n+++ b/{rel}\n{suffix}"
