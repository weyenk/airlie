#!/usr/bin/env python3
"""Outbound trigger for Woodpecker: poll GitHub, start manual pipelines.

Woodpecker is webhook-driven, and this NAS has no public inbound endpoint
worth exposing. So a small trigger polls GitHub's API (outbound only) and
asks Woodpecker to run a manual pipeline for new work:

- new HEAD on main              -> DEPLOY_TARGET=prod    (merge is the gate)
- new head on an open PR branch -> DEPLOY_TARGET=preview (preview only)

The Woodpecker server still needs a GitHub OAuth app (user-created) and the
repo synced once via the UI; the trigger only needs a Woodpecker personal
access token and the numeric repo id. State (which SHAs were triggered) is
a JSON file in STATE_DIR; a SHA is recorded only after a 2xx response.

Run as the woodpecker-trigger container (see docker-compose.yml).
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
WOODPECKER_REPO_ID = int(os.environ.get("WOODPECKER_REPO_ID", "0"))
POLL_INTERVAL_S = int(os.environ.get("POLL_INTERVAL_S", "60"))
STATE_DIR = Path(os.environ.get("STATE_DIR", "/state"))
STATE_FILE = "trigger-state.json"


def log(message: str) -> None:
    print(f"[trigger {time.strftime('%Y-%m-%dT%H:%M:%S%z')}] {message}", flush=True)


def default_state() -> dict[str, Any]:
    return {"main_sha": None, "prs": {}}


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
        triggers.append(
            {"kind": "main", "branch": "main", "sha": main_sha, "variables": {"DEPLOY_TARGET": "prod"}}
        )
    seen = state.get("prs", {})
    for pr in prs:
        key = str(pr["number"])
        if pr["sha"] != seen.get(key) and pr["sha"] != state.get(f"pr_pending_{key}"):
            variables = {"DEPLOY_TARGET": "preview", "PR_NUMBER": str(pr["number"])}
            triggers.append({"kind": "pr", "branch": pr["branch"], "sha": pr["sha"], "variables": variables})
    return triggers


def record_triggered(state: dict[str, Any], trigger: dict[str, Any]) -> dict[str, Any]:
    new = dict(state)
    prs = dict(state.get("prs", {}))
    if trigger["kind"] == "main":
        new["main_sha"] = trigger["sha"]
    else:
        prs[str(trigger["variables"]["PR_NUMBER"])] = trigger["sha"]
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


def woodpecker_trigger(branch: str, variables: dict[str, str]) -> bool:
    if not WOODPECKER_TOKEN or not WOODPECKER_REPO_ID:
        log("WOODPECKER_TOKEN/WOODPECKER_REPO_ID not set; cannot trigger")
        return False
    payload = {"branch": branch, "variables": variables}
    status, body = http_request(
        "POST",
        f"{WOODPECKER_URL}/api/repos/{WOODPECKER_REPO_ID}/pipelines",
        {"Authorization": f"Bearer {WOODPECKER_TOKEN}", "Content-Type": "application/json"},
        json.dumps(payload).encode(),
        timeout=60,
    )
    if status not in (200, 201, 204):
        log(f"Woodpecker trigger for {branch} returned {status}: {body[:200]}")
        return False
    return True


def poll_once(state_path: Path) -> None:
    state = load_state(state_path)
    main_sha = parse_main_sha(github_get("/commits/main"))
    prs = parse_pr_heads(github_get("/pulls?state=open&per_page=30"))
    for trigger in decide_triggers(state, main_sha, prs):
        if woodpecker_trigger(trigger["branch"], trigger["variables"]):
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
