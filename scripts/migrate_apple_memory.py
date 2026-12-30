#!/usr/bin/env python3
"""Migrate the old qwen-telegram `memory` rows into airlie's companion store (slice 2b).

One-off, operator-run, never part of the shipped wheel. The old `apple-db` held one Postgres
database per person (`health_noah`, `health_ashley`), each with `memory(id, chat_id, payload
bytea)`. The new store is one database keyed by airlie owner, so each source database is mapped
to an owner explicitly on the command line — this script never guesses which airlie user a
database belongs to, and it reads only the `memory` table: `health_samples` and the rest of
`apple-db` stay untouched until slice 3 decides their shape.

Each row lands under key `apple:<id>` for its owner. The destination payload is a JSON envelope
`{"chat_id": ..., "payload_b64": ...}`: the original bytea goes in base64, byte-for-byte, and the
old `chat_id` rides inside the envelope, so nothing the old row carried is dropped. Re-running is
safe: `put_memory` upserts and the envelope is deterministic, so a second run rewrites the same
bytes. After writing, every source row is read back and decoded: the run only passes when each
destination payload decodes to exactly the source `chat_id` and payload, and the counts match.

Usage (run on the NAS, or from anywhere that can reach both databases):
    AIRLIE_COMPANION_DSN=postgresql://airlie:<pw>@companion:5432/airlie_companion \
    APPLE_NOAH_DSN=postgresql://...@127.0.0.1:5433/health_noah \
    APPLE_ASHLEY_DSN=postgresql://...@127.0.0.1:5433/health_ashley \
    python scripts/migrate_apple_memory.py \
        --source <noah airlie user id>:APPLE_NOAH_DSN \
        --source <ashley airlie user id>:APPLE_ASHLEY_DSN

Env:
    AIRLIE_COMPANION_DSN — the destination store (same variable serve uses; never in git)
    Per-source DSNs are named by each --source's `<owner>:<ENV_NAME>` pair, likewise stack Env only.
Flags:
    --dry-run — read the sources and report row counts only; opens no destination, writes nothing.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from airlie.companion.store import Actor, CompanionStore, Connection

DESTINATION_ENV = "AIRLIE_COMPANION_DSN"
SOURCE_QUERY = "select id, chat_id, payload from memory order by id"


def destination_key(row_id: Any) -> str:
    """The new-store key for an old row: derived from its id, never invented per row."""
    return f"apple:{row_id}"


def encode_envelope(chat_id: Any, payload: bytes) -> bytes:
    """One old row as a new-store payload: the payload byte-for-byte (base64) plus its chat_id."""
    return json.dumps(
        {"chat_id": str(chat_id), "payload_b64": base64.b64encode(bytes(payload)).decode()},
        sort_keys=True,
    ).encode()


def decode_envelope(payload: bytes) -> tuple[str, bytes]:
    """The inverse of `encode_envelope`, used only to verify a migration wrote what it read."""
    try:
        decoded = json.loads(payload)
        return str(decoded["chat_id"]), base64.b64decode(decoded["payload_b64"], validate=True)
    except (ValueError, KeyError, TypeError, binascii.Error) as e:
        raise ValueError(f"not a migrate_apple_memory envelope: {e}") from e


@dataclass(frozen=True)
class Source:
    """One old database and the airlie owner its rows belong to."""

    owner: str
    dsn_env: str


@dataclass
class SourceReport:
    owner: str
    read: int = 0
    written: int = 0
    verified: int = 0
    problems: list[str] = field(default_factory=list)


def parse_sources(values: list[str]) -> list[Source]:
    """`<owner>:<ENV_NAME>` pairs; a bad pair is refused before any database is opened."""
    sources: list[Source] = []
    seen: set[str] = set()
    for value in values:
        owner, sep, env_name = value.partition(":")
        if not sep or not owner.strip() or not env_name.strip():
            raise ValueError(f"--source must be <owner>:<ENV_NAME>, got {value!r}")
        if owner in seen:
            raise ValueError(f"--source names owner {owner!r} twice")
        seen.add(owner)
        sources.append(Source(owner=owner, dsn_env=env_name))
    if not sources:
        raise ValueError("at least one --source is required")
    return sources


def read_rows(conn: Connection) -> list[tuple[Any, Any, bytes]]:
    return [(row[0], row[1], bytes(row[2])) for row in conn.execute(SOURCE_QUERY).fetchall()]


def migrate_source(
    conn: Connection, store: CompanionStore, owner: str
) -> tuple[list[tuple[Any, Any, bytes]], int]:
    """Write every `memory` row of one source database into the store for `owner`."""
    rows = read_rows(conn)
    for row_id, chat_id, payload in rows:
        store.put_memory(Actor(owner), destination_key(row_id), encode_envelope(chat_id, payload))
    return rows, len(rows)


def verify_source(rows: list[tuple[Any, Any, bytes]], store: CompanionStore, owner: str) -> list[str]:
    """Read each migrated row back and compare it with the source: problems, empty when all match."""
    problems: list[str] = []
    for row_id, chat_id, payload in rows:
        stored = store.get_memory(Actor(owner), destination_key(row_id))
        if stored is None:
            problems.append(f"{owner} apple:{row_id}: missing in destination")
            continue
        try:
            got_chat_id, got_payload = decode_envelope(stored)
        except ValueError as e:
            problems.append(f"{owner} apple:{row_id}: {e}")
            continue
        if got_chat_id != str(chat_id) or got_payload != bytes(payload):
            problems.append(f"{owner} apple:{row_id}: destination does not match source")
    return problems


def migrate_all(
    sources: list[tuple[Source, str]],
    store: CompanionStore,
    *,
    connect: Callable[[str], Connection],
) -> list[SourceReport]:
    """Migrate and verify every source; a failed source reports its problems and the rest still run."""
    reports: list[SourceReport] = []
    for source, dsn in sources:
        report = SourceReport(owner=source.owner)
        try:
            conn = connect(dsn)
        except Exception as e:
            report.problems.append(f"could not open source: {e}")
            reports.append(report)
            continue
        try:
            rows, written = migrate_source(conn, store, source.owner)
            report.read, report.written = len(rows), written
            report.problems = verify_source(rows, store, source.owner)
            report.verified = len(rows) - len(report.problems)
        except Exception as e:
            report.problems.append(f"migration failed: {e}")
        finally:
            conn.close()
        reports.append(report)
    return reports


def _open_source(dsn: str) -> Connection:
    import psycopg

    # Read-only by construction: migrate_source only ever issues SOURCE_QUERY.
    return psycopg.connect(dsn, autocommit=True)


def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--source",
        action="append",
        default=[],
        metavar="<owner>:<ENV_NAME>",
        help="an old database and its airlie owner; repeat for each person",
    )
    parser.add_argument("--dry-run", action="store_true", help="count source rows only; write nothing")
    args = parser.parse_args(argv)
    if env is None:
        env = {k: v for k, v in os.environ.items() if v}
    try:
        sources = parse_sources(args.source)
    except ValueError as e:
        print(f"refusing: {e}", file=sys.stderr)
        return 2
    resolved: list[tuple[Source, str]] = []
    for source in sources:
        dsn = (env.get(source.dsn_env) or "").strip()
        if not dsn:
            print(f"refusing: {source.dsn_env} is not set in the environment", file=sys.stderr)
            return 2
        resolved.append((source, dsn))

    if args.dry_run:
        for source, dsn in resolved:
            try:
                conn = _open_source(dsn)
            except Exception as e:
                print(f"[migrate] {source.owner}: could not open source: {e}", file=sys.stderr)
                return 1
            try:
                print(f"[migrate] dry-run {source.owner}: {len(read_rows(conn))} memory row(s)")
            finally:
                conn.close()
        return 0

    destination = (env.get(DESTINATION_ENV) or "").strip()
    if not destination:
        print(f"refusing: {DESTINATION_ENV} is not set in the environment", file=sys.stderr)
        return 2
    store = CompanionStore(destination)
    try:
        reports = migrate_all(resolved, store, connect=_open_source)
    finally:
        store.close()
    failed = False
    for report in reports:
        if report.problems:
            failed = True
            print(
                f"[migrate] {report.owner}: read {report.read}, verified {report.verified} "
                f"— FAILED: {'; '.join(report.problems)}",
                file=sys.stderr,
            )
        else:
            print(
                f"[migrate] {report.owner}: read {report.read}, written {report.written}, "
                f"verified {report.verified}"
            )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
