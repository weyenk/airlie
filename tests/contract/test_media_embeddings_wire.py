"""Consumer-side wire contract for the OpenAI-compatible embeddings API.

This is the repo's local ``httpx.MockTransport`` pattern, not a Pact provider-verification or
Can-I-Deploy claim; this checkout has no Pact toolchain.
"""

from __future__ import annotations

import base64
import json
import struct
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from airlie.media.providers.openai_embeddings import OpenAIEmbeddingsEngine
from airlie.media.types import EmbeddingRequest

EMBEDDINGS = "/v1/embeddings"


def make(
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[OpenAIEmbeddingsEngine, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    engine = OpenAIEmbeddingsEngine(transport=httpx.MockTransport(record))
    return engine, seen


def _request(**over: Any) -> EmbeddingRequest:
    base: dict[str, Any] = {
        "input": ["pasta", "rice"],
        "model": "Embedded",
        "base_url": "http://engine.test/v1",
    }
    return EmbeddingRequest(**{**base, **over})


async def test_float_embeddings_wire_contract() -> None:
    engine, seen = make(
        lambda _request: httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0.3, 0.4]},
                    {"index": 0, "embedding": [0.1, 0.2]},
                ]
            },
        )
    )

    result = await engine.embed(_request())

    assert seen[0].method == "POST"
    assert seen[0].url.path == EMBEDDINGS
    assert json.loads(seen[0].content) == {
        "model": "Embedded",
        "input": ["pasta", "rice"],
        "encoding_format": "float",
    }
    assert result.embeddings == [[0.1, 0.2], [0.3, 0.4]]


async def test_base64_embeddings_wire_contract() -> None:
    packed = base64.b64encode(struct.pack("<2f", 0.5, -0.25)).decode()
    engine, seen = make(
        lambda _request: httpx.Response(200, json={"data": [{"index": 0, "embedding": packed}]})
    )

    result = await engine.embed(_request(input=["pasta"], encoding_format="base64"))

    assert json.loads(seen[0].content) == {
        "model": "Embedded",
        "input": ["pasta"],
        "encoding_format": "base64",
    }
    assert result.embeddings == [[0.5, -0.25]]


async def test_bearer_header_is_optional() -> None:
    engine, seen = make(
        lambda _request: httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1]}]})
    )

    await engine.embed(_request(input=["pasta"], api_key="test-token"))
    await engine.embed(_request(input=["pasta"], api_key=""))

    assert seen[0].headers["Authorization"] == "Bearer test-token"
    assert "Authorization" not in seen[1].headers


@pytest.mark.parametrize("status", [401, 500])
async def test_http_error_status_is_raised_without_exposing_the_key(status: int) -> None:
    engine, _ = make(lambda _request: httpx.Response(status))

    with pytest.raises(httpx.HTTPStatusError) as exc:
        await engine.embed(_request(input=["pasta"], api_key="test-secret"))

    assert exc.value.response.status_code == status
    assert "test-secret" not in str(exc.value)
