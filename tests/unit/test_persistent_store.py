"""The persistent store: identities and memory in one Postgres-shaped database.

No live Postgres here — the store takes its connection by injection, so a fake that answers the
store's own SQL proves binding, rebinding and per-owner isolation. A real server run is a
deploy concern (the persistent container), not a unit one. What the fake cannot prove — that the
emitted SQL carries the conflict clauses and keys real Postgres needs — is pinned separately
below, and the real-server integration test stays owed until slice 2 ships (the handoff's Risks).
"""

from __future__ import annotations

import sys

import pytest
from pydantic import SecretStr

from airlie.config.schema import PersistentSpec
from airlie.persistent.store import (
    PersistentError,
    PersistentStore,
    dsn_from_config,
    open_persistent,
)


class FakeCursor:
    def __init__(self, rows: list[tuple] | None = None, rowcount: int = 0) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    def fetchone(self) -> tuple | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple]:
        return list(self._rows)


class FakeConnection:
    """Answers exactly the statements PersistentStore issues, from in-memory tables."""

    def __init__(self) -> None:
        self.identities: dict[tuple[str, str], str] = {}
        self.memory: dict[tuple[str, str], bytes] = {}
        self.statements: list[str] = []
        self.closed = False

    def execute(self, sql: str, params: tuple = ()) -> FakeCursor:
        self.statements.append(sql)
        if sql.startswith("create table"):
            return FakeCursor()
        if "from identities where channel" in sql and sql.startswith("select"):
            owner = self.identities.get((params[0], params[1]))
            return FakeCursor([(owner,)] if owner is not None else [])
        if "insert into identities" in sql:
            self.identities[(params[0], params[1])] = params[2]
            return FakeCursor(rowcount=1)
        if "delete from identities" in sql:
            return FakeCursor(rowcount=int(self.identities.pop((params[0], params[1]), None) is not None))
        if "select payload from memory" in sql:
            payload = self.memory.get((params[0], params[1]))
            return FakeCursor([(payload,)] if payload is not None else [])
        if "insert into memory" in sql:
            self.memory[(params[0], params[1])] = bytes(params[2])
            return FakeCursor(rowcount=1)
        if "delete from memory" in sql:
            return FakeCursor(rowcount=int(self.memory.pop((params[0], params[1]), None) is not None))
        if "select key from memory" in sql:
            keys = sorted(k for (owner, k) in self.memory if owner == params[0])
            return FakeCursor([(key,) for key in keys])
        raise AssertionError(f"unexpected SQL: {sql}")

    def close(self) -> None:
        self.closed = True


def store() -> tuple[PersistentStore, FakeConnection]:
    conn = FakeConnection()
    return PersistentStore(connect=lambda: conn), conn


def test_init_creates_both_tables() -> None:
    _, conn = store()
    assert len([s for s in conn.statements if s.startswith("create table")]) == 2


def test_resolve_is_none_until_bound_and_channels_stay_separate() -> None:
    s, _ = store()
    assert s.resolve("telegram", "123") is None
    s.bind("telegram", "123", "noah")
    assert s.resolve("telegram", "123") == "noah"
    # The same external id on another interface is a different identity.
    assert s.resolve("web", "123") is None


def test_rebind_is_a_fresh_identity_and_unbind_drops_it() -> None:
    s, _ = store()
    s.bind("telegram", "123", "noah")
    s.bind("telegram", "123", "ashley")
    assert s.resolve("telegram", "123") == "ashley"
    assert s.unbind("telegram", "123") is True
    assert s.resolve("telegram", "123") is None
    assert s.unbind("telegram", "123") is False


def test_bind_refuses_empty_parts() -> None:
    s, _ = store()
    with pytest.raises(ValueError):
        s.bind("", "123", "noah")
    with pytest.raises(ValueError):
        s.put_memory("noah", "", b"x")


def test_memory_roundtrip_is_per_owner_and_overwrites_by_key() -> None:
    s, _ = store()
    assert s.get_memory("noah", "notes") is None
    s.put_memory("noah", "notes", b"first")
    s.put_memory("noah", "notes", b"second")
    s.put_memory("ashley", "notes", b"hers")
    assert s.get_memory("noah", "notes") == b"second"
    assert s.get_memory("ashley", "notes") == b"hers"
    assert s.memory_keys("noah") == ["notes"]


def test_delete_memory_reports_whether_a_row_existed() -> None:
    s, _ = store()
    s.put_memory("noah", "k", b"v")
    assert s.delete_memory("noah", "k") is True
    assert s.get_memory("noah", "k") is None
    assert s.delete_memory("noah", "k") is False


def test_dsn_prefers_the_environment_and_needs_one_when_enabled() -> None:
    assert (
        dsn_from_config(PersistentSpec(enabled=True, dsn_env="X"), {"X": "postgres://db"}) == "postgres://db"
    )
    with pytest.raises(PersistentError):
        dsn_from_config(PersistentSpec(enabled=True, dsn_env="X"), {})
    assert open_persistent(PersistentSpec(enabled=False), {}) is None


def test_the_dsn_secretstr_fallback_and_its_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    """An operator may set the DSN either way — the stack Env entry or a SecretStr in
    airlie.local.yaml — and the environment wins over the file (the direction README.dev.md
    states). Every branch is a mutant the env-only test would otherwise let through."""
    spec = PersistentSpec(enabled=True, dsn=SecretStr("postgres://local"), dsn_env="X")
    assert dsn_from_config(spec, {"X": "postgres://env"}) == "postgres://env"
    assert dsn_from_config(spec, {}) == "postgres://local"
    # env=None reads os.environ — the path open_persistent takes when a caller passes no mapping.
    monkeypatch.setenv("X", "postgres://os-env")
    assert dsn_from_config(spec) == "postgres://os-env"
    # Enabled with no DSN anywhere is a startup error, not a silent None from open_persistent.
    with pytest.raises(PersistentError):
        open_persistent(PersistentSpec(enabled=True, dsn_env="X"), {})


def test_a_connect_timeout_keeps_a_blackholed_dsn_from_hanging_the_constructor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """psycopg is imported lazily inside __init__, so a sys.modules stub is the whole seam. The
    assertion is that the DSN goes out bounded: an unreachable host must fail in seconds, not at
    the OS TCP timeout (measured: 75 s), which reads as a hung adapter that is 'up'."""
    calls: dict[str, object] = {}

    class FakeConn:
        def execute(self, sql: str, params: tuple = ()) -> FakeCursor:
            return FakeCursor()

        def close(self) -> None:
            pass

    class FakePsycopg:
        @staticmethod
        def connect(dsn: str, **kwargs: object) -> FakeConn:
            calls["dsn"], calls["kwargs"] = dsn, kwargs
            return FakeConn()

    monkeypatch.setitem(sys.modules, "psycopg", FakePsycopg)
    PersistentStore(dsn="postgresql://db:5432/airlie")

    assert calls["dsn"] == "postgresql://db:5432/airlie"
    assert calls["kwargs"] == {"autocommit": True, "connect_timeout": 5}


def test_validation_names_the_fields_of_the_call_that_violated() -> None:
    """One shared check, two write paths: a put_memory violation must not be reported as the
    identities fields, or the developer is sent to bind/resolve instead of the call site."""
    s, _ = store()
    with pytest.raises(ValueError) as exc:
        s.put_memory("noah", "", b"x")
    assert "owner and key" in str(exc.value)
    with pytest.raises(ValueError) as exc:
        s.bind("", "123", "noah")
    assert "channel, external_id and owner" in str(exc.value)


def test_the_emitted_sql_carries_what_real_postgres_needs() -> None:
    """The fake implements storage semantics itself, so dropping bind's conflict clause, the
    primary keys, or `updated = now()` would keep this suite green while real Postgres raises a
    unique violation on rebind, crashes on the second put, or rolls back every write at close.
    The real-server test that settles this is owed before slice 2 ships (the handoff's Risks)."""
    s, conn = store()
    s.bind("telegram", "123", "noah")
    s.put_memory("noah", "k", b"v")
    joined = "\n".join(conn.statements)

    assert "primary key (channel, external_id)" in joined
    assert "primary key (owner, key)" in joined
    assert "on conflict (channel, external_id) do update set owner = excluded.owner" in joined
    assert "on conflict (owner, key) do update set payload = excluded.payload, updated = now()" in joined
