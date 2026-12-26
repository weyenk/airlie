#!/usr/bin/env python3
"""Push one Apple Health export file into airlie's health-ingest endpoint (slice 3b).

The write side airlie owns now that `apple-bridge` is retired: the export file's bytes go
as-is — opaque, unparsed — to `POST /v1/airlie/health/samples?export_id=…`, where serve
stores them under `health:<export_id>` for the authenticated person. One file per call;
re-running the same export id replaces the previous copy, as the old `health_samples`
table's key did. The script never parses the export: airlie has no query shape for health
data yet, and inventing one here would bake a guess into a file the person may re-export.

Auth is a per-person bearer credential (the one the Telegram adapter exchanges for, or a
session minted by serve) named by --token-env — never the shared admin key, which serve
refuses for ingest. Secrets stay in the environment, never in git.

Usage:
    AIRLIE_HEALTH_TOKEN=<per-person bearer> \
    python scripts/ingest_health.py --file apple_health_export.xml --export-id 2026-12-26

Env:
    AIRLIE_SERVE_URL — serve base URL (default http://127.0.0.1:8090)
    <token env>      — the per-person bearer (default AIRLIE_HEALTH_TOKEN)
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import httpx

DEFAULT_SERVE_URL = "http://127.0.0.1:8090"
DEFAULT_TOKEN_ENV = "AIRLIE_HEALTH_TOKEN"


def _valid_export_id(export_id: str) -> bool:
    return bool(export_id.strip()) and "/" not in export_id


def main(
    argv: list[str] | None = None,
    env: Mapping[str, str] | None = None,
    *,
    post: Callable[..., Any] = httpx.post,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--file", required=True, help="the Apple Health export file to ingest")
    parser.add_argument("--export-id", required=True, help="the key this export is stored under")
    parser.add_argument(
        "--serve-url", default=None, help="serve base URL (default: $AIRLIE_SERVE_URL or loopback:8090)"
    )
    parser.add_argument(
        "--token-env", default=DEFAULT_TOKEN_ENV, help="env var holding the per-person bearer"
    )
    args = parser.parse_args(argv)
    if env is None:
        env = {k: v for k, v in os.environ.items() if v}
    if not _valid_export_id(args.export_id):
        print("refusing: --export-id must be a single non-empty segment", file=sys.stderr)
        return 2
    token = (env.get(args.token_env) or "").strip()
    if not token:
        print(f"refusing: {args.token_env} is not set in the environment", file=sys.stderr)
        return 2
    path = Path(args.file).expanduser()
    try:
        body = path.read_bytes()
    except OSError as e:
        print(f"refusing: cannot read {path}: {e}", file=sys.stderr)
        return 2
    if not body:
        print(f"refusing: {path} is empty", file=sys.stderr)
        return 2
    base = (args.serve_url or env.get("AIRLIE_SERVE_URL") or DEFAULT_SERVE_URL).rstrip("/")
    response = post(
        f"{base}/v1/airlie/health/samples",
        params={"export_id": args.export_id},
        headers={"Authorization": f"Bearer {token}"},
        content=body,
        timeout=60.0,
    )
    if response.status_code != 201:
        print(
            f"[ingest] FAILED: serve answered {response.status_code}: {response.text[:300]}",
            file=sys.stderr,
        )
        return 1
    print(f"[ingest] {response.json()['key']} stored for {response.json()['owner']} ({len(body)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
