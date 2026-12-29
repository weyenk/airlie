#!/usr/bin/env python3
"""Outbound trigger for Woodpecker: poll GitHub, start manual pipelines.

Woodpecker is webhook-driven, and this NAS has no public inbound endpoint
worth exposing. So a small trigger polls GitHub's API (outbound only) and
asks Woodpecker to run a manual pipeline for new work:

- new HEAD on main              -> manual pipeline on main (prod only)
- new head on an open PR branch -> manual pipeline on the branch (preview only)

The branch alone picks the deploy workflow: ``.woodpecker/prod.yml`` matches
only ``CI_COMMIT_BRANCH == "main"`` and ``preview.yml`` only non-main branches,
so no variable needs to be sent (and none can spoof a prod deploy).

For the build-once promotion flow, the trigger also tracks which PR head SHA
was last triggered for each branch. When main advances, the trigger writes the
promote SHA (the PR head SHA that was preview-tested) to a file that the prod
pipeline can read. This lets prod pull the exact image that passed preview
testing instead of rebuilding.

The Woodpecker server still needs a GitHub OAuth app (user-created) and the
repo synced once via the UI; the trigger only needs a Woodpecker personal
access token. It resolves Woodpecker's internal repo id from the GitHub
owner/name (``weyenk/airlie``) via ``/api/repos/lookup/...`` — the GitHub
numeric repository id is not used. State (which SHAs were triggered) is a
JSON file in STATE_DIR; a SHA is recorded only after a 2xx response.

Run as the woodpecker-trigger container (see portainer.yml).
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

GITHUB_REPO = os.environ.get("GITHUB_REPO", "weyenk/airlie")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
WOODPECKER_URL = os.environ.get("WOODPECKER_URL", "http://woodpecker-server:8000").rstrip("/")
WOODPECKER_TOKEN = os.environ.get("WOODPECKER_TOKEN", "")
# Optional override only: Woodpecker's internal repo id. Left at 0, the
# trigger resolves it by GitHub owner/name instead.
WOODPECKER_REPO_ID = int(os.environ.get("WOODPECKER_REPO_ID", "0"))
_repo_id_cache: int | None = None
POLL_INTERVAL_S = int(os.environ.get("POLL_INTERVAL_S", "60"))
STATE_DIR = Path(os.environ.get("STATE_DIR", "/state"))
STATE_FILE = "trigger-state.json"
# The promote SHA file lives in the trigger-state bind mount (STATE_DIR), so
# it survives container recreates; the prod pipeline mounts that same host
# directory read-only and reads it to know which PR head SHA to pull from
# GHCR. The env override lets a running stack repoint it without an image
# rebuild.
PROMOTE_SHA_FILE = Path(os.environ.get("PROMOTE_SHA_FILE", "/state/promote.sha"))


def log(message: str) -> None:
    print(f"[trigger {time.strftime('%Y-%m-%dT%H:%M:%S%z')}] {message}", flush=True)


def default_state() -> dict[str, Any]:
    return {"main_sha": None, "prs": {}, "last_promote_sha": None}


def load_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default_state()
    state = default_state()
    if isinstance(data, dict):
        state.update(data)
    return state


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def parse_main_sha(payload: Any) -> str:
    if not isinstance(payload, dict) or not isinstance(payload.get("sha"), str):
        raise RuntimeError(f"GitHub commits/main response carries no sha: {str(payload)[:200]}")
    return payload["sha"]


def parse_pr_heads(payload: Any) -> list[dict[str, Any]]:
    """Open PRs as {number, branch, sha}. Malformed entries are skipped."""
    heads = []
    if not isinstance(payload, list):
        return heads
    for pr in payload:
        head = pr.get("head") if isinstance(pr, dict) else None
        if (
            isinstance(pr, dict)
            and isinstance(head, dict)
            and isinstance(head.get("sha"), str)
            and isinstance(head.get("ref"), str)
        ):
            heads.append({"number": pr.get("number"), "branch": head["ref"], "sha": head["sha"]})
    return heads


def decide_triggers(state: dict[str, Any], main_sha: str, prs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """New work to trigger: main first, then open PRs in API order."""
    triggers = []
    if main_sha and main_sha != state.get("main_sha") and main_sha != state.get("main_pending"):
        triggers.append({"kind": "main", "branch": "main", "sha": main_sha})
    seen = state.get("prs", {})
    for pr in prs:
        key = str(pr["number"])
        if pr["sha"] != seen.get(key) and pr["sha"] != state.get(f"pr_pending_{key}"):
            triggers.append({"kind": "pr", "branch": pr["branch"], "sha": pr["sha"], "number": key})
    return triggers


def record_triggered(state: dict[str, Any], trigger: dict[str, Any]) -> dict[str, Any]:
    new = dict(state)
    prs = dict(state.get("prs", {}))
    if trigger["kind"] == "main":
        new["main_sha"] = trigger["sha"]
    else:
        prs[str(trigger["number"])] = trigger["sha"]
        new["prs"] = prs
    return new


def http_request(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: int = 30,
) -> tuple[int, str]:
    request = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")


def github_get(path: str) -> Any:
    headers = {"Accept": "application/vnd.github+json"}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    status, body = http_request("GET", f"https://api.github.com/repos/{GITHUB_REPO}{path}", headers)
    if status != 200:
        raise RuntimeError(f"GitHub {path} returned {status}")
    return json.loads(body)


def parse_repo_lookup(payload: Any) -> int | None:
    """Woodpecker's internal repo id from a lookup response, or None."""
    if isinstance(payload, dict) and isinstance(payload.get("id"), int) and payload["id"] > 0:
        return payload["id"]
    return None


def lookup_repo_id() -> int | None:
    """Resolve Woodpecker's internal repo id from the GitHub owner/name.

    WOODPECKER_REPO_ID is an optional override; otherwise the trigger asks
    Woodpecker for the repo by ``weyenk/airlie`` and caches the answer.
    """
    global _repo_id_cache
    if WOODPECKER_REPO_ID:
        return WOODPECKER_REPO_ID
    if _repo_id_cache is not None:
        return _repo_id_cache
    if not WOODPECKER_TOKEN:
        return None
    status, body = http_request(
        "GET",
        f"{WOODPECKER_URL}/api/repos/lookup/{GITHUB_REPO}",
        {"Authorization": f"Bearer {WOODPECKER_TOKEN}"},
        timeout=30,
    )
    if status != 200:
        log(
            f"Woodpecker repo lookup for {GITHUB_REPO} returned {status}; "
            "sync the repo in the Woodpecker UI first"
        )
        return None
    try:
        resolved = parse_repo_lookup(json.loads(body))
    except ValueError:
        resolved = None
    if resolved is not None:
        _repo_id_cache = resolved
    return resolved


def woodpecker_trigger(branch: str) -> bool:
    if not WOODPECKER_TOKEN:
        log("WOODPECKER_TOKEN not set; cannot trigger")
        return False
    repo_id = lookup_repo_id()
    if not repo_id:
        return False
    # No `workflow` selection and no variables: the branch decides which of
    # preview/prod matches, and both depend on ci.
    payload = {"branch": branch}
    status, body = http_request(
        "POST",
        f"{WOODPECKER_URL}/api/repos/{repo_id}/pipelines",
        {"Authorization": f"Bearer {WOODPECKER_TOKEN}", "Content-Type": "application/json"},
        json.dumps(payload).encode(),
        timeout=60,
    )
    if status not in (200, 201, 204):
        log(f"Woodpecker trigger for {branch} returned {status}: {body[:200]}")
        return False
    if status == 204:
        # Woodpecker answers 204 when no workflow in this branch matches the
        # manual event — its own UI warns "no workflow to run" for the same
        # response. Nothing was queued, so do not claim a pipeline started.
        # The SHA is still recorded: re-polling it would answer 204 again.
        log(f"Woodpecker has no manual workflow for {branch}; nothing queued")
    return True


def write_promote_sha(state: dict[str, Any]) -> None:
    """Write the promote SHA (the PR head SHA that was preview-tested) to the file
    that the prod pipeline reads. This is the SHA8 of the image in GHCR."""
    promote_sha = state.get("last_promote_sha")
    if not promote_sha:
        return
    try:
        PROMOTE_SHA_FILE.parent.mkdir(parents=True, exist_ok=True)
        PROMOTE_SHA_FILE.write_text(promote_sha, encoding="utf-8")
        log(f"wrote promote SHA {promote_sha} to {PROMOTE_SHA_FILE}")
    except OSError as error:
        log(f"failed to write promote SHA file: {error}")


def poll_once(state_path: Path) -> None:
    state = load_state(state_path)
    main_sha = parse_main_sha(github_get("/commits/main"))
    prs = parse_pr_heads(github_get("/pulls?state=open&per_page=30"))

    # Track the last PR head SHA that was triggered. When a PR is merged and
    # main advances, this is the image the prod pipeline should pull from GHCR.
    for trigger in decide_triggers(state, main_sha, prs):
        if trigger["kind"] == "pr":
            state["last_promote_sha"] = trigger["sha"][:8]

    # Write the promote SHA for the prod pipeline to read BEFORE triggering:
    # the prod pipeline reads it in its first step, and record_triggered()
    # below marks main as seen, so once a trigger succeeds there is no
    # "main advanced" signal left to write on.
    if main_sha != state.get("main_sha"):
        write_promote_sha(state)

    for trigger in decide_triggers(state, main_sha, prs):
        if woodpecker_trigger(trigger["branch"]):
            state = record_triggered(state, trigger)
            save_state(state_path, state)
            log(f"triggered {trigger['kind']} pipeline for {trigger['branch']} ({trigger['sha'][:8]})")
        else:
            log(f"trigger failed for {trigger['branch']}; will retry next poll")


def main() -> int:
    state_path = STATE_DIR / STATE_FILE
    log(f"polling {GITHUB_REPO} every {POLL_INTERVAL_S}s -> {WOODPECKER_URL}")
    while True:
        try:
            poll_once(state_path)
        except Exception as error:
            log(f"poll error: {error}")
        time.sleep(POLL_INTERVAL_S)


if __name__ == "__main__":
    raise SystemExit(main())
