"""The companion's vectorisation seam: what it posts, what it refuses, and what it leaves
unmade. The prefixes are EmbeddingGemma's — the engine's wire schema has no task-prefix field,
so these strings are the only place the two sides are distinguished, and a mix-up would silently
degrade recall rather than fail."""

from __future__ import annotations

import json

import httpx
import pytest

from airlie.companion.embeddings import Embedder, query_prefix, stored_prefix
from airlie.config.schema import CompanionEmbeddingsSpec
from airlie.media.types import UnusableReply


def _spec(**over) -> CompanionEmbeddingsSpec:
    base = {
        "base_url": "http://engine:8000/v1",
        "model": "Embedded",
        "dims": 3,
        "api_key_env": "OMLX_KEY",
        "timeout_s": 10.0,
    }
    return CompanionEmbeddingsSpec(**{**base, **over})


def _embedder(handler, **over) -> Embedder:
    return Embedder(_spec(**over), {"OMLX_KEY": "secret"}, transport=httpx.MockTransport(handler))


def test_the_prefixes_are_the_two_sides_of_the_card() -> None:
    assert query_prefix("pasta night") == "task: search result | query: pasta night"
    assert stored_prefix("Noah is vegetarian.\nPrefers the morning swim.") == (
        "title: Noah is vegetarian. | text: Noah is vegetarian.\nPrefers the morning swim."
    )
    # The title is the first line, capped — a note without one gets an empty title, not a crash.
    assert stored_prefix("x" * 200).startswith("title: " + "x" * 80 + " | text: ")
    assert stored_prefix("").startswith("title:  | text: ")


async def test_an_empty_base_url_leaves_vectors_unmade_rather_than_fabricated() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no endpoint is configured; nothing may be posted")

    embedder = Embedder(_spec(base_url="  "), {}, transport=httpx.MockTransport(handler))
    assert embedder.configured is False
    assert await embedder.embed(["a note"], query=True) is None


async def test_embed_prepends_the_query_prefix_and_returns_vectors_in_order() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        # arrival order deliberately reversed against each row's index
        return httpx.Response(
            200,
            json={
                "model": "Embedded",
                "data": [
                    {"index": 1, "embedding": [0.3, 0.4, 0.5]},
                    {"index": 0, "embedding": [0.1, 0.2, 0.3]},
                ],
            },
        )

    vectors = await _embedder(handler).embed(["first", "second"], query=True)
    assert vectors == [[0.1, 0.2, 0.3], [0.3, 0.4, 0.5]]
    body = json.loads(seen[0].content)
    assert body["input"] == [query_prefix("first"), query_prefix("second")]
    assert body["model"] == "Embedded"
    assert seen[0].headers["Authorization"] == "Bearer secret"


async def test_the_stored_side_gets_the_title_prefix_and_no_key_sends_no_header() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}]})

    embedder = Embedder(_spec(api_key_env=""), {}, transport=httpx.MockTransport(handler))
    assert await embedder.embed(["Noah is vegetarian"], query=False) == [[0.1, 0.2, 0.3]]
    assert json.loads(seen[0].content)["input"] == [stored_prefix("Noah is vegetarian")]
    assert "authorization" not in seen[0].headers


async def test_a_width_other_than_dims_is_refused_not_stored() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.2]}]})

    with pytest.raises(UnusableReply, match="companion.embeddings.dims"):
        await _embedder(handler).embed(["a note"])


async def test_an_empty_model_is_a_refusal_naming_the_config() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("an empty model must never reach the wire")

    with pytest.raises(UnusableReply, match="companion.embeddings.model"):
        await _embedder(handler, model="").embed(["a note"])
