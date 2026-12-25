"""The persistent store: identities and memory in one Postgres-shaped database.

No live Postgres here — the store takes its connection by injection, so a fake that answers the
store's own SQL proves binding, rebinding and per-owner isolation. A real server run is a
deploy concern (the persistent container), not a unit one.
"""

from __future__ import annotations

import pytest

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
