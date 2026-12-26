"""The `generate_image` tool against a scripted gen server: the picture is stored through the UploadStore
and the answer names it; a refused or empty server answer is an error the model can read."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path

import httpx

from airlie.config import load_config
from airlie.config.schema import ImageGenSpec
from airlie.serve.uploads import UploadStore
from airlie.tools.image_gen import GenerateImage
from airlie.tools.protocol import ToolContext

ROOT = Path(__file__).resolve().parents[2]
PNG = b"\x89PNG\r\n\x1a\n" + b"the store sniffs the header, that is all it needs"


def cfg_for(tmp_path: Path, base: str = "http://gen:8001/v1"):
    cfg = load_config(ROOT / "airlie.yaml", ROOT / "no-such-local.yaml")
    return cfg.model_copy(
        deep=True,
        update={"tools": cfg.tools.model_copy(update={"image_gen": ImageGenSpec(base_url=base)})},
    )


def ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(worktree=tmp_path, box=None, box_env={}, role="chat")


def test_a_rendered_picture_is_stored_and_the_answer_names_it(tmp_path: Path) -> None:
    cfg = cfg_for(tmp_path)
    store = UploadStore(tmp_path / "uploads", cfg.chat.attachments)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})

    tool = GenerateImage(cfg, store, "u-1", transport=httpx.MockTransport(handler))
    result = asyncio.run(tool.run({"prompt": "a cat"}, ctx(tmp_path)))
    assert result.ok
    assert json.loads(seen[0].content)["prompt"] == "a cat"
    assert f"{seen[0].url.path}" == "/v1/images/generations"
    assert "/v1/airlie/uploads/" in result.output
    assert list((tmp_path / "uploads").glob("*.json"))  # the picture is on disk, owned by the person


def test_an_unconfigured_server_never_offers_the_tool(tmp_path: Path) -> None:
    cfg = cfg_for(tmp_path, base="")
    store = UploadStore(tmp_path / "uploads", cfg.chat.attachments)
    assert GenerateImage(cfg, store, "u-1").usable is False


def test_a_refused_server_answer_is_an_error_the_model_reads(tmp_path: Path) -> None:
    cfg = cfg_for(tmp_path)
    store = UploadStore(tmp_path / "uploads", cfg.chat.attachments)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "cuda oom"})

    tool = GenerateImage(cfg, store, "u-1", transport=httpx.MockTransport(handler))
    result = asyncio.run(tool.run({"prompt": "a cat"}, ctx(tmp_path)))
    assert result.ok is False and "500" in result.output


def test_an_answer_without_a_picture_is_an_error(tmp_path: Path) -> None:
    cfg = cfg_for(tmp_path)
    store = UploadStore(tmp_path / "uploads", cfg.chat.attachments)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    tool = GenerateImage(cfg, store, "u-1", transport=httpx.MockTransport(handler))
    result = asyncio.run(tool.run({"prompt": "a cat"}, ctx(tmp_path)))
    assert result.ok is False and "b64_json" in result.output
