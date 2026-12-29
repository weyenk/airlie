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
        return httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [0.1]}, {"index": 1, "embedding": [0.2]}]}
        )

    await _engine(handler).embed(_request(base_url="http://engine:8000"))
    assert seen[0].url.path == "/v1/embeddings"


async def test_a_key_becomes_a_bearer_header_and_an_empty_one_sends_no_header() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [0.1]}, {"index": 1, "embedding": [0.2]}]}
        )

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


async def test_a_truncated_response_is_refused_instead_of_returning_a_partial_result() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1]}]})

    with pytest.raises(UnusableReply):
        await _engine(handler).embed(_request())


async def test_an_extra_response_row_is_refused_instead_of_returning_extra_vectors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 0, "embedding": [0.1]},
                    {"index": 1, "embedding": [0.2]},
                    {"index": 2, "embedding": [0.3]},
                ]
            },
        )

    with pytest.raises(UnusableReply):
        await _engine(handler).embed(_request())


async def test_duplicate_response_indices_are_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 0, "embedding": [0.1]},
                    {"index": 0, "embedding": [0.2]},
                ]
            },
        )

    with pytest.raises(UnusableReply):
        await _engine(handler).embed(_request())


async def test_a_missing_response_index_is_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"data": [{"index": 0, "embedding": [0.1]}, {"embedding": [0.2]}]},
        )

    with pytest.raises(UnusableReply, match="unusable index"):
        await _engine(handler).embed(_request())


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(float("nan"), id="nan"),
        pytest.param(float("inf"), id="positive-infinity"),
        pytest.param(float("-inf"), id="negative-infinity"),
    ],
)
async def test_non_finite_float_vectors_are_refused(value: float) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.dumps({"data": [{"index": 0, "embedding": [value]}]}).encode()
        return httpx.Response(200, content=body, headers={"content-type": "application/json"})

    with pytest.raises(UnusableReply):
        await _engine(handler).embed(_request(input=["pasta"]))


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(float("nan"), id="nan"),
        pytest.param(float("inf"), id="positive-infinity"),
        pytest.param(float("-inf"), id="negative-infinity"),
    ],
)
async def test_non_finite_base64_vectors_are_refused(value: float) -> None:
    packed = base64.b64encode(struct.pack("<f", value)).decode()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": packed}]})

    with pytest.raises(UnusableReply):
        await _engine(handler).embed(_request(input=["pasta"], encoding_format="base64"))


async def test_invalid_base64_is_refused_as_an_unusable_reply() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": "a"}]})

    with pytest.raises(UnusableReply):
        await _engine(handler).embed(_request(input=["pasta"], encoding_format="base64"))


async def test_a_base64_vector_with_a_partial_float_is_refused() -> None:
    packed = base64.b64encode(b"\x00\x00").decode()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": packed}]})

    with pytest.raises(UnusableReply, match="whole number of floats"):
        await _engine(handler).embed(_request(input=["pasta"], encoding_format="base64"))


async def test_a_scalar_input_is_sent_as_a_scalar_and_returns_one_vector() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1]}]})

    result = await _engine(handler).embed(_request(input="pasta"))

    assert json.loads(seen[0].content)["input"] == "pasta"
    assert result.embeddings == [[0.1]]


async def test_a_trailing_slash_does_not_produce_a_double_v1_path() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1]}]})

    await _engine(handler).embed(_request(input=["pasta"], base_url="http://engine:8000/v1/"))

    assert seen[0].url.path == "/v1/embeddings"


@pytest.mark.parametrize("status", [401, 500])
async def test_http_errors_are_raised_without_exposing_the_key(status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": "refused"})

    with pytest.raises(httpx.HTTPStatusError) as exc:
        await _engine(handler).embed(_request(input=["pasta"], api_key="test-secret"))

    assert exc.value.response.status_code == status
    assert "test-secret" not in str(exc.value)


@pytest.mark.parametrize("error_type", [httpx.ReadTimeout, httpx.ConnectError])
async def test_transport_errors_are_not_disguised_as_unusable_replies(error_type) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error_type("boom")

    with pytest.raises(error_type) as exc:
        await _engine(handler).embed(_request(input=["pasta"], api_key="test-secret"))

    assert "test-secret" not in str(exc.value)
