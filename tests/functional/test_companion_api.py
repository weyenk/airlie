"""Health ingest and the web identity, through the real serve app.

The companion store runs on a fake connection (the injected-connection pattern from
tests/unit/test_companion_store.py): no live Postgres, but every SQL statement the API
issues is the real one. Owners come from the session principal, never the request body.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from airlie.auth.principal import SESSION_COOKIE
from airlie.auth.store import AuthStore
from airlie.companion.store import Actor, CompanionStore
from airlie.serve.app import create_app
from tests.support.serve import FakeUpstream
from tests.support.serve_chat import chat_cfg
from tests.unit.serve_helpers import TestClient


class FakeCursor:
    def __init__(self, rows: list[tuple] | None = None, rowcount: int = 0) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    def fetchone(self) -> tuple | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple]:
        return list(self._rows)


class FakeConnection:
    def __init__(self) -> None:
        self.identities: dict[tuple[str, str], str] = {}
        self.memory: dict[tuple[str, str], bytes] = {}
        self.rebinds: list[dict[str, object]] = []
        self.closed = False

    def execute(self, sql: str, params: tuple = ()) -> FakeCursor:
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
        if "insert into memory" in sql:
            self.memory[(params[0], params[1])] = bytes(params[2])
            return FakeCursor(rowcount=1)
        if "select payload from memory" in sql:
            payload = self.memory.get((params[0], params[1]))
            return FakeCursor([(payload,)] if payload is not None else [])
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
        raise AssertionError(f"unexpected SQL: {sql}")

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def world(tmp_path: Path) -> dict[str, Any]:
    cfg = chat_cfg(tmp_path)
    auth = AuthStore(tmp_path / "auth.sqlite")
    noah, ashley = auth.add_user("Noah", "member"), auth.add_user("Ashley", "member")
    conn = FakeConnection()
    store = CompanionStore(connect=lambda: conn)
    app = create_app(
        cfg,
        transport=httpx.MockTransport(FakeUpstream()),
        api_key="admin-key",
        auth_store=auth,
        companion=store,
    )
    return {
        "app": app,
        "auth": auth,
        "conn": conn,
        "store": store,
        "noah": noah,
        "ashley": ashley,
        "noah_cookie": {SESSION_COOKIE: auth.make_session(noah.id, 30)},
        "ashley_cookie": {SESSION_COOKIE: auth.make_session(ashley.id, 30)},
    }


def client_for(world: dict[str, Any], cookie: dict[str, str] | None) -> TestClient:
    client = TestClient(world["app"], client=("10.0.0.5", 40000))
    if cookie:
        client.cookies.update(cookie)
    return client


def test_ingest_stores_opaque_bytes_under_the_person_and_binds_the_web_identity(
    world: dict[str, Any],
) -> None:
    client = client_for(world, world["noah_cookie"])
    r = client.post("/v1/airlie/health/samples?export_id=exp-1", content=b'{"steps": 42}')
    assert r.status_code == 201, r.text
    assert r.json() == {"owner": world["noah"].id, "key": "health:exp-1", "bytes": len(b'{"steps": 42}')}
    conn: FakeConnection = world["conn"]
    assert conn.memory[(world["noah"].id, "health:exp-1")] == b'{"steps": 42}'
    # The web face is recorded next to any Telegram row, resolving to the same owner.
    assert conn.identities[("web", world["noah"].id)] == world["noah"].id
    assert client.get("/v1/airlie/companion/identity").json() == {
        "channel": "web",
        "external_id": world["noah"].id,
        "owner": world["noah"].id,
    }
    assert client.get("/v1/airlie/health/samples").json() == {"samples": ["exp-1"]}


def test_ingest_is_scoped_to_the_caller_and_replaces_by_export_id(world: dict[str, Any]) -> None:
    noah, ashley = client_for(world, world["noah_cookie"]), client_for(world, world["ashley_cookie"])
    noah.post("/v1/airlie/health/samples?export_id=exp-1", content=b"noah-v1")
    noah.post("/v1/airlie/health/samples?export_id=exp-1", content=b"noah-v2")
    ashley.post("/v1/airlie/health/samples?export_id=exp-1", content=b"ashley-v1")
    assert noah.get("/v1/airlie/health/samples").json() == {"samples": ["exp-1"]}
    assert world["store"].get_memory(Actor(world["noah"].id), "health:exp-1") == b"noah-v2"
    assert world["store"].get_memory(Actor(world["ashley"].id), "health:exp-1") == b"ashley-v1"
    # A non-health memory key is never listed as a sample.
    world["store"].put_memory(Actor(world["noah"].id), "apple:1", b"old")
    assert noah.get("/v1/airlie/health/samples").json() == {"samples": ["exp-1"]}


def test_identity_is_404_before_any_ingest(world: dict[str, Any]) -> None:
    assert client_for(world, world["noah_cookie"]).get("/v1/airlie/companion/identity").status_code == 404


def test_the_admin_key_cannot_ingest_for_a_person(world: dict[str, Any]) -> None:
    client = TestClient(
        world["app"], client=("10.0.0.5", 40000), headers={"Authorization": "Bearer admin-key"}
    )
    assert client.post("/v1/airlie/health/samples?export_id=exp-1", content=b"x").status_code == 403
    assert client.get("/v1/airlie/health/samples").status_code == 403


def test_ingest_refuses_empty_body_and_pathlike_export_ids(world: dict[str, Any]) -> None:
    client = client_for(world, world["noah_cookie"])
    assert client.post("/v1/airlie/health/samples?export_id=exp-1", content=b"").status_code == 400
    assert client.post("/v1/airlie/health/samples?export_id=a/b", content=b"x").status_code == 400
    assert client.get("/v1/airlie/health/samples").json() == {"samples": []}


def test_companion_disabled_answers_503(tmp_path: Path) -> None:
    cfg = chat_cfg(tmp_path)
    auth = AuthStore(tmp_path / "auth.sqlite")
    user = auth.add_user("Noah", "member")
    app = create_app(cfg, transport=httpx.MockTransport(FakeUpstream()), auth_store=auth, companion=None)
    client = TestClient(app, client=("10.0.0.5", 40000))
    client.cookies.update({SESSION_COOKIE: auth.make_session(user.id, 30)})
    assert client.post("/v1/airlie/health/samples?export_id=exp-1", content=b"x").status_code == 503
    assert client.get("/v1/airlie/health/samples").status_code == 503


def test_the_rebind_route_is_admin_only_a_reason_required_and_audited(
    world: dict[str, Any],
) -> None:
    """F6: the forced path is an operator's decision — admins only, a reason required, the move
    lands in the append-only audit table, and the memory-rows refusal is what forcing overrides."""
    store: CompanionStore = world["store"]
    conn: FakeConnection = world["conn"]
    noah_id, ashley_id = world["noah"].id, world["ashley"].id
    store.bind("telegram", "111", noah_id)
    store.put_memory(Actor(noah_id), "health:34", b"export")

    person = client_for(world, world["noah_cookie"])
    body = {"channel": "telegram", "external_id": "111", "owner": ashley_id, "reason": "x"}
    assert person.post("/v1/airlie/companion/identity/rebind", json=body).status_code == 403

    admin = TestClient(
        world["app"], client=("10.0.0.5", 40000), headers={"Authorization": "Bearer admin-key"}
    )
    empty = dict(body, reason="  ")
    assert admin.post("/v1/airlie/companion/identity/rebind", json=empty).status_code == 400
    unbound = dict(body, external_id="999")
    assert admin.post("/v1/airlie/companion/identity/rebind", json=unbound).status_code == 409

    r = admin.post(
        "/v1/airlie/companion/identity/rebind",
        json=dict(body, external_id="111", reason="account handed over"),
    )
    assert r.status_code == 200, r.text
    assert store.resolve("telegram", "111") == ashley_id
    assert conn.rebinds == [
        {
            "channel": "telegram",
            "external_id": "111",
            "old_owner": noah_id,
            "new_owner": ashley_id,
            "reason": "account handed over",
            "forced": True,
        }
    ]
