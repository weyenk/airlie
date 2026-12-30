"""The companion store: one Postgres database, identity by (channel, external id), memory per owner.

This is the piece that used to live in a separate qwen-telegram stack as one Postgres database per
person (`health_noah`, `health_ashley`) behind a Node bridge. Airlie owns it now, as rows in one
database: `identities` maps any interface's external id to an airlie owner, `memory` keeps
each owner's opaque bytea payloads under a key — the same shape the old `memory` table had, minus
the chat id, which belongs to the interface that wrote it — and `knowledge` holds the durable
per-owner facts the digest and the `remember` tool write, searched by full text, trigram and
vector. Health samples and other Apple-shaped rows stay out until an airlie ingest path asks for
them; the store is a key/value and knowledge seam, not a health database.

The connection is injected behind a two-method protocol (the shape psycopg's `Connection.execute`
already has), so tests exercise the SQL against a fake without a live Postgres.

Concurrency and isolation (F2/F3, security review 2026-12-28): one psycopg connection is shared by
every caller and guarded by a lock, because psycopg connections are not thread-safe and callers
reach the store from many threads (`asyncio.to_thread` around every call, a background digest
writing per-thread). Postgres row-level security is deliberately not used: RLS needs a per-session
owner setting, and one shared session cannot carry it. Isolation is instead enforced by shape —
every owner-scoped method takes an `Actor`, never a bare owner string, every owner-scoped statement
filters on the actor's owner (a unit test pins that), and the `recall`/`remember` tool boundary
accepts no owner argument at all: the server builds the Actor from the authenticated principal, so
a model cannot name another person's owner. RLS belongs to the sharing follow-up (grants and
access-log layers), which needs a per-checkout pool to carry the session state.
"""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from airlie.config.schema import CompanionSpec

DDL = (
    "create table if not exists identities ("
    "channel text not null, external_id text not null, owner text not null, "
    "created timestamptz not null default now(), "
    "primary key (channel, external_id))",
    # The rebind audit (F6): every explicit identity move, append-only — no update or delete path
    # in code, ever. `forced` marks the moves an operator made past the memory-rows refusal.
    "create table if not exists identity_rebinds ("
    "channel text not null, external_id text not null, "
    "old_owner text not null, new_owner text not null, "
    "reason text not null, forced boolean not null, "
    "at timestamptz not null default now())",
    "create table if not exists memory ("
    "owner text not null, key text not null, payload bytea not null, "
    "updated timestamptz not null default now(), "
    "primary key (owner, key))",
    # pgvector and pg_trgm: the hybrid search's two indexes. `create extension if not exists`
    # needs the pgvector image (pgvector/pgvector:pg16) — plain postgres:16 refuses it, which is
    # the loud, correct failure: a store that cannot build its schema must not run.
    "create extension if not exists vector",
    "create extension if not exists pg_trgm",
    # The knowledge point: one durable fact per owner, the unit digest and remember both write.
    # `text` is canonical — stored beside every index so a future ranker change never re-derives
    # it. `source` + `trust` are F4's provenance ladder: trust is derived here from the source,
    # never taken from a caller, so a digest row can never render as user-stated.
    # `source_thread` + `source_seq` are the digest watermark (max(source_seq) per thread — no
    # extra state table); NO_SEQ marks a row that covers no thread (an explicit remember).
    # `origin_chat` / `origin_thread` are provenance only, never the scoping key (F5): a
    # knowledge row's owner is always the sender's resolved owner, whatever chat it came from.
    "create table if not exists knowledge ("
    "id text not null, owner text not null, text text not null, kind text not null, "
    "source text not null, trust int not null, "
    "source_thread text not null, source_seq bigint not null, "
    "origin_chat text not null, origin_thread text not null, "
    "created timestamptz not null default now(), "
    "tsv tsvector generated always as (to_tsvector('english', text)) stored, "
    "embedding vector(768), "
    "primary key (id))",
    "create index if not exists knowledge_tsv_idx on knowledge using gin (tsv)",
    "create index if not exists knowledge_trgm_idx on knowledge using gin (text gin_trgm_ops)",
    "create index if not exists knowledge_hnsw_idx on knowledge using hnsw (embedding vector_cosine_ops)",
)

SOURCES = frozenset({"user-stated", "digest", "ingested", "peer", "tool"})
"""Where a knowledge point came from (F4). `user-stated` is the person's own words; `digest` is
compressed chat; `ingested` an outside feed; `peer` another agent; `tool` a tool's output."""

TRUST = {"user-stated": 3, "digest": 2, "ingested": 2, "peer": 1, "tool": 1}
"""The trust level each source carries: rendering and ranking read this, never the source name.
A digest point is a summary of the conversation, not the person's exact words, so it never
carries the level a user-stated point does."""

NO_SEQ = -1
"""The source_seq of a row that covers no thread (an explicit remember): below every real
sequence number, so it never raises a thread's watermark."""


@dataclass(frozen=True)
class KnowledgeHit:
    """One recalled knowledge point — the `Hit` shape (id, score, text) with the provenance a
    recall render needs (F4): the source it came from and the trust that source carries."""

    id: str
    score: float
    text: str
    kind: str
    source: str
    trust: int


class CompanionError(RuntimeError):
    """Companion layer misconfigured: enabled with no DSN anywhere to read it from."""


class RebindRefused(RuntimeError):
    """An identity move was refused (F6): `bind` never re-points an identity silently, and
    `rebind` refuses while the old owner still has memory rows unless it is forced."""


@dataclass(frozen=True)
class Actor:
    """Who a store call acts as: the owner every owner-scoped statement filters on.

    The type exists so a call site cannot pass a bare, defaulted owner string (F3): the tool
    boundary builds an Actor from the authenticated principal and offers the model no owner
    argument, so a prompt injection cannot name another person's owner and read their memory."""

    owner: str

    def __post_init__(self) -> None:
        if not self.owner.strip():
            raise ValueError("Actor.owner must be non-empty")


class Cursor(Protocol):
    def fetchone(self) -> tuple[Any, ...] | None: ...

    def fetchall(self) -> list[tuple[Any, ...]]: ...

    @property
    def rowcount(self) -> int: ...


class Connection(Protocol):
    """What the store needs from a database connection: execute and close (psycopg's shape)."""

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> Cursor: ...

    def close(self) -> None: ...


def dsn_from_config(spec: CompanionSpec, env: Mapping[str, str] | None = None) -> str:
    """The environment wins over the SecretStr in airlie.local.yaml; a missing one is a startup error."""
    if env is None:
        env = {k: v for k, v in os.environ.items() if v}
    from_env = (env.get(spec.dsn_env) or "").strip()
    if from_env:
        return from_env
    if spec.dsn is not None and (value := spec.dsn.get_secret_value().strip()):
        return value
    raise CompanionError(
        f"companion.enabled needs a DSN: set {spec.dsn_env} or companion.dsn in airlie.local.yaml"
    )


def open_companion(spec: CompanionSpec, env: Mapping[str, str] | None = None) -> CompanionStore | None:
    """Open the store when `companion.enabled`, else None — so callers never branch on config."""
    if not spec.enabled:
        return None
    return CompanionStore(dsn_from_config(spec, env), dims=spec.embeddings.dims)


class CompanionStore:
    """Identity, memory and knowledge for every interface, keyed by airlie owner."""

    def __init__(
        self,
        dsn: str | None = None,
        *,
        connect: Callable[..., Connection] | None = None,
        dims: int | None = None,
    ) -> None:
        """`dims` is the embedding width `companion.embeddings.dims` declares: a vector of any
        other width is refused at the write, not stored and ranked as noise."""
        if connect is not None:
            self._conn = connect()
        else:
            import psycopg

            if dsn is None:
                raise CompanionError("CompanionStore needs a DSN or an injected connect")
            # connect_timeout bounds the constructor: a DSN naming a blackholed host would
            # otherwise block for the OS TCP timeout (measured: 75 s) with nothing logged — a
            # hung adapter that looks up. Timestamps stay server-side (now() in the DDL and the
            # writes): one clock for every process that opens the store.
            self._conn = psycopg.connect(dsn, autocommit=True, connect_timeout=5)
        self._dims = dims
        self._lock = threading.Lock()
        for statement in DDL:
            self._execute(statement)

    def _execute(self, sql: str, params: tuple[Any, ...] = ()) -> Cursor:
        """One statement at a time: the shared connection is not thread-safe (F2), and callers
        reach the store from many threads. Serialising here is the whole of the F2 fix; a pool
        would only be needed to carry per-session RLS state, which this store does not."""
        with self._lock:
            return self._conn.execute(sql, params)

    def _execute_now(self, sql: str, params: tuple[Any, ...] = ()) -> Cursor:
        """The raw execute for a caller already holding the lock: bind and rebind read then write,
        and the pair must not interleave with another caller's point."""
        return self._conn.execute(sql, params)

    def _resolve_now(self, channel: str, external_id: str) -> str | None:
        """resolve() for a caller already holding the lock."""
        row = self._execute_now(
            "select owner from identities where channel = %s and external_id = %s",
            (channel, external_id),
        ).fetchone()
        return None if row is None else str(row[0])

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
        with self._lock:
            return self._resolve_now(channel, external_id)

    def bind(self, channel: str, external_id: str, owner: str) -> None:
        """Bind an external id to an owner the first time. An identity that already points at a
        different owner is a rebind — refused here, never silent (F6): the explicit, audited path
        is `rebind`. A same-owner bind is the harmless upsert it always was (the web face rebinds
        itself on every ingest)."""
        self._require(("channel", "external_id", "owner"), channel, external_id, owner)
        with self._lock:
            current = self._resolve_now(channel, external_id)
            if current is not None and current != owner:
                raise RebindRefused(
                    f"{channel}:{external_id} is bound to {current}; a rebind is explicit — "
                    "rebind() with a reason"
                )
            self._execute_now(
                "insert into identities (channel, external_id, owner) values (%s, %s, %s) "
                "on conflict (channel, external_id) do update set owner = excluded.owner",
                (channel, external_id, owner),
            )

    def rebind(
        self, channel: str, external_id: str, owner: str, *, reason: str, forced: bool = False
    ) -> None:
        """Move an identity to a new owner explicitly, with an audit row (F6). Refused when the old
        owner still has memory rows unless `forced`: the move would strand their memory under an
        identity that no longer resolves to them, and overriding that is an operator's decision to
        make and a reason to record. Every move — forced or not — lands in `identity_rebinds`,
        append-only. A rebind to the owner already held is not a move and writes no row."""
        self._require(("channel", "external_id", "owner", "reason"), channel, external_id, owner, reason)
        with self._lock:
            current = self._resolve_now(channel, external_id)
            if current is None:
                raise RebindRefused(f"{channel}:{external_id} is not bound; bind it instead")
            if current == owner:
                return
            if not forced:
                row = self._execute_now("select count(*) from memory where owner = %s", (current,)).fetchone()
                if row is not None and int(row[0]) > 0:
                    raise RebindRefused(f"owner {current} has {row[0]} memory rows; rebind needs force")
            # The move and its audit row commit together: a crash between them would leave an
            # identity moved with no record — the one thing the audit table exists to prevent.
            # The auth store wraps its multi-statement link consumption the same way.
            self._execute_now("begin")
            try:
                self._execute_now(
                    "insert into identities (channel, external_id, owner) values (%s, %s, %s) "
                    "on conflict (channel, external_id) do update set owner = excluded.owner",
                    (channel, external_id, owner),
                )
                self._execute_now(
                    "insert into identity_rebinds "
                    "(channel, external_id, old_owner, new_owner, reason, forced) "
                    "values (%s, %s, %s, %s, %s, %s)",
                    (channel, external_id, current, owner, reason.strip(), forced),
                )
                self._execute_now("commit")
            except BaseException:
                self._execute_now("rollback")
                raise

    def unbind(self, channel: str, external_id: str) -> bool:
        """Drop a binding; True when a row was removed."""
        return (
            self._execute(
                "delete from identities where channel = %s and external_id = %s",
                (channel, external_id),
            ).rowcount
            > 0
        )

    # ---- memory: opaque payloads per owner ----
    def put_memory(self, actor: Actor, key: str, payload: bytes) -> None:
        self._require(("owner", "key"), actor.owner, key)
        self._execute(
            "insert into memory (owner, key, payload) values (%s, %s, %s) "
            "on conflict (owner, key) do update set payload = excluded.payload, "
            "updated = now()",
            (actor.owner, key, bytes(payload)),
        )

    def get_memory(self, actor: Actor, key: str) -> bytes | None:
        row = self._execute(
            "select payload from memory where owner = %s and key = %s", (actor.owner, key)
        ).fetchone()
        return None if row is None else bytes(row[0])

    def delete_memory(self, actor: Actor, key: str) -> bool:
        return (
            self._execute("delete from memory where owner = %s and key = %s", (actor.owner, key)).rowcount > 0
        )

    def memory_keys(self, actor: Actor) -> list[str]:
        rows = self._execute(
            "select key from memory where owner = %s order by key", (actor.owner,)
        ).fetchall()
        return [str(row[0]) for row in rows]

    # ---- knowledge: durable per-owner facts, searched three ways at once ----
    def add_knowledge(
        self,
        actor: Actor,
        text: str,
        kind: str,
        source: str,
        *,
        vector: list[float] | None = None,
        source_thread: str = "",
        source_seq: int = NO_SEQ,
        origin_chat: str = "",
        origin_thread: str = "",
    ) -> str:
        """One knowledge point for the actor; returns its id.

        The source is validated against SOURCES and its trust derived from TRUST here, never
        taken from the caller (F4): a digest row cannot arrive wearing a user-stated level. A
        vector of any width other than `companion.embeddings.dims` is refused, not stored — a
        mismatched vector ranked as memory is worse than no vector (lexical search still works).
        """
        self._require(("text", "kind", "source"), text, kind, source)
        if source not in SOURCES:
            raise ValueError(f"source must be one of {', '.join(sorted(SOURCES))}, got {source!r}")
        if vector is not None and self._dims is not None and len(vector) != self._dims:
            raise CompanionError(
                f"an embedding of width {len(vector)} does not match companion.embeddings.dims "
                f"({self._dims}); refusing to store it"
            )
        knowledge_id = uuid.uuid4().hex
        literal = None if vector is None else "[" + ",".join(repr(float(x)) for x in vector) + "]"
        self._execute(
            "insert into knowledge (id, owner, text, kind, source, trust, source_thread, "
            "source_seq, origin_chat, origin_thread, embedding) "
            "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector)",
            (
                knowledge_id,
                actor.owner,
                text,
                kind,
                source,
                TRUST[source],
                source_thread,
                source_seq,
                origin_chat,
                origin_thread,
                literal,
            ),
        )
        return knowledge_id

    def search(
        self,
        actor: Actor,
        query: str,
        k: int = 8,
        vector: list[float] | None = None,
    ) -> list[KnowledgeHit]:
        """Hybrid search over the actor's knowledge: full text, trigram tolerance and — when a
        `vector` is given — cosine similarity, fused as reciprocal-rank sums (weight 1.0 for FTS
        and vector, 0.5 for trigram, rank floor 60), so the three scores never fight over scale.
        Without a vector the two lexical branches still run: a deployment with no embedding
        endpoint keeps working, just less semantically."""
        query = query.strip()
        if not query or k < 1:
            return []
        if vector is not None and self._dims is not None and len(vector) != self._dims:
            raise CompanionError(
                f"an embedding of width {len(vector)} does not match companion.embeddings.dims "
                f"({self._dims}); refusing to search with it"
            )
        # The trigram operator is written `%%`: psycopg's client-side binding raises on a bare
        # `% ` in a parameterised query and unescapes `%%` to a literal `%` before it goes out.
        # Every branch carries the point's columns: the fused derived table has no primary key
        # for Postgres to reason about, so the outer group names them all.
        carried = "id, text, kind, source, trust, "
        branches = [
            "select " + carried + "1.0 as weight, row_number() over ("
            "order by ts_rank(tsv, websearch_to_tsquery('english', %s)) desc, id) as rank "
            "from knowledge where owner = %s and tsv @@ websearch_to_tsquery('english', %s)",
            "select " + carried + "0.5 as weight, row_number() over ("
            "order by similarity(text, %s) desc, id) as rank "
            "from knowledge where owner = %s and text %% %s",
        ]
        params: list[Any] = [query, actor.owner, query, query, actor.owner, query]
        if vector is not None:
            branches.append(
                "select " + carried + "1.0 as weight, row_number() over ("
                "order by embedding <=> %s::vector, id) as rank "
                "from knowledge where owner = %s and embedding is not null"
            )
            literal = "[" + ",".join(repr(float(x)) for x in vector) + "]"
            params += [literal, actor.owner]
        params.append(k)
        sql = (
            "select "
            + carried
            + "coalesce(sum(weight / (rank + 60.0)), 0.0) as score from ("
            + " union all ".join(branches)
            + ") fused group by id, text, kind, source, trust order by score desc, id limit %s"
        )
        rows = self._execute(sql, tuple(params)).fetchall()
        return [
            KnowledgeHit(
                id=str(row[0]),
                score=float(row[5]),
                text=str(row[1]),
                kind=str(row[2]),
                source=str(row[3]),
                trust=int(row[4]),
            )
            for row in rows
        ]

    def list_knowledge(self, actor: Actor, *, kind: str = "", limit: int = 50) -> list[KnowledgeHit]:
        """The actor's newest points, kind empty listing every kind. Score is 0.0: listing is
        not ranking, and the shape stays one so a renderer never branches."""
        if limit < 1:
            raise ValueError("limit must be at least 1")
        where = "owner = %s"
        params: list[Any] = [actor.owner]
        if kind.strip():
            where += " and kind = %s"
            params.append(kind.strip())
        params.append(limit)
        rows = self._execute(
            f"select id, text, kind, source, trust from knowledge where {where} "
            "order by created desc, id limit %s",
            tuple(params),
        ).fetchall()
        return [
            KnowledgeHit(
                id=str(row[0]),
                score=0.0,
                text=str(row[1]),
                kind=str(row[2]),
                source=str(row[3]),
                trust=int(row[4]),
            )
            for row in rows
        ]

    def delete_knowledge(self, actor: Actor, knowledge_id: str) -> bool:
        """Drop one of the actor's points by id; True when a row was removed."""
        self._require(("id",), knowledge_id)
        return (
            self._execute(
                "delete from knowledge where owner = %s and id = %s", (actor.owner, knowledge_id)
            ).rowcount
            > 0
        )

    def knowledge_through(self, actor: Actor, source_thread: str) -> int:
        """The digest watermark for a thread: the greatest source_seq digested so far, NO_SEQ when
        nothing has. The watermark is max(source_seq) per thread — no extra state table, and a
        restart resumes where the last pass ended (decision 2)."""
        row = self._execute(
            "select coalesce(max(source_seq), %s) from knowledge where owner = %s and source_thread = %s",
            (NO_SEQ, actor.owner, source_thread),
        ).fetchone()
        return int(row[0]) if row is not None else NO_SEQ
