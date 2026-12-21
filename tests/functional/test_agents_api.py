"""The agents routes: a person makes agents and sees only their own. Mirrors the squads routes' shape."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from airlie.agents.store import AgentStore
from airlie.auth.principal import SESSION_COOKIE
from airlie.auth.store import AuthStore
from airlie.serve.app import create_app
from tests.unit.serve_helpers import TestClient

ELSEWHERE = ("10.0.0.5", 40000)


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[tuple[TestClient, AgentStore]]:
    store = AgentStore(tmp_path / "agents.sqlite")
    auth = AuthStore(tmp_path / "auth.sqlite")
    pat = auth.add_user("Pat", "member")
    app = create_app(_cfg(tmp_path), agents=store, auth_store=auth)
    c = TestClient(
        app, client=ELSEWHERE, headers={"Cookie": f"{SESSION_COOKIE}={auth.make_session(pat.id, 30)}"}
    )
    yield c, store
    store.close()


def _cfg(tmp_path: Path):  # pragma: no cover - the app needs a config; the real one loads from the repo
    from airlie.config import load_config

    root = Path(__file__).resolve().parents[2]
    return load_config(root / "airlie.yaml", root / "no-local-overrides.yaml")


def test_a_person_makes_an_agent_and_sees_it(rig: tuple[TestClient, AgentStore]) -> None:
    c, _ = rig

    made = c.post(
        "/v1/agents",
        json={"name": "reviewer", "description": "finds bugs", "role": "reviewer"},
    )

    assert made.status_code == 201
    assert made.json()["name"] == "reviewer"
    assert [a["name"] for a in c.get("/v1/agents").json()] == ["reviewer"]


def test_an_agent_carries_its_instructions_and_role(rig: tuple[TestClient, AgentStore]) -> None:
    c, _ = rig
    c.post(
        "/v1/agents",
        json={"name": "reviewer", "instructions": "be thorough", "role": "reviewer", "model": ""},
    )

    got = c.get("/v1/agents/reviewer").json()
    assert got["instructions"] == "be thorough"
    assert got["role"] == "reviewer"


def test_an_agent_that_is_not_there_is_404(rig: tuple[TestClient, AgentStore]) -> None:
    c, _ = rig

    assert c.get("/v1/agents/nope").status_code == 404
    assert c.delete("/v1/agents/nope").status_code == 404


def test_an_agent_can_be_changed(rig: tuple[TestClient, AgentStore]) -> None:
    c, _ = rig
    c.post("/v1/agents", json={"name": "writer", "description": "drafts"})

    changed = c.patch("/v1/agents/writer", json={"description": "polishes", "max_conversations": 2})

    assert changed.status_code == 200
    assert changed.json()["description"] == "polishes"
    assert changed.json()["max_conversations"] == 2


def test_an_agent_needs_a_name(rig: tuple[TestClient, AgentStore]) -> None:
    c, _ = rig

    assert c.post("/v1/agents", json={"name": ""}).status_code == 422


def test_an_unknown_role_is_422(rig: tuple[TestClient, AgentStore]) -> None:
    c, _ = rig

    assert c.post("/v1/agents", json={"name": "x", "role": "not-a-role"}).status_code == 422


def test_a_duplicate_name_is_409(rig: tuple[TestClient, AgentStore]) -> None:
    c, _ = rig
    c.post("/v1/agents", json={"name": "writer"})

    assert c.post("/v1/agents", json={"name": "writer"}).status_code == 409


def test_a_person_sees_only_their_own_agents(rig: tuple[TestClient, AgentStore]) -> None:
    c, store = rig
    c.post("/v1/agents", json={"name": "mine"})
    store.create("someone-else", "theirs")

    assert [a["name"] for a in c.get("/v1/agents").json()] == ["mine"]


def test_the_agents_routes_need_someone_signed_in(tmp_path: Path) -> None:
    store = AgentStore(tmp_path / "agents.sqlite")
    auth = AuthStore(tmp_path / "auth.sqlite")
    app = create_app(_cfg(tmp_path), agents=store, auth_store=auth)
    c = TestClient(app, client=ELSEWHERE)

    assert c.get("/v1/agents").status_code == 401
    store.close()
