"""The embeddings adapter is real, so its wire shape is tested: the URL it posts to, the order it
returns vectors in, and what it refuses. A fabricated vector was this adapter's old behaviour — every
input would have looked equidistant from everything else — so the refusals matter as much as the happy
path."""

from __future__ import annotations

import base64
import json
import struct

import httpx
import pytest

from airlie.media.providers.openai_embeddings import OpenAIEmbeddingsEngine
from airlie.media.types import EmbeddingRequest, UnusableReply


def _engine(handler) -> OpenAIEmbeddingsEngine:
    return OpenAIEmbeddingsEngine(transport=httpx.MockTransport(handler))


def _request(**over) -> EmbeddingRequest:
    base = {"input": ["pasta", "rice"], "model": "embeddinggemma-2", "base_url": "http://engine:8000/v1"}
    return EmbeddingRequest(**{**base, **over})


async def test_it_posts_to_v1_embeddings_and_returns_vectors_in_input_order() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        # arrival order deliberately reversed against each row's index
        return httpx.Response(
            200,
            json={
                "model": "embeddinggemma-2",
                "data": [
                    {"index": 1, "embedding": [0.3, 0.4]},
                    {"index": 0, "embedding": [0.1, 0.2]},
                ],
                "usage": {"prompt_tokens": 4, "total_tokens": 4},
            },
        )

    result = await _engine(handler).embed(_request())
    assert result.embeddings == [[0.1, 0.2], [0.3, 0.4]]
    assert result.usage == {"prompt_tokens": 4, "total_tokens": 4}
    assert seen[0].url.path == "/v1/embeddings"
    assert json.loads(seen[0].content) == {
        "model": "embeddinggemma-2",
        "input": ["pasta", "rice"],
        "encoding_format": "float",
    }


async def test_a_root_written_without_v1_still_reaches_the_endpoint() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1]}]})

    await _engine(handler).embed(_request(base_url="http://engine:8000"))
    assert seen[0].url.path == "/v1/embeddings"


async def test_a_key_becomes_a_bearer_header_and_an_empty_one_sends_no_header() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1]}]})

    await _engine(handler).embed(_request(api_key="tok"))
    assert seen[0].headers["Authorization"] == "Bearer tok"
    await _engine(handler).embed(_request(api_key=""))
    assert "Authorization" not in seen[1].headers


async def test_no_endpoint_is_a_refusal_not_a_silent_no_op() -> None:
    with pytest.raises(ValueError, match="base_url is empty"):
        await _engine(lambda request: httpx.Response(200, json={})).embed(_request(base_url=""))


@pytest.mark.parametrize(
    "body,why",
    [
        ({"data": []}, "no embeddings"),
        ({"data": [{"index": 0, "embedding": "nope"}]}, "not a list of numbers"),
        ({"data": [{"index": 5, "embedding": [0.1]}]}, "unusable index"),
        ({"data": [{"index": 0}]}, "not a list of numbers"),
        ([], "not an embeddings object"),
    ],
)
async def test_a_reply_that_is_not_vectors_is_refused(body, why: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    with pytest.raises(UnusableReply, match=why):
        await _engine(handler).embed(_request())


async def test_base64_vectors_decode_as_little_endian_floats() -> None:
    packed = base64.b64encode(struct.pack("<2f", 0.5, -0.25)).decode()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": packed}]})

    result = await _engine(handler).embed(_request(input=["pasta"], encoding_format="base64"))
    assert result.embeddings == [[0.5, -0.25]]


async def test_an_unconfigured_model_is_refused_before_any_call() -> None:
    """The model is deployment config, not a code default: an empty one must not reach the wire, where
    the engine's 400 would name models nobody configured."""
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1]}]})

    with pytest.raises(UnusableReply, match="no embedding model configured"):
        await _engine(handler).embed(_request(model=""))
    assert not called
