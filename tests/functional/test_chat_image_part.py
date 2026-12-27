"""A chat that renders a picture with generate_image surfaces the render as its own data-image part, so the
web shows the picture inline instead of only the upload url inside the tool's text answer."""

from __future__ import annotations

import base64
from pathlib import Path

import httpx

from airlie.config.schema import ImageGenSpec
from airlie.serve.app import create_app
from tests.support.serve_chat import Call, ScriptedUpstream, Text, chat_cfg
from tests.unit.serve_helpers import TestClient

PNG = b"\x89PNG\r\n\x1a\n" + b"the render"


def _cfg(tmp_path: Path):
    """chat_cfg with a gen server configured and generate_image offered in a plain chat."""
    cfg = chat_cfg(tmp_path)
    plain = cfg.chat.kinds.plain.model_copy(update={"tools": [*cfg.chat.kinds.plain.tools, "generate_image"]})
    kinds = cfg.chat.kinds.model_copy(update={"plain": plain})
    chat = cfg.chat.model_copy(update={"kinds": kinds})
    tools = cfg.tools.model_copy(update={"image_gen": ImageGenSpec(base_url="http://gen.test/v1")})
    return cfg.model_copy(update={"chat": chat, "tools": tools})


def test_generate_image_surfaces_a_data_image_part(tmp_path: Path) -> None:
    up = ScriptedUpstream(Call("generate_image", {"prompt": "a cat"}), Text("a cat, done"))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "gen.test":  # the gen server, not the engine
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})
        return up(request)

    app = create_app(_cfg(tmp_path), transport=httpx.MockTransport(handler))
    c = TestClient(app)
    reply = c.post(
        "/v1/airlie/chat/turn",
        json={
            "id": "t1",
            "kind": "plain",
            "messages": [{"id": "u1", "role": "user", "parts": [{"type": "text", "text": "draw a cat"}]}],
        },
    )
    assert reply.status_code == 200
    saved = c.get("/v1/airlie/chat/threads/t1").json()
    part = next(p for p in saved["messages"][1]["parts"] if p["type"] == "data-image")
    assert part["data"]["url"] == f"/v1/airlie/uploads/{part['data']['id']}"
