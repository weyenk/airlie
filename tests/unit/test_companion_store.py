"""The companion store: identities and memory in one Postgres-shaped database.

No live Postgres here — the store takes its connection by injection, so a fake that answers the
store's own SQL proves binding, rebinding and per-owner isolation. A real server run is a
deploy concern (the companion container), not a unit one. What the fake cannot prove — that the
emitted SQL carries the conflict clauses and keys real Postgres needs — is pinned separately
below, and the real-server integration test stays owed until slice 2 ships (the handoff's Risks).
"""

from __future__ import annotations

import sys

import pytest
from pydantic import SecretStr

from airlie.companion.store import (
    NO_SEQ,
    TRUST,
    Actor,
    CompanionError,
    CompanionStore,
    RebindRefused,
    dsn_from_config,
    open_companion,
)
from airlie.config.schema import CompanionSpec


class FakeCursor:
    def __init__(self, rows: list[tuple] | None = None, rowcount: int = 0) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    def fetchone(self) -> tuple | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple]:
        return list(self._rows)


class FakeConnection:
    """Answers exactly the statements CompanionStore issues, from in-memory tables."""

    def __init__(self) -> None:
        self.identities: dict[tuple[str, str], str] = {}
        self.memory: dict[tuple[str, str], bytes] = {}
        self.knowledge: dict[str, dict[str, object]] = {}
        self.rebinds: list[dict[str, object]] = []
        self.statements: list[str] = []
        self.closed = False

    def execute(self, sql: str, params: tuple = ()) -> FakeCursor:
        self.statements.append(sql)
        if sql.startswith(("create table", "create extension", "create index")):
            return FakeCursor()
        if sql in ("begin", "commit", "rollback"):  # rebind's point+audit transaction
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
        if "select count(*) from memory" in sql:
            count = sum(1 for (owner, _) in self.memory if owner == params[0])
            return FakeCursor([(count,)])
        if sql.startswith("insert into identity_rebinds"):
            self.rebinds.append(
                dict(
                    zip(
                        ("channel", "external_id", "old_owner", "new_owner", "reason", "forced"),
                        params,
                        strict=True,
                    )
                )
            )
            return FakeCursor(rowcount=1)
        if sql.startswith("insert into knowledge"):
            row = dict(
                zip(
                    (
                        "id",
                        "owner",
                        "text",
                        "kind",
                        "source",
                        "trust",
                        "source_thread",
                        "source_seq",
                        "origin_chat",
                        "origin_thread",
                        "embedding",
                    ),
                    params,
                    strict=True,
                )
            )
            self.knowledge[str(row["id"])] = row
            return FakeCursor(rowcount=1)
        if sql.startswith("select id, text, kind, source, trust, coalesce"):
            # The fused search. The fake ranks by plain text overlap — it proves owner filtering
            # and the return shape, not Postgres's ranking (the real server proves that).
            owner, limit, query = params[1], params[-1], str(params[0]).lower()
            words = query.split()
            scored = []
            for row in self.knowledge.values():
                if row["owner"] != owner:
                    continue
                text = str(row["text"]).lower()
                score = float(query in text) + 0.5 * float(any(w in text for w in words))
                scored.append((row, score))
            scored.sort(key=lambda pair: (-pair[1], str(pair[0]["id"])))
            return FakeCursor(
                [(r["id"], r["text"], r["kind"], r["source"], r["trust"], s) for r, s in scored[:limit]]
            )
        if sql.startswith("select id, text, kind, source, trust from knowledge"):
            owner = str(params[0])
            kind = str(params[1]) if len(params) == 3 else ""
            limit = int(params[-1])
            rows = [r for r in reversed(list(self.knowledge.values())) if r["owner"] == owner]
            if kind:
                rows = [r for r in rows if r["kind"] == kind]
            return FakeCursor(
                [(r["id"], r["text"], r["kind"], r["source"], r["trust"]) for r in rows[:limit]]
            )
        if sql.startswith("delete from knowledge"):
            row = self.knowledge.get(str(params[1]))
            if row is not None and row["owner"] == params[0]:
                del self.knowledge[str(params[1])]
                return FakeCursor(rowcount=1)
            return FakeCursor(rowcount=0)
        if sql.startswith("select coalesce(max(source_seq)"):
            no_seq, owner, thread = params
            seqs = [
                int(r["source_seq"])
                for r in self.knowledge.values()
                if r["owner"] == owner and r["source_thread"] == thread
            ]
            return FakeCursor([(max(seqs) if seqs else int(no_seq),)])
        raise AssertionError(f"unexpected SQL: {sql}")

    def close(self) -> None:
        self.closed = True


def store() -> tuple[CompanionStore, FakeConnection]:
    conn = FakeConnection()
    return CompanionStore(connect=lambda: conn), conn


def test_init_creates_the_tables_and_their_extensions() -> None:
    _, conn = store()
    # identities, identity_rebinds (the F6 audit), memory, knowledge
    assert len([s for s in conn.statements if s.startswith("create table")]) == 4
    # The hybrid search's two extensions: pgvector for the vector column, pg_trgm for the trigram
    # index. Plain postgres:16 refuses the first — the loud failure a store without its schema
    # must have.
    assert any(s == "create extension if not exists vector" for s in conn.statements)
    assert any(s == "create extension if not exists pg_trgm" for s in conn.statements)


def test_resolve_is_none_until_bound_and_channels_stay_separate() -> None:
    s, _ = store()
    assert s.resolve("telegram", "123") is None
    s.bind("telegram", "123", "noah")
    assert s.resolve("telegram", "123") == "noah"
    # The same external id on another interface is a different identity.
    assert s.resolve("web", "123") is None


def test_unbind_drops_the_identity_wherever_it_points() -> None:
    """F6 made the move explicit (its own tests above); unbind still drops the identity — and a
    rebind then a fresh bind to yet another owner is the path an operator takes after a drop."""
    s, _ = store()
    s.bind("telegram", "123", "noah")
    s.rebind("telegram", "123", "ashley", reason="test")
    assert s.resolve("telegram", "123") == "ashley"
    assert s.unbind("telegram", "123") is True
    assert s.resolve("telegram", "123") is None
    assert s.unbind("telegram", "123") is False
    s.bind("telegram", "123", "noah")  # a dropped identity binds fresh again
    assert s.resolve("telegram", "123") == "noah"


def test_bind_refuses_empty_parts() -> None:
    s, _ = store()
    with pytest.raises(ValueError):
        s.bind("", "123", "noah")
    with pytest.raises(ValueError):
        s.put_memory(Actor("noah"), "", b"x")


def test_memory_roundtrip_is_per_owner_and_overwrites_by_key() -> None:
    s, _ = store()
    assert s.get_memory(Actor("noah"), "notes") is None
    s.put_memory(Actor("noah"), "notes", b"first")
    s.put_memory(Actor("noah"), "notes", b"second")
    s.put_memory(Actor("ashley"), "notes", b"hers")
    assert s.get_memory(Actor("noah"), "notes") == b"second"
    assert s.get_memory(Actor("ashley"), "notes") == b"hers"
    assert s.memory_keys(Actor("noah")) == ["notes"]


def test_delete_memory_reports_whether_a_row_existed() -> None:
    s, _ = store()
    s.put_memory(Actor("noah"), "k", b"v")
    assert s.delete_memory(Actor("noah"), "k") is True
    assert s.get_memory(Actor("noah"), "k") is None
    assert s.delete_memory(Actor("noah"), "k") is False


def test_dsn_prefers_the_environment_and_needs_one_when_enabled() -> None:
    assert (
        dsn_from_config(CompanionSpec(enabled=True, dsn_env="X"), {"X": "postgres://db"}) == "postgres://db"
    )
    with pytest.raises(CompanionError):
        dsn_from_config(CompanionSpec(enabled=True, dsn_env="X"), {})
    assert open_companion(CompanionSpec(enabled=False), {}) is None


def test_the_dsn_secretstr_fallback_and_its_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    """An operator may set the DSN either way — the stack Env entry or a SecretStr in
    airlie.local.yaml — and the environment wins over the file (the direction README.dev.md
    states). Every branch is a mutant the env-only test would otherwise let through."""
    spec = CompanionSpec(enabled=True, dsn=SecretStr("postgres://local"), dsn_env="X")
    assert dsn_from_config(spec, {"X": "postgres://env"}) == "postgres://env"
    assert dsn_from_config(spec, {}) == "postgres://local"
    # env=None reads os.environ — the path open_companion takes when a caller passes no mapping.
    monkeypatch.setenv("X", "postgres://os-env")
    assert dsn_from_config(spec) == "postgres://os-env"
    # Enabled with no DSN anywhere is a startup error, not a silent None from open_companion.
    with pytest.raises(CompanionError):
        open_companion(CompanionSpec(enabled=True, dsn_env="X"), {})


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
    CompanionStore(dsn="postgresql://db:5432/airlie")

    assert calls["dsn"] == "postgresql://db:5432/airlie"
    assert calls["kwargs"] == {"autocommit": True, "connect_timeout": 5}


def test_validation_names_the_fields_of_the_call_that_violated() -> None:
    """One shared check, two write paths: a put_memory violation must not be reported as the
    identities fields, or the developer is sent to bind/resolve instead of the call site."""
    s, _ = store()
    with pytest.raises(ValueError) as exc:
        s.put_memory(Actor("noah"), "", b"x")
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
    s.put_memory(Actor("noah"), "k", b"v")
    joined = "\n".join(conn.statements)

    assert "primary key (channel, external_id)" in joined
    assert "primary key (owner, key)" in joined
    assert "on conflict (channel, external_id) do update set owner = excluded.owner" in joined
    assert "on conflict (owner, key) do update set payload = excluded.payload, updated = now()" in joined


def test_actor_refuses_an_empty_owner() -> None:
    with pytest.raises(ValueError):
        Actor("   ")


def test_every_owner_scoped_statement_filters_on_owner() -> None:
    """F3: owner isolation is a statement-level invariant, not caller discipline. Every statement
    that reads or writes an owner-scoped table names an owner; a forgotten `owner = %s` would
    return one person's rows to another and look like a normal answer. DDL and indexes define the
    tables, so they sit outside the guard; this covers `knowledge` too, before the table exists."""
    s, conn = store()
    actor = Actor("noah")
    s.put_memory(actor, "k", b"v")
    s.get_memory(actor, "k")
    s.memory_keys(actor)
    s.delete_memory(actor, "k")
    for sql in conn.statements:
        if sql.startswith("create"):
            continue
        if "memory" in sql or "knowledge" in sql:
            assert "owner" in sql, sql
            if not sql.lstrip().startswith("insert"):
                assert "owner = %s" in sql, sql


def test_knowledge_is_per_owner_and_trust_comes_from_the_source() -> None:
    """F4: the trust level is derived from the source in the store, never taken from a caller —
    a digest row cannot arrive wearing a user-stated level, and a vector of the wrong width is
    refused rather than stored and ranked as noise."""
    conn = FakeConnection()
    s = CompanionStore(connect=lambda: conn, dims=3)
    noah, ashley = Actor("noah"), Actor("ashley")
    kid = s.add_knowledge(noah, "Noah is vegetarian", "fact", "user-stated", vector=[0.1, 0.2, 0.3])
    s.add_knowledge(ashley, "Ashley swims mornings", "fact", "user-stated", vector=[0.4, 0.5, 0.6])
    assert conn.knowledge[kid]["trust"] == TRUST["user-stated"]
    with pytest.raises(CompanionError):
        s.add_knowledge(noah, "too wide", "fact", "digest", vector=[0.1, 0.2])
    with pytest.raises(ValueError):
        s.add_knowledge(noah, "invented source", "fact", "the-model-decided")
    hits = s.search(noah, "vegetarian")
    assert [h.text for h in hits] == ["Noah is vegetarian"]  # Ashley's row never surfaces
    assert hits[0].source == "user-stated" and hits[0].trust == TRUST["user-stated"]


def test_search_with_a_vector_carries_the_cosine_branch_and_the_owner_predicate() -> None:
    conn = FakeConnection()
    s = CompanionStore(connect=lambda: conn, dims=3)
    s.add_knowledge(Actor("noah"), "prefers the morning swim", "preference", "user-stated")
    hits = s.search(Actor("noah"), "swim", k=3, vector=[0.1, 0.2, 0.3])
    assert [h.text for h in hits] == ["prefers the morning swim"]
    sql = conn.statements[-1]
    assert "embedding <=> " in sql  # the vector branch ran
    assert "owner = %s" in sql
    with pytest.raises(CompanionError):
        s.search(Actor("noah"), "swim", vector=[0.1, 0.2])


def test_knowledge_through_is_the_thread_watermark() -> None:
    """The watermark is max(source_seq) per thread — no extra state table (decision 2). A row
    that covers no thread (an explicit remember) never lifts it."""
    s, _ = store()
    actor = Actor("noah")
    assert s.knowledge_through(actor, "thread-1") == NO_SEQ
    s.add_knowledge(actor, "first", "fact", "digest", source_thread="thread-1", source_seq=0)
    s.add_knowledge(actor, "explicit", "note", "user-stated")
    assert s.knowledge_through(actor, "thread-1") == 0
    s.add_knowledge(actor, "second", "fact", "digest", source_thread="thread-1", source_seq=4)
    assert s.knowledge_through(actor, "thread-1") == 4
    assert s.knowledge_through(actor, "thread-2") == NO_SEQ


def test_list_and_delete_knowledge() -> None:
    s, _ = store()
    actor = Actor("noah")
    a = s.add_knowledge(actor, "first", "fact", "digest")
    s.add_knowledge(actor, "second", "fact", "digest")
    s.add_knowledge(actor, "a note", "note", "user-stated")
    assert [h.text for h in s.list_knowledge(actor)] == ["a note", "second", "first"]
    assert [h.text for h in s.list_knowledge(actor, kind="fact")] == ["second", "first"]
    assert s.delete_knowledge(actor, a) is True
    assert s.delete_knowledge(actor, a) is False
    assert s.delete_knowledge(Actor("ashley"), a) is False  # another owner cannot delete it


def test_the_knowledge_sql_carries_what_real_postgres_needs() -> None:
    """The fake ranks by text overlap; real Postgres ranks by ts_rank, similarity and cosine
    fused as reciprocal-rank sums. These are the clauses the fake cannot vouch for."""
    s, conn = store()
    actor = Actor("noah")
    s.add_knowledge(actor, "text", "fact", "digest", source_thread="t", source_seq=1)
    s.search(actor, "query", k=3)
    joined = "\n".join(conn.statements)
    assert "tsv tsvector generated always as (to_tsvector('english', text)) stored" in joined
    assert "websearch_to_tsquery('english', %s)" in joined
    # The trigram operator travels escaped: psycopg's client-side binding raises on a bare `% `
    # in a parameterised query and unescapes `%%` before the statement goes out.
    assert "similarity(text, %s)" in joined and "text %% %s" in joined
    assert "sum(weight / (rank + 60.0))" in joined
    assert "gin (text gin_trgm_ops)" in joined
    assert "hnsw (embedding vector_cosine_ops)" in joined


def test_bind_refuses_to_re_point_an_identity_silently() -> None:
    """F6: bind is a first bind. An identity that already belongs to someone else is a rebind —
    refused here, never silent."""
    s, _ = store()
    s.bind("telegram", "111", "noah")
    s.bind("telegram", "111", "noah")  # a same-owner bind is the harmless upsert it always was
    with pytest.raises(RebindRefused):
        s.bind("telegram", "111", "ashley")
    assert s.resolve("telegram", "111") == "noah"  # still the first owner


def test_rebind_moves_an_identity_and_writes_the_audit_row() -> None:
    s, conn = store()
    s.bind("telegram", "111", "noah")
    s.rebind("telegram", "111", "ashley", reason="account handed over")
    assert s.resolve("telegram", "111") == "ashley"
    assert conn.rebinds == [
        {
            "channel": "telegram",
            "external_id": "111",
            "old_owner": "noah",
            "new_owner": "ashley",
            "reason": "account handed over",
            "forced": False,
        }
    ]


def test_rebind_refuses_while_the_old_owner_has_memory_unless_forced() -> None:
    """The move would strand the old owner's memory under an identity that no longer resolves to
    them — overriding that is an operator's decision, and a recorded one."""
    s, conn = store()
    s.bind("telegram", "111", "noah")
    s.put_memory(Actor("noah"), "health:34", b"export")
    with pytest.raises(RebindRefused, match="memory rows"):
        s.rebind("telegram", "111", "ashley", reason="guessing")
    assert s.resolve("telegram", "111") == "noah"  # refused: nothing moved
    s.rebind("telegram", "111", "ashley", reason="operator decided", forced=True)
    assert s.resolve("telegram", "111") == "ashley"
    assert conn.rebinds[0]["forced"] is True


def test_rebind_of_an_unbound_identity_is_refused_and_a_no_op_writes_no_row() -> None:
    s, conn = store()
    with pytest.raises(RebindRefused):
        s.rebind("telegram", "999", "noah", reason="nothing to move")
    s.bind("telegram", "111", "noah")
    s.rebind("telegram", "111", "noah", reason="same owner")
    assert conn.rebinds == []  # not a move: no audit row
