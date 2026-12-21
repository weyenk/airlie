"""The squads routes: a person makes squads and the task lists beside them, and sees only their own."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from airlie.auth.principal import SESSION_COOKIE
from airlie.auth.store import AuthStore
from airlie.serve.app import create_app
from airlie.squads.store import SquadStore
from tests.unit.serve_helpers import TestClient

ELSEWHERE = ("10.0.0.5", 40000)


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[tuple[TestClient, SquadStore]]:
    store = SquadStore(tmp_path / "squads.sqlite")
    auth = AuthStore(tmp_path / "auth.sqlite")
    pat = auth.add_user("Pat", "member")
    app = create_app(_cfg(tmp_path), squads=store, auth_store=auth)
    c = TestClient(
        app, client=ELSEWHERE, headers={"Cookie": f"{SESSION_COOKIE}={auth.make_session(pat.id, 30)}"}
    )
    yield c, store
    store.close()


def _cfg(tmp_path: Path):  # pragma: no cover - the app needs a config; the real one loads from the repo
    from airlie.config import load_config

    root = Path(__file__).resolve().parents[2]
    return load_config(root / "airlie.yaml", root / "no-local-overrides.yaml")


def test_a_person_makes_a_squad_and_sees_it(rig: tuple[TestClient, SquadStore]) -> None:
    c, _ = rig

    made = c.post("/v1/squads", json={"name": "ship-it", "leader": "architect", "description": "first"})

    assert made.status_code == 201
    assert made.json()["name"] == "ship-it"
    assert [s["name"] for s in c.get("/v1/squads").json()] == ["ship-it"]


def test_a_squad_carries_its_members_and_tasks(rig: tuple[TestClient, SquadStore]) -> None:
    c, _ = rig
    c.post("/v1/squads", json={"name": "ship-it", "leader": "architect"})

    c.post("/v1/squads/ship-it/members", json={"name": "reviewer"})
    task = c.post("/v1/squads/ship-it/tasks", json={"subject": "fix the gate"})

    got = c.get("/v1/squads/ship-it").json()
    assert got["members"] == ["reviewer"]
    assert got["tasks"][0]["subject"] == "fix the gate"
    assert got["tasks"][0]["status"] == "pending"
    assert task.status_code == 201


def test_a_task_moves_status(rig: tuple[TestClient, SquadStore]) -> None:
    c, _ = rig
    c.post("/v1/squads", json={"name": "ship-it", "leader": "architect"})
    task = c.post("/v1/squads/ship-it/tasks", json={"subject": "fix the gate"}).json()

    moved = c.patch(f"/v1/squads/ship-it/tasks/{task['id']}", json={"status": "done"})

    assert moved.status_code == 200
    assert moved.json()["status"] == "done"


def test_a_squad_that_is_not_there_is_404(rig: tuple[TestClient, SquadStore]) -> None:
    c, _ = rig

    assert c.get("/v1/squads/nope").status_code == 404
    assert c.post("/v1/squads/nope/tasks", json={"subject": "x"}).status_code == 404


def test_a_bad_status_is_422(rig: tuple[TestClient, SquadStore]) -> None:
    c, _ = rig
    c.post("/v1/squads", json={"name": "ship-it", "leader": "architect"})
    task = c.post("/v1/squads/ship-it/tasks", json={"subject": "fix the gate"}).json()

    assert c.patch(f"/v1/squads/ship-it/tasks/{task['id']}", json={"status": "finished"}).status_code == 422


def test_a_person_sees_only_their_own_squads(rig: tuple[TestClient, SquadStore]) -> None:
    c, store = rig
    c.post("/v1/squads", json={"name": "mine", "leader": "architect"})
    store.create("someone-else", "theirs", leader="reviewer")

    assert [s["name"] for s in c.get("/v1/squads").json()] == ["mine"]


def test_a_squad_needs_a_name_and_a_leader(rig: tuple[TestClient, SquadStore]) -> None:
    c, _ = rig

    assert c.post("/v1/squads", json={"name": "", "leader": "architect"}).status_code == 422


def test_the_squads_routes_need_someone_signed_in(tmp_path: Path) -> None:
    store = SquadStore(tmp_path / "squads.sqlite")
    auth = AuthStore(tmp_path / "auth.sqlite")
    app = create_app(_cfg(tmp_path), squads=store, auth_store=auth)
    c = TestClient(app, client=ELSEWHERE)

    assert c.get("/v1/squads").status_code == 401
    store.close()


def test_running_a_squad_reports_what_its_members_did(rig: tuple[TestClient, SquadStore]) -> None:
    """The route the Agents screen calls. The members' engines are not reachable here, so each reports the
    failure rather than the route hanging; what the route owns is that it ran and said so."""
    c, _ = rig
    c.post("/v1/squads", json={"name": "ship-it", "leader": "architect", "description": "ship it"})
    c.post("/v1/squads/ship-it/tasks", json={"subject": "fix the gate"})

    r = c.post("/v1/squads/ship-it/run", json={"brief": "get the gate green"})

    assert r.status_code == 200
    assert "ship-it" in r.json()["text"]
    assert "architect" in r.json()["text"]


def test_running_a_squad_that_is_not_there_is_404(rig: tuple[TestClient, SquadStore]) -> None:
    c, _ = rig

    assert c.post("/v1/squads/nope/run", json={"brief": "go"}).status_code == 404
