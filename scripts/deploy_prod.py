#!/usr/bin/env python3
"""Deploy the airlie release image to the homenet NAS (the only prod environment).

Pulls a pre-built image from the registry by digest, swaps it into the stack's compose file, and
recreates the containers. On a failed health check it rolls back to the digest that was running and
recreates again, so a bad release never leaves the box down.

Every service on the release image is released together — serve and the Telegram adapters are the same
wheel in the same image, so pinning one to a new digest and leaving another on an old one would ship
half a release.

This is the apply step the update-channel runbook (docs/wiki/ops/deploying.md) describes: airlie
itself never pulls or restarts its own runtime — a human or CI runs this against the stack. The
digest it pins is the release.json ``image.pull_digest`` (the registry digest of the tag operators
pull), never ``image.digest`` (the pre-bake build, which reports no digest and reads "unknown").

Usage:
    python scripts/deploy_prod.py --digest sha256:<hex> [--host homenet]
        [--stack-dir /volume1/Docker/PortainerCE/data/compose/16] [--key ~/.ssh/homenet_deploy_key]

Env:
    HOMENET_SSH_HOST — SSH target (default: homenet)
    IMAGE_PREFIX     — image reference prefix (default: ghcr.io/weyenk/airlie)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time

IMAGE_PREFIX = os.environ.get("IMAGE_PREFIX", "ghcr.io/weyenk/airlie")
DEFAULT_HOST = os.environ.get("HOMENET_SSH_HOST", "homenet")
DEFAULT_KEY = os.environ.get("HOMENET_SSH_KEY", "")
# The homenet stack is a Portainer stack, so its compose body lives in Portainer's project dir, not a
# hand-made directory: /volume1/Docker/airlie no longer exists (verified on the box 2026-12-27). The
# stack id is part of the path; --stack-dir overrides it for any other box or stack.
STACK_DIR = "/volume1/Docker/PortainerCE/data/compose/16"
COMPOSE_FILE = "docker-compose.yml"
HEALTH_URL = "http://127.0.0.1:18090/health"
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
HEALTH_WAIT_S = 60  # the container needs a few seconds to boot before /health answers
PULL_TIMEOUT_S = 1800  # a multi-GB image (torch included) can take well over 5 min to pull
# Every service on this image is recreated on every deploy — in separate steps, never in one
# `compose up`. Naming each service keeps an adapter's `depends_on: service_healthy` in force even
# under --no-deps, so an unhealthy serve would fail the command itself instead of reaching the
# health check.
SERVE_SERVICE = "airlie"
ADAPTER_SERVICE = "telegram"
# The second adapter: another person's bot, the same image and command as the first, its own bot
# token and a state volume of its own — two adapters sharing one state root would write the same
# telegram.sqlite file name over each other's store.
ADAPTER2_SERVICE = "telegram-ashley"
# The companion Postgres service. It is not an airlie image, so set_image never rewrites its line;
# it sits here for the missing-service check and is recreated before serve on every deploy.
COMPANION_SERVICE = "companion"
# The services that take the release image: serve plus every adapter. set_image's postcondition
# checks exactly these name the new reference before anything is recreated.
AIRLIE_SERVICES = (SERVE_SERVICE, ADAPTER_SERVICE, ADAPTER2_SERVICE)
SERVICES = (SERVE_SERVICE, ADAPTER_SERVICE, ADAPTER2_SERVICE, COMPANION_SERVICE)
ADAPTER_CONTAINER = "airlie-telegram"
ADAPTER2_CONTAINER = "airlie-telegram-ashley"
ADAPTER_SETTLE_S = 20  # long enough for a bad token or config to have crashed the adapter once
SSH_ERRORS = (RuntimeError, subprocess.TimeoutExpired)


def ssh(cmd: str, host: str, key: str, timeout: int = 300) -> str:
    """Run `cmd` on the NAS over SSH; return stdout. The host key must already be known."""
    argv = ["ssh"]
    if key:
        argv += ["-i", key, "-o", "IdentitiesOnly=yes"]
    argv += [host, cmd]
    result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise RuntimeError(f"ssh {host} failed ({result.returncode}): {result.stderr.strip()}")
    return result.stdout.strip()


def current_image(host: str, key: str, stack_dir: str) -> str | None:
    """The image reference the compose file currently names for the airlie services (the digest
    running now), or None when the file carries no airlie-image line — a box still on a handbuild.

    Scoped to the airlie prefix: the stack also carries the companion's `pgvector/pgvector:pg16`
    line, which `set_image` never rewrites, so an unscoped first-image-line read answers with a
    database reference the moment the file's service order changes — and the rollback would then
    pin serve to the Postgres image.
    """
    line = ssh(
        f"grep -E '^[[:space:]]*image: {re.escape(IMAGE_PREFIX)}' {stack_dir}/{COMPOSE_FILE} | head -1",
        host,
        key,
    )
    if not line:
        return None
    return line.split("image:", 1)[1].strip().strip("\"'")


def set_image(host: str, key: str, stack_dir: str, reference: str) -> None:
    """Point every airlie ``image:`` line in the compose file at `reference`, keeping each line's
    indentation.

    Only airlie-image lines are rewritten: serve and the Telegram adapters are the same wheel in the
    same image, and a stack that mixed a new serve with a stale adapter would have deployed half a
    release. The `companion` service's pgvector line is not an airlie image and must keep its own
    tag — an unscoped rewrite would pin Postgres to a release digest it never had. The pattern
    is anchored to the key at the start of a line — the file explains its own image choices in
    comments, and prose must not be swept up with the pin.

    The postcondition is the guard against a silent no-op: a line the sed pattern does not recognise
    (a handbuild, a quoted value, a foreign registry) survives the rewrite, and without the check
    the deploy recreates the OLD image and prints ok. `docker compose config` resolves every
    service's image, so each airlie service must name `reference` before anything is recreated — a
    count of matching lines cannot tell a fully rewritten stack from one a missed line left half on
    an old reference.
    """
    ssh(
        f"sed -i -E 's|^([[:space:]]*)image: ghcr\\.io/weyenk/airlie.*|\\1image: {reference}|' "
        f"{stack_dir}/{COMPOSE_FILE}",
        host,
        key,
    )
    resolved = ssh(f"cd {stack_dir} && docker compose config --format json", host, key)
    try:
        services = json.loads(resolved).get("services", {})
    except (ValueError, AttributeError) as e:
        raise RuntimeError(f"compose config output unreadable after the rewrite: {e}") from e
    stale = [name for name in AIRLIE_SERVICES if services.get(name, {}).get("image") != reference]
    if stale:
        raise RuntimeError(
            f"{stack_dir}/{COMPOSE_FILE} on {host}: after the rewrite, service(s) {', '.join(stale)} "
            f"still name something other than {reference} — the rewrite missed a line (handbuild, "
            "quoted or foreign-registry?); fix the file by hand and redeploy"
        )


def missing_services(host: str, key: str, stack_dir: str) -> list[str]:
    """The services this script releases that the box's compose file does not define."""
    defined = ssh(f"cd {stack_dir} && docker compose config --services", host, key).split()
    return [name for name in SERVICES if name not in defined]


def recreate(host: str, key: str, stack_dir: str, service: str) -> None:
    """Recreate one service on whatever image the compose file names now."""
    ssh(f"cd {stack_dir} && docker compose up -d --no-deps {service}", host, key)


def release_serve(host: str, key: str, stack_dir: str, reference: str) -> bool:
    """Pin the stack to `reference`, recreate serve and say whether it answers /health. A command that
    fails or times out on the way is an unhealthy release, not a crash: the caller has to get as far as
    the rollback."""
    try:
        set_image(host, key, stack_dir, reference)
        recreate(host, key, stack_dir, SERVE_SERVICE)
        return wait_healthy(host, key)
    except SSH_ERRORS as e:
        print(f"[deploy] {e}", file=sys.stderr)
        return False


def adapter_state(host: str, key: str, container: str) -> tuple[str, str]:
    """An adapter container's status and restart count. Not `.State.Running`: Docker keeps that true
    while a container is waiting to be restarted, so a crash loop reads as up."""
    out = ssh(
        f"docker inspect -f '{{{{.State.Status}}}} {{{{.RestartCount}}}}' {container} || echo missing 0",
        host,
        key,
    )
    status, _, restarts = out.splitlines()[-1].partition(" ")
    return status, restarts


def adapter_stays_up(host: str, key: str, container: str) -> bool:
    """Whether the adapter is running and has not restarted while we watched."""
    before = adapter_state(host, key, container)
    time.sleep(ADAPTER_SETTLE_S)
    return before[0] == "running" and adapter_state(host, key, container) == before


def release_companion(host: str, key: str, stack_dir: str) -> None:
    """Recreate the companion Postgres service before serve. Reported, never fatal: it holds no
    release image, so a failed recreate leaves the old database running and serve's health check is
    still the judge. A fresh `up -d --no-deps` on an already-running container is a no-op."""
    try:
        recreate(host, key, stack_dir, COMPANION_SERVICE)
        print(f"[deploy] {COMPANION_SERVICE} is running")
    except SSH_ERRORS as e:
        print(f"[deploy] WARNING: {COMPANION_SERVICE} did not recreate — {e}", file=sys.stderr)


def release_adapter(host: str, key: str, stack_dir: str, service: str, container: str) -> None:
    """Recreate one Telegram adapter and say whether it stayed up. Reported, never fatal: a deploy is
    judged on serve answering /health, and rolling a healthy serve back because an adapter is down
    would trade a working product for a working bot."""
    try:
        recreate(host, key, stack_dir, service)
        up = adapter_stays_up(host, key, container)
    except SSH_ERRORS as e:
        print(f"[deploy] {e}", file=sys.stderr)
        up = False
    if up:
        print(f"[deploy] {container} is running")
    else:
        print(
            f"[deploy] WARNING: {container} is not running — on {host}: docker logs {container}",
            file=sys.stderr,
        )


def release_adapters(host: str, key: str, stack_dir: str) -> None:
    """Both Telegram adapters, each reported on its own: one bot being down is a warning, never a
    reason to roll a healthy serve back — and never a reason to skip reporting the other."""
    release_adapter(host, key, stack_dir, ADAPTER_SERVICE, ADAPTER_CONTAINER)
    release_adapter(host, key, stack_dir, ADAPTER2_SERVICE, ADAPTER2_CONTAINER)


def health_ok(host: str, key: str) -> bool:
    """Whether /health answers 200 from the NAS itself."""
    code = ssh(f"curl -s -o /dev/null -w '%{{http_code}}' {HEALTH_URL} || echo 000", host, key)
    return code == "200"


def wait_healthy(host: str, key: str, timeout_s: int = HEALTH_WAIT_S) -> bool:
    """Poll /health until it answers 200 or the timeout passes. The container needs a few seconds to
    boot before the port is live, so an immediate check would give a false negative and roll back a
    healthy deploy."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if health_ok(host, key):
            return True
        time.sleep(3)
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--digest", required=True, help="the release image.pull_digest (sha256:<hex>)")
    parser.add_argument("--host", default=DEFAULT_HOST, help="SSH target (default: homenet)")
    parser.add_argument("--stack-dir", default=STACK_DIR, help="stack directory on the NAS")
    parser.add_argument(
        "--key", default=DEFAULT_KEY, help="ssh identity for the NAS (default: HOMENET_SSH_KEY)"
    )
    args = parser.parse_args()

    if not DIGEST_RE.match(args.digest):
        print(f"refusing: {args.digest} is not a sha256:<64 hex> digest", file=sys.stderr)
        return 2

    host, key, stack_dir = args.host, args.key, args.stack_dir
    image = f"{IMAGE_PREFIX}@{args.digest}"
    print(f"[deploy] deploying {image} to {host}:{stack_dir}")

    # Before anything is written: a recreate that fails on an old compose file would leave the file
    # naming a digest that never ran, and the next deploy would take that for its rollback target.
    # The preflight itself runs compose over SSH, and a missing ${VAR:?} stack entry kills that
    # command — a clean refusal is the discipline here, not a traceback (Portainer's own Env is not
    # what the script's compose reads; see deploy/homenet/README.md).
    try:
        missing = missing_services(host, key, stack_dir)
        previous = current_image(host, key, stack_dir)
    except SSH_ERRORS as e:
        print(f"refusing: compose preflight failed on {host}: {e}", file=sys.stderr)
        return 2
    if missing:
        print(
            f"refusing: {stack_dir}/{COMPOSE_FILE} on {host} defines no service {', '.join(missing)}; "
            "add it from this release's deploy/homenet/docker-compose.yml, keeping that file's own mounts",
            file=sys.stderr,
        )
        return 2

    if previous is None:
        print(
            f"refusing: {stack_dir}/{COMPOSE_FILE} on {host} names no {IMAGE_PREFIX} image line — "
            "the box may run a handbuild, and the script can neither rewrite nor roll back to a "
            "reference it does not recognise; point the airlie image lines at a registry reference "
            "first",
            file=sys.stderr,
        )
        return 2
    print(f"[deploy] currently running: {previous}")

    print(f"[deploy] pulling {image} ...")
    ssh(f"docker pull {image}", host, key, timeout=PULL_TIMEOUT_S)

    print("[deploy] swapping the compose image and recreating ...")
    release_companion(host, key, stack_dir)
    if release_serve(host, key, stack_dir, image):
        print(f"[deploy] ok — {host} now runs {image}")
        release_adapters(host, key, stack_dir)
        print(f"[deploy] previous was {previous}; roll back with: deploy_prod.py --digest <its digest>")
        return 0

    print("[deploy] serve did not come up healthy — rolling back ...", file=sys.stderr)
    if release_serve(host, key, stack_dir, previous):
        print(f"[deploy] rolled back to {previous} and healthy", file=sys.stderr)
        release_adapters(host, key, stack_dir)
    else:
        print(f"[deploy] ROLLBACK FAILED — {host} is not healthy; inspect manually", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
