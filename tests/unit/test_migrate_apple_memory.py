"""scripts/migrate_apple_memory.py: the old per-person `memory` rows into the companion store.

Fake connections on both sides, the same injected-connection pattern as
tests/unit/test_companion_store.py: no Postgres, but the SQL each side issues is the real one.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "migrate_apple_memory.py"
spec = importlib.util.spec_from_file_location("migrate_apple_memory", SCRIPT)
assert spec and spec.loader
mp = importlib.util.module_from_spec(spec)
sys.modules["migrate_apple_memory"] = mp  # dataclasses resolve the module through sys.modules
spec.loader.exec_module(mp)

from airlie.companion.store import Actor, CompanionStore  # noqa: E402


class FakeCursor:
    def __init__(self, rows: list[tuple] | None = None, rowcount: int = 0) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    def fetchone(self) -> tuple | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple]:
        return list(self._rows)


class SourceConn:
    """The old `memory` table, from a fixed row list; read-only or it fails the test."""

    def __init__(self, rows: list[tuple]) -> None:
        self.rows = rows
        self.closed = False

    def execute(self, sql: str, params: tuple = ()) -> FakeCursor:
        assert sql == mp.SOURCE_QUERY, f"source must only be read, got: {sql}"
        return FakeCursor(list(self.rows))

    def close(self) -> None:
        self.closed = True


class DestConn:
    """Answers the statements CompanionStore issues for memory writes/reads."""

    def __init__(self) -> None:
        self.memory: dict[tuple[str, str], bytes] = {}
        self.closed = False

    def execute(self, sql: str, params: tuple = ()) -> FakeCursor:
        if sql.startswith(("create table", "create extension", "create index")):
            return FakeCursor()  # the store's DDL, extensions and indexes included
        if "insert into memory" in sql:
            self.memory[(params[0], params[1])] = bytes(params[2])
            return FakeCursor(rowcount=1)
        if "select payload from memory" in sql:
            payload = self.memory.get((params[0], params[1]))
            return FakeCursor([(payload,)] if payload is not None else [])
        raise AssertionError(f"unexpected SQL: {sql}")

    def close(self) -> None:
        self.closed = True


def dest_store() -> tuple[CompanionStore, DestConn]:
    conn = DestConn()
    return CompanionStore(connect=lambda: conn), conn


def test_envelope_round_trips_binary_payload_and_chat_id() -> None:
    payload = b"\x00\xffnot json\x01"
    encoded = mp.encode_envelope(42, payload)
    assert mp.decode_envelope(encoded) == ("42", payload)
    assert mp.decode_envelope(mp.encode_envelope("chat-9", b"")) == ("chat-9", b"")
    with pytest.raises(ValueError):
        mp.decode_envelope(b"plain bytes, not an envelope")


def test_destination_key_comes_from_the_row_id() -> None:
    assert mp.destination_key(7) == "apple:7"
    assert mp.destination_key("x-1") == "apple:x-1"


def test_migrate_and_verify_keeps_every_row_lossless() -> None:
    store, conn = dest_store()
    source = SourceConn([(1, 111, b"first"), (2, "222", b"\x00\x01binary")])
    reports = mp.migrate_all([(mp.Source("u-1", "NOAH_DSN"), "dsn")], store, connect=lambda dsn: source)
    assert [(r.owner, r.read, r.written, r.verified, r.problems) for r in reports] == [("u-1", 2, 2, 2, [])]
    assert set(conn.memory) == {("u-1", "apple:1"), ("u-1", "apple:2")}
    assert mp.decode_envelope(conn.memory[("u-1", "apple:2")]) == ("222", b"\x00\x01binary")
    assert source.closed


def test_empty_source_is_a_verified_zero() -> None:
    store, _ = dest_store()
    reports = mp.migrate_all(
        [(mp.Source("u-2", "ASHLEY_DSN"), "dsn")], store, connect=lambda dsn: SourceConn([])
    )
    assert [(r.read, r.written, r.verified, r.problems) for r in reports] == [(0, 0, 0, [])]


def test_verify_catches_a_destination_that_lost_a_row() -> None:
    rows = [(1, 111, b"payload")]
    store, conn = dest_store()
    store.put_memory(Actor("u-1"), "apple:1", mp.encode_envelope(111, b"tampered"))
    assert mp.verify_source(rows, store, "u-1")
    assert mp.verify_source(rows, store, "u-1")[0].startswith("u-1 apple:1:")
    assert conn.memory[("u-1", "apple:1")] == mp.encode_envelope(111, b"tampered")


def test_parse_sources_refuses_bad_pairs_and_duplicates() -> None:
    assert mp.parse_sources(["u-1:NOAH_DSN", "u-2:ASHLEY_DSN"]) == [
        mp.Source("u-1", "NOAH_DSN"),
        mp.Source("u-2", "ASHLEY_DSN"),
    ]
    for bad in (["nocolon"], ["u-1:"], [":ENV"], [], ["u-1:ENV", "u-1:OTHER"]):
        with pytest.raises(ValueError):
            mp.parse_sources(bad)


def test_main_refuses_a_missing_destination_before_writing(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []

    def connect(dsn: str):
        opened.append(dsn)
        return SourceConn([(1, 111, b"x")])

    monkeypatch.setattr(mp, "_open_source", connect)
    assert mp.main(["--source", "u-1:NOAH_DSN"], env={"NOAH_DSN": "dsn"}) == 2
    assert opened == []


def test_main_dry_run_counts_without_opening_the_destination(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mp, "_open_source", lambda dsn: SourceConn([(1, 111, b"x"), (2, 111, b"y")]))
    assert mp.main(["--dry-run", "--source", "u-1:NOAH_DSN"], env={"NOAH_DSN": "dsn"}) == 0


def test_main_migrates_and_verifies_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    store, _ = dest_store()
    monkeypatch.setattr(mp, "CompanionStore", lambda dsn: store)
    monkeypatch.setattr(mp, "_open_source", lambda dsn: SourceConn([(1, 111, b"payload")]))
    env = {"AIRLIE_COMPANION_DSN": "dest", "NOAH_DSN": "src"}
    assert mp.main(["--source", "u-1:NOAH_DSN"], env=env) == 0
    assert mp.decode_envelope(store.get_memory(Actor("u-1"), "apple:1")) == ("111", b"payload")
