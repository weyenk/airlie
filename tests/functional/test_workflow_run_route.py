"""POST /v1/workflows/<name>/run runs a workflow from `cfg.workflows` with its inputs and returns the
outputs — the execution surface the workflow screen calls. The route's tool node renders through the gen
server (mocked here), so a valid JSON body runs (it is not a 422 from a mis-shaped request model) and the
picture is stored as the caller's, named by an upload url in the output."""

from __future__ import annotations

import base64
from pathlib import Path

import httpx

from airlie.config.schema import ImageGenSpec
from airlie.serve.app import create_app
from airlie.workflow.spec import WorkflowSpec
from tests.support.serve_chat import chat_cfg
from tests.unit.serve_helpers import TestClient

PNG = b"\x89PNG\r\n\x1a\n" + b"the render"


def _cfg(tmp_path: Path):
    cfg = chat_cfg(tmp_path)
    spec = WorkflowSpec(
        title="Text to image",
        inputs=["prompt"],
        nodes={
            "render": {
                "kind": "WORK",
                "tool": "generate_image",
                "args": {"prompt": "{prompt}"},
                "outputs": {"image": "text"},
            }
        },
        outputs=["image"],
    )
    return cfg.model_copy(
        deep=True,
        update={
            "workflows": {"text-to-image": spec},
            "tools": cfg.tools.model_copy(update={"image_gen": ImageGenSpec(base_url="http://gen.test/v1")}),
        },
    )


def _upstream(request: httpx.Request) -> httpx.Response:
    assert request.url.path == "/v1/images/generations"
    return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})


def _app(tmp_path: Path):
    return create_app(_cfg(tmp_path), transport=httpx.MockTransport(_upstream), api_key="k")


def test_the_run_route_runs_a_workflow_and_returns_its_outputs(tmp_path: Path) -> None:
    c = TestClient(_app(tmp_path))
    r = c.post(
        "/v1/workflows/text-to-image/run",
        json={"inputs": {"prompt": "a cat"}},
        headers={"Authorization": "Bearer k"},
    )
    assert r.status_code == 200, r.text
    assert "/v1/airlie/uploads/" in r.json()["outputs"]["image"]


def test_an_unknown_workflow_is_404(tmp_path: Path) -> None:
    c = TestClient(_app(tmp_path))
    r = c.post("/v1/workflows/nope/run", json={"inputs": {}}, headers={"Authorization": "Bearer k"})
    assert r.status_code == 404


def test_an_unauthenticated_call_is_401(tmp_path: Path) -> None:
    c = TestClient(_app(tmp_path))
    r = c.post("/v1/workflows/text-to-image/run", json={"inputs": {"prompt": "a cat"}})
    assert r.status_code == 401
