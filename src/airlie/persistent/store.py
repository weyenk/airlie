"""The persistent store: one Postgres database, identity by (channel, external id), memory per owner.

This is the piece that used to live in a separate qwen-telegram stack as one Postgres database per
person (`health_noah`, `health_ashley`) behind a Node bridge. Airlie owns it now, as rows in one
database: `identities` maps any interface's external id to an airlie owner, and `memory` keeps
each owner's opaque bytea payloads under a key — the same shape the old `memory` table had, minus
the chat id, which belongs to the interface that wrote it. Health samples and other Apple-shaped
rows stay out until an airlie ingest path asks for them; the store is a key/value seam, not a
health database.

The connection is injected behind a two-method protocol (the shape psycopg's `Connection.execute`
already has), so tests exercise the SQL against a fake without a live Postgres.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any, Protocol

from airlie.config.schema import PersistentSpec

DDL = (
    "create table if not exists identities ("
    "channel text not null, external_id text not null, owner text not null, "
    "created timestamptz not null default now(), "
    "primary key (channel, external_id))",
    "create table if not exists memory ("
    "owner text not null, key text not null, payload bytea not null, "
    "updated timestamptz not null default now(), "
    "primary key (owner, key))",
)


class PersistentError(RuntimeError):
    """Persistent layer misconfigured: enabled with no DSN anywhere to read it from."""


class Cursor(Protocol):
    def fetchone(self) -> tuple[Any, ...] | None: ...

    def fetchall(self) -> list[tuple[Any, ...]]: ...

    @property
    def rowcount(self) -> int: ...


class Connection(Protocol):
    """What the store needs from a database connection: execute and close (psycopg's shape)."""

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> Cursor: ...

    def close(self) -> None: ...


def dsn_from_config(spec: PersistentSpec, env: Mapping[str, str] | None = None) -> str:
    """The environment wins over the SecretStr in airlie.local.yaml; a missing one is a startup error."""
    if env is None:
        env = {k: v for k, v in os.environ.items() if v}
    from_env = (env.get(spec.dsn_env) or "").strip()
    if from_env:
        return from_env
    if spec.dsn is not None and (value := spec.dsn.get_secret_value().strip()):
        return value
    raise PersistentError(
        f"persistent.enabled needs a DSN: set {spec.dsn_env} or persistent.dsn in airlie.local.yaml"
    )


def open_persistent(spec: PersistentSpec, env: Mapping[str, str] | None = None) -> PersistentStore | None:
    """Open the store when `persistent.enabled`, else None — so callers never branch on config."""
    if not spec.enabled:
        return None
    return PersistentStore(dsn_from_config(spec, env))


class PersistentStore:
    """Identity + memory for every interface, keyed by airlie owner."""

    def __init__(
        self,
        dsn: str | None = None,
        *,
        connect: Callable[..., Connection] | None = None,
    ) -> None:
        if connect is not None:
            self._conn = connect()
        else:
            import psycopg

            if dsn is None:
                raise PersistentError("PersistentStore needs a DSN or an injected connect")
            # connect_timeout bounds the constructor: a DSN naming a blackholed host would
            # otherwise block for the OS TCP timeout (measured: 75 s) with nothing logged — a
            # hung adapter that looks up. Timestamps stay server-side (now() in the DDL and the
            # writes): one clock for every process that opens the store.
            self._conn = psycopg.connect(dsn, autocommit=True, connect_timeout=5)
        for statement in DDL:
            self._conn.execute(statement)

    def close(self) -> None:
        self._conn.close()

    # ---- identities: (channel, external_id) -> owner ----
    @staticmethod
    def _require(names: tuple[str, ...], *parts: str) -> None:
        if any(not part.strip() for part in parts):
            joined = f"{', '.join(names[:-1])} and {names[-1]}" if len(names) > 1 else names[0]
            raise ValueError(f"{joined} must all be non-empty")

    def resolve(self, channel: str, external_id: str) -> str | None:
        """The owner this interface id acts as, or None when it is not bound."""
        row = self._conn.execute(
            "select owner from identities where channel = %s and external_id = %s",
            (channel, external_id),
        ).fetchone()
        return None if row is None else str(row[0])

    def bind(self, channel: str, external_id: str, owner: str) -> None:
        """Bind (or rebind) an external id to an owner: a rebind is a fresh identity, not a merge."""
        self._require(("channel", "external_id", "owner"), channel, external_id, owner)
        self._conn.execute(
            "insert into identities (channel, external_id, owner) values (%s, %s, %s) "
            "on conflict (channel, external_id) do update set owner = excluded.owner",
            (channel, external_id, owner),
        )

    def unbind(self, channel: str, external_id: str) -> bool:
        """Drop a binding; True when a row was removed."""
        return (
            self._conn.execute(
                "delete from identities where channel = %s and external_id = %s",
                (channel, external_id),
            ).rowcount
            > 0
        )

    # ---- memory: opaque payloads per owner ----
    def put_memory(self, owner: str, key: str, payload: bytes) -> None:
        self._require(("owner", "key"), owner, key)
        self._conn.execute(
            "insert into memory (owner, key, payload) values (%s, %s, %s) "
            "on conflict (owner, key) do update set payload = excluded.payload, "
            "updated = now()",
            (owner, key, bytes(payload)),
        )

    def get_memory(self, owner: str, key: str) -> bytes | None:
        row = self._conn.execute(
            "select payload from memory where owner = %s and key = %s", (owner, key)
        ).fetchone()
        return None if row is None else bytes(row[0])

    def delete_memory(self, owner: str, key: str) -> bool:
        return (
            self._conn.execute("delete from memory where owner = %s and key = %s", (owner, key)).rowcount > 0
        )

    def memory_keys(self, owner: str) -> list[str]:
        rows = self._conn.execute("select key from memory where owner = %s order by key", (owner,)).fetchall()
        return [str(row[0]) for row in rows]
