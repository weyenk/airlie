"""Fetch a GitHub pull request into an isolated host worktree for `/review`."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from airlie.review.capture import CaptureError
from airlie.subproc import NO_HOOKS_ARGS

_TIMEOUT_S = 180.0


def prepare_pr_worktree(
    *,
    owner: str,
    repo: str,
    number: int,
    dest_root: Path,
    host_git: Path | None = None,
) -> dict[str, Any]:
    """Fetch `pull/<n>/head` and check it out detached. Never switches the caller's branch.

    `host_git` is a host clone or bare mirror that already has objects; when omitted a bare cache
    under `dest_root` is cloned from GitHub. The returned `path` is a host worktree.
    """
    if number < 1:
        raise CaptureError("prepare_pr needs a positive pull-request number")
    slug = f"{owner}/{repo}"
    dest_root.mkdir(parents=True, exist_ok=True)
    cache = dest_root / "clones" / f"{owner}__{repo}"
    if not cache.exists():
        cache.parent.mkdir(parents=True, exist_ok=True)
        source = (
            str(host_git) if host_git is not None and host_git.exists() else f"https://github.com/{slug}.git"
        )
        _run(["git", "clone", "-q", "--bare", source, str(cache)], cwd=dest_root)
    meta = _pr_meta(slug, number)
    head_ref = f"refs/airlie/review/pr-{number}"
    github = f"https://github.com/{slug}.git"
    _run(
        ["git", *NO_HOOKS_ARGS, "fetch", "-q", github, f"pull/{number}/head:{head_ref}"],
        cwd=cache,
    )
    head = _run(["git", *NO_HOOKS_ARGS, "rev-parse", head_ref], cwd=cache).strip()
    base_name = str(meta.get("baseRefName") or "main")
    base = str(meta.get("baseRefOid") or "")
    if not base:
        _run(
            [
                "git",
                *NO_HOOKS_ARGS,
                "fetch",
                "-q",
                f"https://github.com/{slug}.git",
                f"{base_name}:refs/airlie/review/base-{number}",
            ],
            cwd=cache,
        )
        base = _run(
            ["git", *NO_HOOKS_ARGS, "rev-parse", f"refs/airlie/review/base-{number}"],
            cwd=cache,
        ).strip()
    worktree = dest_root / "worktrees" / f"{owner}__{repo}__{number}"
    if worktree.exists():
        _run(["git", *NO_HOOKS_ARGS, "worktree", "remove", "--force", str(worktree)], cwd=cache, check=False)
        if worktree.exists():
            _run(["rm", "-rf", str(worktree)], cwd=dest_root)
    worktree.parent.mkdir(parents=True, exist_ok=True)
    _run(["git", *NO_HOOKS_ARGS, "worktree", "add", "-q", "--detach", str(worktree), head], cwd=cache)
    merge_base = _run(["git", *NO_HOOKS_ARGS, "merge-base", base, head], cwd=worktree).strip()
    return {
        "owner": owner,
        "repo": repo,
        "number": number,
        "path": str(worktree),
        "base": merge_base,
        "head": head,
        "label": f"pr:{slug}#{number}",
        "url": meta.get("url") or f"https://github.com/{slug}/pull/{number}",
    }


def _pr_meta(slug: str, number: int) -> dict[str, Any]:
    try:
        out = subprocess.run(
            [
                "gh",
                "pr",
                "view",
                str(number),
                "--repo",
                slug,
                "--json",
                "baseRefName,baseRefOid,headRefOid,url",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=_TIMEOUT_S,
            env=os.environ.copy(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if out.returncode != 0 or not out.stdout.strip():
        return {}
    try:
        data = json.loads(out.stdout)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _run(argv: list[str], *, cwd: Path, check: bool = True) -> str:
    try:
        out = subprocess.run(
            argv,
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
            timeout=_TIMEOUT_S,
            env=os.environ.copy(),
        )
    except subprocess.TimeoutExpired as e:
        raise CaptureError(f"{argv[0]} timed out") from e
    except OSError as e:
        raise CaptureError(str(e)) from e
    if check and out.returncode != 0:
        detail = (out.stderr or out.stdout or "").strip() or f"{' '.join(argv)} failed"
        raise CaptureError(detail)
    return out.stdout
