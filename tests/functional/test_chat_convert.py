"""A plain chat asked for repository work offers to convert; a yes keeps the chat and its messages."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from airlie.serve.app import create_app
from tests.support.repo_chat import RepoFakes
from tests.support.serve_chat import Call, ScriptedUpstream, Text, chat_cfg
from tests.unit.serve_helpers import TestClient


def _client(tmp_path: Path, *replies: Any) -> tuple[TestClient, ScriptedUpstream]:
    up = ScriptedUpstream(*replies)
    fakes = RepoFakes(tmp_path)

    async def pinnable() -> list[str]:
        return ["o/r"]

    app = create_app(
        chat_cfg(tmp_path),
        transport=httpx.MockTransport(up),
        repo_sessions=fakes.build,
        pinnable=pinnable,
    )
    return TestClient(app), up


def _turn(text: str = "change the parser") -> dict[str, Any]:
    return {
        "id": "t1",
        "kind": "plain",
        "messages": [{"id": "u1", "role": "user", "parts": [{"type": "text", "text": text}]}],
    }


def test_a_plain_chat_offer_is_saved_and_a_yes_converts_the_same_chat(tmp_path: Path) -> None:
    c, _ = _client(
        tmp_path,
        Call("offer_repository", {"reason": "edit the parser", "repo": "o/r"}),
        Text("This needs a repository chat."),
    )

    reply = c.post("/v1/airlie/chat/turn", json=_turn())
    assert reply.status_code == 200
    saved = c.get("/v1/airlie/chat/threads/t1").json()
    offer = next(p for p in saved["messages"][1]["parts"] if p["type"] == "data-convert")
    assert offer["data"]["reason"] == "edit the parser" and offer["data"]["repo"] == "o/r"
    assert saved["kind"] == "plain"

    converted = c.post(
        "/v1/airlie/chat/threads/t1/convert",
        json={"offer_id": offer["id"], "repo": "o/r"},
    )
    assert converted.status_code == 200
    body = converted.json()
    assert body["kind"] == "repository" and body["repo"] == "o/r"
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"]
    again = c.post("/v1/airlie/chat/threads/t1/convert", json={"offer_id": offer["id"], "repo": "o/r"})
    assert again.status_code == 409


def test_declining_the_offer_leaves_the_chat_plain(tmp_path: Path) -> None:
    c, _ = _client(
        tmp_path,
        Call("offer_repository", {"reason": "read the repo"}),
        Text("Say if you want to convert."),
    )
    c.post("/v1/airlie/chat/turn", json=_turn("read the repo"))
    offer = next(
        p
        for p in c.get("/v1/airlie/chat/threads/t1").json()["messages"][1]["parts"]
        if p["type"] == "data-convert"
    )

    declined = c.post(
        "/v1/airlie/chat/threads/t1/convert",
        json={"offer_id": offer["id"], "decline": True},
    )

    assert declined.status_code == 200 and declined.json()["kind"] == "plain"
    shown = next(p for p in declined.json()["messages"][1]["parts"] if p["type"] == "data-convert")
    assert shown["data"]["answer"] == "declined"
