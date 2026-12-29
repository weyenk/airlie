#!/usr/bin/env python3
"""Deploy a locally built airlie-handbuild image to preview or prod.

Invoked by .woodpecker/*.yml steps (image: docker:cli, python installed via
apk). stdlib only. Usage:

    python3 deploy/woodpecker/deploy.py preview <tag>
    python3 deploy/woodpecker/deploy.py prod <tag>

Preview swaps the preview compose file and recreates only the airlie
service. Prod goes through the Portainer API (the compose dir is
root-owned): GET the stack, swap both image lines, PUT with the stack's
Env round-tripped verbatim, then wait for both containers to report the
new image and /health to answer. Roll back on failure.

Secrets: PORTAINER_API_KEY comes from a Woodpecker repo secret. Stack Env
values are read server-side and round-tripped in memory only; never logged.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

PREVIEW_DIR = Path(os.environ.get("PREVIEW_DIR", "/volume1/Docker/airlie-preview"))
PROD_COMPOSE = Path(
    os.environ.get("PROD_COMPOSE", "/volume1/Docker/PortainerCE/data/compose/16/docker-compose.yml")
)
PROD_STACK_ID = int(os.environ.get("PROD_STACK_ID", "16"))
PORTAINER_ENDPOINT_ID = int(os.environ.get("PORTAINER_ENDPOINT_ID", "3"))
PORTAINER_URL = os.environ.get("PORTAINER_URL", "http://127.0.0.1:19900").rstrip("/")
PORTAINER_API_KEY = os.environ.get("PORTAINER_API_KEY", "")

HANDBUILD_RE = re.compile(r"^(\s*image:\s*)airlie-handbuild-\S+(\s*)$", re.MULTILINE)


class DeployError(RuntimeError):
    pass


def log(message: str) -> None:
    print(f"[deploy {time.strftime('%Y-%m-%dT%H:%M:%S%z')}] {message}", flush=True)


def swap_image_lines(text: str, new_ref: str) -> tuple[str, int]:
    count = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return f"{match.group(1)}{new_ref}{match.group(2)}"

    return HANDBUILD_RE.sub(replace, text), count


def previous_tag(compose_text: str) -> str:
    match = re.search(r"image:\s*(airlie-handbuild-\S+)", compose_text)
    return match.group(1) if match else ""


def portainer_update_payload(name: str, compose_text: str, env: list[Any]) -> dict[str, Any]:
    return {"Name": name, "StackFileContent": compose_text, "Env": env}


def run_cmd(argv: list[str], cwd: Path | None = None, timeout: int = 600) -> str:
    result = subprocess.run(
        argv, cwd=str(cwd) if cwd else None, capture_output=True, text=True, timeout=timeout
    )
    if result.returncode != 0:
        raise DeployError(f"{' '.join(argv)} failed ({result.returncode}): {result.stderr.strip()[-500:]}")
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


def wait_healthy(container: str, port: int, timeout_s: int = 180, interval_s: int = 3) -> bool:
    """Wait until the named container answers /health on its own port.

    The probe runs inside the target container, over the mounted socket, not from
    this step: a Woodpecker step sits on the Woodpecker bridge, where the host's
    loopback does not exist — and published ports on the bridge gateway time out
    on this NAS — so 127.0.0.1 here would never be the service's address.
    """
    probe = (
        "import urllib.request, sys; "
        f"r = urllib.request.urlopen('http://127.0.0.1:{port}/health', timeout=5); "
        "sys.exit(0 if r.status == 200 else 1)"
    )
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            run_cmd(["docker", "exec", container, "python", "-c", probe], timeout=30)
            return True
        except Exception:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval_s)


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
                ["docker", "inspect", "--format", "{{.Name}} {{.Config.Image}}", *names],
                timeout=30,
            )
            if all(f"/{name} {tag}" in out for name in names):
                return True
        except Exception:
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval_s)


def deploy_preview(tag: str) -> bool:
    compose = PREVIEW_DIR / "docker-compose.yml"
    original = compose.read_text(encoding="utf-8")
    new_text, count = swap_image_lines(original, tag)
    if count < 1:
        raise DeployError(f"{compose} names no airlie-handbuild image line")
    short = re.search(r"airlie-handbuild-([0-9a-f]+):", tag).group(1)
    backup = PREVIEW_DIR / f"docker-compose.yml.bak-pre-{short}"
    backup.write_text(original, encoding="utf-8")
    compose.write_text(new_text, encoding="utf-8")
    try:
        run_cmd(["docker", "compose", "-f", str(compose), "up", "-d", "airlie"], timeout=300)
        if wait_for_images(["airlie-preview"], tag, timeout_s=180) and wait_healthy(
            "airlie-preview", 8090, timeout_s=120
        ):
            return True
    except Exception as error:
        log(f"preview deploy raised: {error}")
    compose.write_text(original, encoding="utf-8")
    try:
        run_cmd(["docker", "compose", "-f", str(compose), "up", "-d", "airlie"], timeout=300)
        wait_healthy("airlie-preview", 8090, timeout_s=120)
    except Exception:
        pass
    return False


def portainer_get_stack(stack_id: int) -> tuple[str, list[Any]]:
    status, body = http_request(
        "GET", f"{PORTAINER_URL}/api/stacks/{stack_id}", {"X-API-Key": PORTAINER_API_KEY}
    )
    if status != 200:
        raise DeployError(f"Portainer GET /api/stacks/{stack_id} returned {status}")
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
        raise DeployError(f"Portainer PUT /api/stacks/{stack_id} returned {status}: {body[:200]}")


def deploy_prod(tag: str) -> bool:
    original = PROD_COMPOSE.read_text(encoding="utf-8")
    new_text, count = swap_image_lines(original, tag)
    if count < 2:
        raise DeployError(f"{PROD_COMPOSE} names {count} airlie-handbuild lines, expected 2")
    name, env = portainer_get_stack(PROD_STACK_ID)
    portainer_put_stack(PROD_STACK_ID, name, new_text, env)
    if wait_for_images(["airlie", "airlie-telegram"], tag, timeout_s=300) and wait_healthy(
        "airlie", 8090, timeout_s=240
    ):
        return True
    log("prod deploy did not reach the new image healthy; rolling back")
    portainer_put_stack(PROD_STACK_ID, name, original, env)
    wait_for_images(["airlie", "airlie-telegram"], previous_tag(original), timeout_s=300)
    wait_healthy("airlie", 8090, timeout_s=240)
    return False


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] not in ("preview", "prod"):
        print("usage: deploy.py preview|prod <airlie-handbuild-<sha8>:latest>", file=sys.stderr)
        return 2
    ok = deploy_preview(argv[2]) if argv[1] == "preview" else deploy_prod(argv[2])
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
