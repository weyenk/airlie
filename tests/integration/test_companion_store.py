"""The companion store against a real Postgres: the one place the fake connection cannot lie.

Skipped unless AIRLIE_COMPANION_TEST_DSN points at a throwaway database (e.g. a local
`postgres:16` container, never production). The gate's full pytest run skips it when no DSN
is set; set the variable to run it before a slice that ships store SQL changes.
"""

from __future__ import annotations

import os
import uuid

import pytest

from airlie.companion.store import Actor, CompanionStore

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
