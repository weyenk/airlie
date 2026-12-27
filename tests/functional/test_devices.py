"""A person pairs a Mac, lists only their own, and a revoked Mac cannot connect."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from airlie.auth.principal import SESSION_COOKIE
from airlie.auth.store import AuthStore
from airlie.devices.push import challenge_of
from airlie.serve.app import create_app
from tests.support.serve_chat import ScriptedUpstream, chat_cfg
from tests.unit.serve_helpers import TestClient
from tests.unit.webauthn_helpers import SoftAuthenticator

ELSEWHERE = ("10.0.0.5", 40000)


def people(tmp_path: Path):
    store = AuthStore(tmp_path / "auth.sqlite")
    pat, sam = store.add_user("Pat", "member"), store.add_user("Sam", "member")
    as_pat = {"Cookie": f"{SESSION_COOKIE}={store.make_session(pat.id, 30)}"}
    as_sam = {"Cookie": f"{SESSION_COOKIE}={store.make_session(sam.id, 30)}"}
    app = create_app(
        chat_cfg(tmp_path),
        transport=httpx.MockTransport(ScriptedUpstream()),
        auth_store=store,
    )
    return TestClient(app, client=ELSEWHERE), as_pat, as_sam, store


def test_a_pairing_code_is_spent_once_and_the_store_keeps_only_digests(tmp_path: Path) -> None:
    client, as_pat, _as_sam, store = people(tmp_path)
    made = client.post("/v1/airlie/devices/pair", headers=as_pat)
    assert made.status_code == 201
    code = made.json()["code"]
    rows = store.conn.execute("select digest from device_pairings").fetchall()
    assert rows and all(code not in row[0] for row in rows)

    claimed = client.post(
        "/v1/airlie/devices/claim",
        json={"code": code, "name": "Pat's Mac", "public_key": "pk"},
    )
    assert claimed.status_code == 201, claimed.text
    token = claimed.json()["token"]
    stored = store.conn.execute("select token_digest from devices").fetchall()
    assert stored and all(token not in row[0] for row in stored)

    again = client.post(
        "/v1/airlie/devices/claim",
        json={"code": code, "name": "Pat's Mac", "public_key": "pk"},
    )
    assert again.status_code == 404


def test_one_person_cannot_see_or_revoke_another_persons_device(tmp_path: Path) -> None:
    client, as_pat, as_sam, _store = people(tmp_path)
    code = client.post("/v1/airlie/devices/pair", headers=as_pat).json()["code"]
    device = client.post(
        "/v1/airlie/devices/claim",
        json={"code": code, "name": "Pat's Mac", "public_key": "pk"},
    ).json()

    assert client.get("/v1/airlie/devices", headers=as_sam).json() == []
    hidden = client.delete(f"/v1/airlie/devices/{device['id']}", headers=as_sam)
    assert hidden.status_code == 404
    mine = client.get("/v1/airlie/devices", headers=as_pat).json()
    assert [row["id"] for row in mine] == [device["id"]]
    locations = client.get("/v1/airlie/chat/locations", headers=as_pat).json()["locations"]
    assert any(row["id"] == device["id"] and row["type"] == "mac" for row in locations)
    sam_locations = client.get("/v1/airlie/chat/locations", headers=as_sam).json()["locations"]
    assert all(row["id"] != device["id"] for row in sam_locations)


def test_a_person_cannot_start_a_chat_on_someone_elses_mac(tmp_path: Path) -> None:
    client, as_pat, as_sam, _store = people(tmp_path)
    code = client.post("/v1/airlie/devices/pair", headers=as_pat).json()["code"]
    device = client.post(
        "/v1/airlie/devices/claim",
        json={"code": code, "name": "Pat's Mac", "public_key": "pk"},
    ).json()
    refused = client.post(
        "/v1/airlie/chat/threads",
        headers=as_sam,
        json={
            "kind": "repository",
            "repo": "o/r",
            "backend": device["id"],
            "working_mode": "worktree",
        },
    )
    assert refused.status_code == 403
    plain = client.post(
        "/v1/airlie/chat/threads",
        headers=as_pat,
        json={"kind": "plain", "working_mode": "live"},
    )
    assert plain.status_code == 422


def test_a_revoked_device_cannot_open_the_socket(tmp_path: Path) -> None:
    client, as_pat, _as_sam, _store = people(tmp_path)
    code = client.post("/v1/airlie/devices/pair", headers=as_pat).json()["code"]
    device = client.post(
        "/v1/airlie/devices/claim",
        json={"code": code, "name": "Pat's Mac", "public_key": "pk"},
    ).json()
    with client.websocket_connect(
        "/v1/airlie/devices/ws", headers={"Authorization": f"Bearer {device['token']}"}
    ) as ws:
        assert ws.receive_json()["type"] == "hello"

    assert client.delete(f"/v1/airlie/devices/{device['id']}", headers=as_pat).status_code == 204
    try:
        with client.websocket_connect(
            "/v1/airlie/devices/ws", headers={"Authorization": f"Bearer {device['token']}"}
        ) as ws:
            ws.receive_json()
            raise AssertionError("a revoked device stayed connected")
    except Exception as e:
        assert "AssertionError" not in type(e).__name__


ORIGIN = "http://localhost:8090"


def test_pairing_saves_the_passkey_and_a_push_needs_that_signature(tmp_path: Path) -> None:
    store = AuthStore(tmp_path / "auth.sqlite")
    admin = store.add_user("Pat", "admin")
    session = store.make_session(admin.id, 30)
    headers = {"Cookie": f"{SESSION_COOKIE}={session}", "Origin": ORIGIN}
    app = create_app(chat_cfg(tmp_path), transport=httpx.MockTransport(ScriptedUpstream()), auth_store=store)
    client = TestClient(app, base_url=ORIGIN, headers=headers, client=ELSEWHERE)
    invite = client.post("/v1/auth/invites", json={"name": "Kim"})
    assert invite.status_code == 201, invite.text
    token = invite.json()["url"].removeprefix("/join/")
    auth = SoftAuthenticator()
    options = client.post("/v1/auth/register/options", json={"invite": token})
    assert options.status_code == 200, options.text
    registered = client.post(
        "/v1/auth/register/verify",
        json={"invite": token, "credential": auth.create(options.json(), ORIGIN)},
    )
    assert registered.status_code == 201, registered.text
    kim = registered.json()["user"]["id"]
    kim_headers = {"Cookie": f"{SESSION_COOKIE}={store.make_session(kim, 30)}", "Origin": ORIGIN}

    code = client.post("/v1/airlie/devices/pair", headers=kim_headers).json()["code"]
    claimed = client.post(
        "/v1/airlie/devices/claim",
        json={"code": code, "name": "Kim's Mac", "public_key": "pk"},
    )
    assert claimed.status_code == 201, claimed.text
    saved = claimed.json()["passkey"]
    assert saved and "public_key" in saved

    detail = {
        "kind": "push",
        "chat": "chat-1",
        "repo": "local/proj",
        "branch": "main",
        "head": "abc",
        "commits": ["abc init"],
        "files": ["README"],
    }
    store.save_device_push(
        "push-1",
        kim,
        claimed.json()["id"],
        "local/proj",
        "main",
        json.dumps(detail),
        challenge_of(detail),
    )

    hidden = client.get("/v1/airlie/pushes/push-1", headers=headers)
    assert hidden.status_code == 404
    shown = client.get("/v1/airlie/pushes/push-1", headers=kim_headers)
    assert shown.status_code == 200
    assert shown.json()["detail"]["files"] == ["README"]

    bare = client.post("/v1/airlie/pushes/push-1", headers=kim_headers, json={"assertion": {}})
    assert bare.status_code == 403

    options_push = client.post("/v1/airlie/pushes/push-1/options", headers=kim_headers)
    assert options_push.status_code == 200, options_push.text
    other = dict(detail)
    other["branch"] = "other"
    wrong = auth.get({"challenge": challenge_of(other), "rpId": options_push.json()["rpId"]}, ORIGIN)
    refused = client.post("/v1/airlie/pushes/push-1", headers=kim_headers, json={"assertion": wrong})
    assert refused.status_code == 403

    signed = auth.get(
        {"challenge": options_push.json()["challenge"], "rpId": options_push.json()["rpId"]},
        ORIGIN,
    )
    accepted = client.post("/v1/airlie/pushes/push-1", headers=kim_headers, json={"assertion": signed})
    # The signature matched. The Mac is offline, so the push itself did not run.
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["ok"] is False
    store.close()
