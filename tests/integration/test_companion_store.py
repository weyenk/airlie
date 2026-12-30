"""The companion store against a real Postgres: the one place the fake connection cannot lie.

Skipped unless AIRLIE_COMPANION_TEST_DSN points at a throwaway database (e.g. a local
`pgvector/pgvector:pg16` container — the store's DDL creates the vector and pg_trgm extensions,
which plain `postgres:16` refuses — never production). The gate's full pytest run skips it when
no DSN is set; set the variable to run it before a slice that ships store SQL changes.
"""

from __future__ import annotations

import os
import uuid

import pytest

from airlie.companion.store import NO_SEQ, Actor, CompanionStore, RebindRefused

pytestmark = pytest.mark.skipif(
    not os.environ.get("AIRLIE_COMPANION_TEST_DSN"),
    reason="needs AIRLIE_COMPANION_TEST_DSN pointing at a throwaway Postgres",
)


@pytest.fixture
def store() -> CompanionStore:
    s = CompanionStore(os.environ["AIRLIE_COMPANION_TEST_DSN"])
    yield s
    s.close()


def test_bind_resolve_unbind_and_memory_roundtrip_against_real_postgres(store: CompanionStore) -> None:
    external = f"itest-{uuid.uuid4().hex}"
    owner = f"itest-owner-{uuid.uuid4().hex}"
    assert store.resolve("telegram", external) is None
    store.bind("telegram", external, owner)
    assert store.resolve("telegram", external) == owner
    # The same external id on another channel is a different identity.
    assert store.resolve("web", external) is None
    actor = Actor(owner)
    store.put_memory(actor, "apple:1", b"payload")
    assert store.get_memory(actor, "apple:1") == b"payload"
    assert store.memory_keys(actor) == ["apple:1"]
    assert store.unbind("telegram", external) is True
    assert store.resolve("telegram", external) is None
    assert store.delete_memory(actor, "apple:1") is True


def test_knowledge_search_and_watermark_against_real_postgres(store: CompanionStore) -> None:
    """The fusion — FTS, trigram and pgvector cosine over real indexes — is exactly what a fake
    connection cannot prove. The plan's integration box: this runs before a release that ships
    the knowledge table (set AIRLIE_COMPANION_TEST_DSN at a throwaway pgvector container)."""
    owner = f"itest-owner-{uuid.uuid4().hex}"
    actor = Actor(owner)
    vector = [0.01] * 768  # the column is vector(768); a narrower one is refused by Postgres
    kid = store.add_knowledge(
        actor,
        "Noah prefers the morning swim",
        "preference",
        "user-stated",
        vector=vector,
        source_thread="t1",
        source_seq=0,
    )
    # The exclusion is owner-level: a second owner's matching-looking row must never surface.
    # (A same-owner row WOULD come back — the vector branch ranks every row the owner holds.)
    other = Actor(f"itest-other-{uuid.uuid4().hex}")
    store.add_knowledge(other, "Ashley is allergic to penicillin", "fact", "user-stated", vector=vector)
    hits = store.search(actor, "morning swim", k=5, vector=vector)
    assert hits, "the point just stored did not come back"
    assert hits[0].id == kid  # the matching point ranks first
    assert all(h.text != "Ashley is allergic to penicillin" for h in hits)
    assert store.knowledge_through(actor, "t1") == 0
    assert store.knowledge_through(actor, "t2") == NO_SEQ
    assert store.list_knowledge(actor, kind="preference")[0].id == kid
    assert store.delete_knowledge(actor, kid) is True
    assert store.delete_knowledge(actor, kid) is False


def test_rebind_moves_explicitly_refuses_with_memory_and_audits(store: CompanionStore) -> None:
    """F6 against a real server: bind never re-points silently, rebind refuses while the old owner
    has memory rows, forcing overrides — and every move lands in the append-only audit table."""
    import psycopg

    external = f"itest-{uuid.uuid4().hex}"
    owner = f"itest-owner-{uuid.uuid4().hex}"
    other = f"itest-other-{uuid.uuid4().hex}"
    store.bind("telegram", external, owner)
    store.put_memory(Actor(owner), "health:34", b"export")
    with pytest.raises(RebindRefused):
        store.bind("telegram", external, other)  # a silent re-point: refused
    assert store.resolve("telegram", external) == owner
    with pytest.raises(RebindRefused, match="memory rows"):
        store.rebind("telegram", external, other, reason="guessing")
    assert store.resolve("telegram", external) == owner  # refused: nothing moved
    store.rebind("telegram", external, other, reason="operator decided", forced=True)
    assert store.resolve("telegram", external) == other
    with psycopg.connect(os.environ["AIRLIE_COMPANION_TEST_DSN"]) as check:
        rows = check.execute(
            "select old_owner, new_owner, reason, forced from identity_rebinds "
            "where channel = 'telegram' and external_id = %s order by at",
            (external,),
        ).fetchall()
    assert rows == [(owner, other, "operator decided", True)]
