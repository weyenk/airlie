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
from airlie.tools.image_gen import GenerateImage, reference_uploads, stored_upload_id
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


def test_stored_upload_id_picks_the_id_beside_the_url_not_the_reference() -> None:
    ref, stored = "a" * 32, "b" * 32
    # The edit form names the reference bare and the render beside a url; the first hex id in the text
    # is the reference, which is how the adapter once re-sent the input picture instead of the render.
    edit = (
        f"image edited from reference {ref} and stored: upload {stored} "
        f"at /v1/airlie/uploads/{stored} (image/png, 16 bytes). Describe it in your reply."
    )
    assert stored_upload_id(edit) == stored
    render = (
        f"image rendered and stored: upload {stored} at /v1/airlie/uploads/{stored} (image/png, 9 bytes)."
    )
    assert stored_upload_id(render) == stored
    assert stored_upload_id("no picture here") is None


def seed(store: UploadStore, name: str, data: bytes, owner: str = "u-1") -> str:
    async def chunks():
        yield data

    return asyncio.run(store.save(name, chunks(), owner)).id


def test_reference_uploads_names_the_conversations_pictures_in_order(tmp_path: Path) -> None:
    cfg = cfg_for(tmp_path)
    store = UploadStore(tmp_path / "uploads", cfg.chat.attachments)
    mine = seed(store, "cat.png", PNG)
    theirs = seed(store, "dog.png", PNG, owner="u-2")
    doc = seed(store, "notes.txt", b"hello")
    groups = [
        [{"type": "text", "text": "hi"}],
        [{"type": "airlie_upload", "upload": mine}],
        [{"type": "airlie_upload", "upload": theirs}],
        [{"type": "airlie_upload", "upload": doc}],
        [{"type": "airlie_upload", "upload": "0" * 32}],  # gone
    ]
    found = reference_uploads(groups, store, "u-1")
    assert [u.id for u in found] == [mine]  # the other person's picture, a file and a gone id are not refs


def test_an_edit_sends_the_reference_bytes_to_the_edits_endpoint(tmp_path: Path) -> None:
    cfg = cfg_for(tmp_path)
    store = UploadStore(tmp_path / "uploads", cfg.chat.attachments)
    ref = seed(store, "cat.png", PNG)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})

    refs = reference_uploads([[{"type": "airlie_upload", "upload": ref}]], store, "u-1")
    tool = GenerateImage(cfg, store, "u-1", transport=httpx.MockTransport(handler), references=refs)
    assert ref in tool.description  # the model learns the id here, nowhere else
    result = asyncio.run(tool.run({"prompt": "make it a watercolor", "image": ref}, ctx(tmp_path)))
    assert result.ok and "edited from reference" in result.output
    assert seen[0].url.path == "/v1/images/edits"
    assert seen[0].headers["content-type"].startswith("multipart/form-data")
    assert PNG in seen[0].content


def test_editing_an_attachment_that_is_not_yours_fails(tmp_path: Path) -> None:
    cfg = cfg_for(tmp_path)
    store = UploadStore(tmp_path / "uploads", cfg.chat.attachments)
    theirs = seed(store, "dog.png", PNG, owner="u-2")
    tool = GenerateImage(cfg, store, "u-1", transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    result = asyncio.run(tool.run({"prompt": "x", "image": theirs}, ctx(tmp_path)))
    assert result.ok is False and "someone else" in result.output


def test_editing_an_unknown_id_fails(tmp_path: Path) -> None:
    cfg = cfg_for(tmp_path)
    store = UploadStore(tmp_path / "uploads", cfg.chat.attachments)
    tool = GenerateImage(cfg, store, "u-1", transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    result = asyncio.run(tool.run({"prompt": "x", "image": "0" * 32}, ctx(tmp_path)))
    assert result.ok is False and "no attachment" in result.output


def test_an_answer_without_a_picture_is_an_error(tmp_path: Path) -> None:
    cfg = cfg_for(tmp_path)
    store = UploadStore(tmp_path / "uploads", cfg.chat.attachments)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    tool = GenerateImage(cfg, store, "u-1", transport=httpx.MockTransport(handler))
    result = asyncio.run(tool.run({"prompt": "a cat"}, ctx(tmp_path)))
    assert result.ok is False and "b64_json" in result.output
