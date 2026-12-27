#!/usr/bin/env python3
"""NAS build/deploy poller for airlie.

Loops outbound only: polls the GitHub API for main's HEAD, builds the release
image locally, deploys it to airlie-preview, and then waits for a human
Approve/Reject click before the same image goes to prod (Portainer stack 16).
No inbound webhook, no tunnel, no GitHub Actions.

Run as the airlie-poller container (see docker-compose.yml) with
`docker compose up -d`. Approval is served on APPROVAL_PORT; `approve`,
`reject` and `status` subcommands are the CLI fallback.

Secrets (GITHUB_TOKEN, PORTAINER_API_KEY, POLLER_APPROVE_TOKEN) come from the
NAS-only poller.env. Portainer stack Env values are read server-side and
round-tripped in memory only; they are never logged or written to disk.
"""

from __future__ import annotations

import hmac
import html
import json
import os
import re
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

GITHUB_REPO = os.environ.get("GITHUB_REPO", "weyenk/airlie")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
POLL_INTERVAL_S = int(os.environ.get("POLL_INTERVAL_S", "60"))
STATE_DIR = Path(os.environ.get("STATE_DIR", "/state"))
WORK_DIR = Path(os.environ.get("WORK_DIR", "/work"))
PREVIEW_DIR = Path(os.environ.get("PREVIEW_DIR", "/volume1/Docker/airlie-preview"))
PROD_COMPOSE = Path(
    os.environ.get("PROD_COMPOSE", "/volume1/Docker/PortainerCE/data/compose/16/docker-compose.yml")
)
PROD_STACK_ID = int(os.environ.get("PROD_STACK_ID", "16"))
PORTAINER_ENDPOINT_ID = int(os.environ.get("PORTAINER_ENDPOINT_ID", "3"))
PORTAINER_URL = os.environ.get("PORTAINER_URL", "http://127.0.0.1:19900").rstrip("/")
PORTAINER_API_KEY = os.environ.get("PORTAINER_API_KEY", "")
APPROVAL_PORT = int(os.environ.get("APPROVAL_PORT", "18092"))
APPROVE_TOKEN = os.environ.get("POLLER_APPROVE_TOKEN", "")
PREVIEW_HEALTH_URL = os.environ.get("PREVIEW_HEALTH_URL", "http://127.0.0.1:18091/health")
PROD_HEALTH_URL = os.environ.get("PROD_HEALTH_URL", "http://127.0.0.1:18090/health")
RETRY_AFTER_S = int(os.environ.get("RETRY_AFTER_S", "600"))

HANDBUILD_RE = re.compile(r"^(\s*image:\s*)airlie-handbuild-\S+(\s*)$", re.MULTILINE)
STATE_FILE = "state.json"


class PollerError(RuntimeError):
    pass


def log(message: str) -> None:
    print(f"[poller {time.strftime('%Y-%m-%dT%H:%M:%S%z')}] {message}", flush=True)


# ---------------------------------------------------------------- pure helpers


def image_tag_for_sha(sha: str) -> str:
    return f"airlie-handbuild-{sha[:8]}:latest"


def swap_image_lines(text: str, new_ref: str) -> tuple[str, int]:
    """Point every airlie-handbuild image line at `new_ref`; leave other lines alone.

    Returns (new text, number of lines rewritten). Caller decides whether the
    count is acceptable (>=1 preview, >=2 prod).
    """
    count = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return f"{match.group(1)}{new_ref}{match.group(2)}"

    return HANDBUILD_RE.sub(replace, text), count


def parse_commit_sha(payload: Any) -> str:
    if not isinstance(payload, dict) or not isinstance(payload.get("sha"), str):
        raise PollerError(f"GitHub response carries no commit sha: {str(payload)[:200]}")
    return payload["sha"]


def default_state() -> dict[str, Any]:
    return {
        "last_built_sha": None,
        "last_good_preview": None,
        "last_good_prod": None,
        "last_failed_sha": None,
        "last_failed_at": 0.0,
        "pending": None,
    }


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


def should_build(state: dict[str, Any], sha: str, now: float) -> bool:
    """Whether `sha` needs a fresh build given what state says already happened."""
    if sha == state.get("last_built_sha"):
        return False
    pending = state.get("pending")
    if isinstance(pending, dict) and pending.get("sha") == sha:
        return False
    return not (
        sha == state.get("last_failed_sha") and now - float(state.get("last_failed_at", 0)) < RETRY_AFTER_S
    )


def make_pending(state: dict[str, Any], sha: str, tag: str) -> dict[str, Any]:
    """A copy of `state` with pending set to this build, superseding any older one."""
    new = dict(state)
    new["pending"] = {"sha": sha, "image": tag, "created_at": time.time()}
    return new


def clear_pending(state: dict[str, Any]) -> dict[str, Any]:
    new = dict(state)
    new["pending"] = None
    return new


def portainer_update_payload(name: str, compose_text: str, env: list[Any]) -> dict[str, Any]:
    """The PUT body for a string stack: new compose content + Env verbatim.

    Env is passed through exactly as GET returned it, so a stack update never
    drops a value the poller was not told about. Never log the result.
    """
    return {"Name": name, "StackFileContent": compose_text, "Env": env}


# ---------------------------------------------------------------- I/O seams


def run_cmd(argv: list[str], cwd: Path | None = None, timeout: int = 600) -> str:
    result = subprocess.run(
        argv, cwd=str(cwd) if cwd else None, capture_output=True, text=True, timeout=timeout
    )
    if result.returncode != 0:
        raise PollerError(f"{' '.join(argv)} failed ({result.returncode}): {result.stderr.strip()[-500:]}")
    return result.stdout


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


def fetch_main_sha(token: str = GITHUB_TOKEN) -> str:
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    status, body = http_request("GET", f"https://api.github.com/repos/{GITHUB_REPO}/commits/main", headers)
    if status != 200:
        raise PollerError(f"GitHub commits/main returned {status}")
    return parse_commit_sha(json.loads(body))


def wait_healthy(url: str, timeout_s: int = 180, interval_s: int = 3) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            status, _ = http_request("GET", url, timeout=5)
            if status == 200:
                return True
        except Exception:
            pass
        time.sleep(interval_s)
    return False


def wait_for_images(names: list[str], tag: str, timeout_s: int = 300, interval_s: int = 3) -> bool:
    """Wait until every named container runs `tag`.

    Portainer redeploys asynchronously: the old container can still answer
    /health for a minute or two after the PUT, so health alone can report a
    success the new containers have not earned yet.
    """
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            out = run_cmd(
                ["docker", "inspect", "--format", "{{.Name}} {{.Config.Image}}", *names], timeout=30
            )
            if all(f"/{name} {tag}" in out for name in names):
                return True
        except Exception:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval_s)


# ---------------------------------------------------------------- build


def sync_checkout(sha: str) -> Path:
    checkout = WORK_DIR / "checkout"
    if not (checkout / ".git").exists():
        run_cmd(
            [
                "git",
                "clone",
                "--depth",
                "1",
                "--branch",
                "main",
                f"https://github.com/{GITHUB_REPO}.git",
                str(checkout),
            ],
            timeout=300,
        )
    run_cmd(["git", "-C", str(checkout), "fetch", "--depth", "1", "origin", sha], timeout=300)
    run_cmd(["git", "-C", str(checkout), "checkout", "-f", "FETCH_HEAD"], timeout=60)
    return checkout


def build_image(checkout: Path, sha: str) -> str:
    tag = image_tag_for_sha(sha)
    run_cmd(["uv", "build"], cwd=checkout, timeout=600)
    with open(checkout / "pyproject.toml", "rb") as handle:
        version = str(tomllib.load(handle)["project"]["version"])
    run_cmd(
        [
            "docker",
            "buildx",
            "build",
            "--load",
            "-f",
            "ops/release/Containerfile",
            "--build-arg",
            f"VERSION={version}",
            "--build-arg",
            f"REVISION={sha}",
            "-t",
            tag,
            ".",
        ],
        cwd=checkout,
        timeout=3600,
    )
    return tag


# ---------------------------------------------------------------- deploys


def _previous_tag(compose_text: str) -> str:
    match = re.search(r"image:\s*(airlie-handbuild-\S+)", compose_text)
    return match.group(1) if match else ""


def deploy_preview(tag: str, sha: str) -> bool:
    """Swap the preview compose image and recreate only the airlie service."""
    compose = PREVIEW_DIR / "docker-compose.yml"
    original = compose.read_text(encoding="utf-8")
    new_text, count = swap_image_lines(original, tag)
    if count < 1:
        raise PollerError(f"{compose} names no airlie-handbuild image line")
    backup = PREVIEW_DIR / f"docker-compose.yml.bak-pre-{sha[:8]}"
    backup.write_text(original, encoding="utf-8")
    compose.write_text(new_text, encoding="utf-8")
    try:
        run_cmd(["docker", "compose", "-f", str(compose), "up", "-d", "airlie"], timeout=300)
        if wait_for_images(["airlie-preview"], tag, timeout_s=180) and wait_healthy(
            PREVIEW_HEALTH_URL, timeout_s=120
        ):
            return True
    except Exception as error:
        log(f"preview deploy raised: {error}")
    # Restore the previous image and try to bring preview back.
    compose.write_text(original, encoding="utf-8")
    try:
        run_cmd(["docker", "compose", "-f", str(compose), "up", "-d", "airlie"], timeout=300)
        wait_healthy(PREVIEW_HEALTH_URL, timeout_s=120)
    except Exception:
        pass
    return False


def portainer_get_stack(stack_id: int) -> tuple[str, list[Any]]:
    status, body = http_request(
        "GET",
        f"{PORTAINER_URL}/api/stacks/{stack_id}",
        {"X-API-Key": PORTAINER_API_KEY},
    )
    if status != 200:
        raise PollerError(f"Portainer GET /api/stacks/{stack_id} returned {status}")
    data = json.loads(body)
    return str(data["Name"]), data.get("Env", [])


def portainer_put_stack(stack_id: int, name: str, compose_text: str, env: list[Any]) -> None:
    status, body = http_request(
        "PUT",
        f"{PORTAINER_URL}/api/stacks/{stack_id}?endpointId={PORTAINER_ENDPOINT_ID}",
        {"X-API-Key": PORTAINER_API_KEY, "Content-Type": "application/json"},
        json.dumps(portainer_update_payload(name, compose_text, env)).encode(),
        timeout=120,
    )
    if status not in (200, 201):
        raise PollerError(f"Portainer PUT /api/stacks/{stack_id} returned {status}: {body[:200]}")


def deploy_prod(tag: str) -> bool:
    """Deploy `tag` to prod stack 16 via the Portainer API. Roll back on failure."""
    original = PROD_COMPOSE.read_text(encoding="utf-8")
    new_text, count = swap_image_lines(original, tag)
    if count < 2:
        raise PollerError(f"{PROD_COMPOSE} names {count} airlie-handbuild lines, expected 2")
    name, env = portainer_get_stack(PROD_STACK_ID)
    portainer_put_stack(PROD_STACK_ID, name, new_text, env)
    if wait_for_images(["airlie", "airlie-telegram"], tag, timeout_s=300) and wait_healthy(
        PROD_HEALTH_URL, timeout_s=240
    ):
        return True
    log("prod deploy did not reach the new image healthy; rolling back")
    portainer_put_stack(PROD_STACK_ID, name, original, env)
    wait_for_images(["airlie", "airlie-telegram"], _previous_tag(original), timeout_s=300)
    wait_healthy(PROD_HEALTH_URL, timeout_s=240)
    return False


# ---------------------------------------------------------------- approval


def approve_pending(state_path: Path) -> bool:
    state = load_state(state_path)
    pending = state.get("pending")
    if not isinstance(pending, dict):
        log("approve: nothing pending")
        return False
    sha, tag = str(pending["sha"]), str(pending["image"])
    if not deploy_prod(tag):
        log(f"approve: prod deploy of {tag} unhealthy; pending kept for retry")
        return False
    state = clear_pending(state)
    state["last_good_prod"] = tag
    state["last_built_sha"] = sha
    save_state(state_path, state)
    log(f"approve: prod now runs {tag}")
    return True


def reject_pending(state_path: Path) -> bool:
    state = load_state(state_path)
    pending = state.get("pending")
    if not isinstance(pending, dict):
        log("reject: nothing pending")
        return False
    state = clear_pending(state)
    state["last_built_sha"] = str(pending["sha"])
    save_state(state_path, state)
    log(f"reject: {pending.get('image')} dropped; prod untouched")
    return True


def render_page(state: dict[str, Any]) -> str:
    pending = state.get("pending")
    if isinstance(pending, dict):
        body = (
            f"<p>Pending build <code>{html.escape(str(pending['sha']))}</code> "
            f"image <code>{html.escape(str(pending['image']))}</code> is healthy on "
            f"preview (http://airlie-preview.home.arpa). Approve it for prod?</p>"
        )
    else:
        body = "<p>No pending deploy. The poller will post the next main build here.</p>"
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>airlie deploy approval</title></head>
<body><h1>airlie deploy approval</h1>{body}
<p>Last good preview: <code>{html.escape(str(state.get("last_good_preview") or "—"))}</code><br>
Last good prod: <code>{html.escape(str(state.get("last_good_prod") or "—"))}</code></p>
<form method="post" action="/approve"><p><input type="password" name="token" required>
<button type="submit">Approve prod deploy</button></p></form>
<form method="post" action="/reject"><p><input type="password" name="token" required>
<button type="submit">Reject</button></p></form>
</body></html>"""


class ApprovalHandler(BaseHTTPRequestHandler):
    state_path: Path = STATE_DIR / STATE_FILE
    lock = threading.Lock()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        log(f"approval {self.address_string()} {format % args}")

    def _token_ok(self, fields: dict[str, list[str]]) -> bool:
        if not APPROVE_TOKEN:
            return False
        return hmac.compare_digest(fields.get("token", [""])[0], APPROVE_TOKEN)

    def do_GET(self) -> None:  # noqa: N802 - stdlib signature
        if self.path != "/":
            self.send_error(404)
            return
        with self.lock:
            state = load_state(self.state_path)
        body = render_page(state).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802 - stdlib signature
        length = int(self.headers.get("Content-Length", "0"))
        fields = urllib.parse.parse_qs(self.rfile.read(length).decode())
        if not self._token_ok(fields):
            self.send_error(403)
            return
        if self.path == "/approve":
            with self.lock:
                ok = approve_pending(self.state_path)
            self.send_response(200 if ok else 500)
        elif self.path == "/reject":
            with self.lock:
                ok = reject_pending(self.state_path)
            self.send_response(200 if ok else 404)
        else:
            self.send_error(404)
            return
        self.end_headers()


def serve_approval(state_path: Path) -> None:
    ApprovalHandler.state_path = state_path
    ThreadingHTTPServer(("0.0.0.0", APPROVAL_PORT), ApprovalHandler).serve_forever()


# ---------------------------------------------------------------- main loop


def process_new_sha(sha: str, state_path: Path) -> None:
    log(f"new main HEAD {sha}; building")
    checkout = sync_checkout(sha)
    tag = build_image(checkout, sha)
    if not deploy_preview(tag, sha):
        log(f"preview unhealthy for {tag}; prod untouched, will retry after backoff")
        state = load_state(state_path)
        state["last_failed_sha"] = sha
        state["last_failed_at"] = time.time()
        save_state(state_path, state)
        return
    state = load_state(state_path)
    state = make_pending(state, sha, tag)
    state["last_good_preview"] = tag
    state["last_built_sha"] = sha
    save_state(state_path, state)
    log(f"{tag} healthy on preview and pending approval")


def main(argv: list[str]) -> int:
    state_path = STATE_DIR / STATE_FILE
    if len(argv) > 1:
        command = argv[1]
        if command == "approve":
            return 0 if approve_pending(state_path) else 1
        if command == "reject":
            return 0 if reject_pending(state_path) else 1
        if command == "status":
            print(json.dumps(load_state(state_path), indent=2, sort_keys=True))
            return 0
        print(f"unknown command: {command}", file=sys.stderr)
        return 2

    if not PORTAINER_API_KEY:
        log("PORTAINER_API_KEY is not set; prod deploys will fail until it is")
    if not APPROVE_TOKEN:
        log("POLLER_APPROVE_TOKEN is not set; approval clicks will be refused")
    threading.Thread(target=serve_approval, args=(state_path,), daemon=True).start()
    log(f"approval page on :{APPROVAL_PORT}; polling {GITHUB_REPO}@main every {POLL_INTERVAL_S}s")
    while True:
        try:
            sha = fetch_main_sha()
            if should_build(load_state(state_path), sha, time.time()):
                process_new_sha(sha, state_path)
        except Exception as error:
            log(f"poll error: {error}")
        time.sleep(POLL_INTERVAL_S)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
