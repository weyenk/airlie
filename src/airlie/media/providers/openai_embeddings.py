"""OpenAI-compatible embeddings adapter — the second media adapter that talks to a live endpoint.

An OpenAI-shaped embeddings server takes text at ``POST {base_url}/embeddings`` and answers one vector
per input. That covers OpenAI itself and every local engine that mimics its wire shape — oMLX on the
Mac Studio answers exactly this (``docs/integrations/local-gen.md``), which is why a single adapter
serves every deployment. The endpoint, key and model travel on the request rather than on this
instance: ``airlie.media.providers`` binds one adapter per provider name at import time, so an
instance cannot hold a per-deployment URL. See ``EmbeddingRequest``.

Every other adapter in this package is still a structural placeholder (see
PROVIDER_ADAPTERS_VERIFICATION_REPORT.md). This one is real because the companion's memory is
vectorised by it, and a fabricated vector is worse than a refused call — every input would look
equidistant from everything else, so hybrid search would silently rank by noise.
"""

from __future__ import annotations

import base64
import binascii
import math
import struct
from typing import Any

import httpx

from airlie.media.providers import register
from airlie.media.types import (
    EmbeddingRequest,
    EmbeddingResult,
    ImageRequest,
    ImageResult,
    MediaCapabilities,
    SpeechRequest,
    SpeechResult,
    TranscriptionRequest,
    TranscriptionResult,
    UnusableReply,
    VideoRequest,
    VideoResult,
)


def _embeddings_url(base_url: str) -> str:
    """The embeddings endpoint under ``base_url``, tolerating a root given with or without ``/v1``.

    Engines are configured by their OpenAI-compatible root, and operators write both
    ``http://host:8000`` and ``http://host:8000/v1``; the wire wants the latter."""
    base = base_url.strip().rstrip("/")
    if not base:
        raise ValueError("EmbeddingRequest.base_url is empty: this adapter has no endpoint to post to")
    if not base.endswith("/v1"):
        base = f"{base}/v1"
    return f"{base}/embeddings"


def _decode_base64(raw: str) -> list[float]:
    """One ``base64`` embedding: OpenAI packs each as little-endian float32."""
    try:
        data = base64.b64decode(raw)
    except binascii.Error as e:
        raise UnusableReply(f"a base64 embedding is not valid base64: {e}") from e
    if len(data) % 4:
        raise UnusableReply(f"a base64 embedding decoded to {len(data)} bytes, not a whole number of floats")
    vector = list(struct.unpack(f"<{len(data) // 4}f", data))
    if not all(math.isfinite(x) for x in vector):
        raise UnusableReply("a base64 embedding carries a non-finite value")
    return vector


def _result_of(response: httpx.Response, req: EmbeddingRequest) -> EmbeddingResult:
    """The vectors out of the reply, in input order.

    ``data`` is not ordered by the server, so each row's ``index`` decides placement: trusting arrival
    order would pair a vector with the wrong input and no error would surface. The reply must carry
    exactly one row per input — a truncated or extra row is refused, and a row that is not a list of
    finite numbers is refused rather than coerced, because a truncated or NaN vector stored as memory
    is worse than a refused call."""
    body: Any
    try:
        body = response.json()
    except ValueError as e:
        raise UnusableReply("the engine's reply is not JSON") from e
    if not isinstance(body, dict):
        raise UnusableReply("the engine's reply is not an embeddings object")
    rows = body.get("data")
    if not isinstance(rows, list) or not rows:
        raise UnusableReply("the engine returned no embeddings")
    n_inputs = len(req.input) if isinstance(req.input, list) else 1
    ordered: list[list[float]] = [[] for _ in range(n_inputs)]
    for row in rows:
        if not isinstance(row, dict):
            raise UnusableReply("an embeddings row is not an object")
        index = row.get("index")
        if not isinstance(index, int) or not 0 <= index < n_inputs:
            raise UnusableReply(f"an embeddings row carries an unusable index: {index!r}")
        value = row.get("embedding")
        if req.encoding_format == "base64":
            if not isinstance(value, str):
                raise UnusableReply("a base64 embedding row is not a string")
            ordered[index] = _decode_base64(value)
        else:
            if not isinstance(value, list) or not all(isinstance(x, (int, float)) for x in value):
                raise UnusableReply("an embedding row is not a list of numbers")
            vector = [float(x) for x in value]
            if not all(math.isfinite(x) for x in vector):
                raise UnusableReply("an embedding row carries a non-finite value")
            ordered[index] = vector
    if any(not vector for vector in ordered):
        raise UnusableReply("the engine returned fewer embeddings than inputs")
    usage = body.get("usage")
    return EmbeddingResult(
        embeddings=ordered,
        model=str(body.get("model") or req.model),
        usage={k: int(v) for k, v in usage.items() if isinstance(v, int)} if isinstance(usage, dict) else {},
    )


class OpenAIEmbeddingsEngine:
    """OpenAI-compatible embeddings (and the local engines that answer its wire shape)."""

    name = "openai_embeddings"

    capabilities = MediaCapabilities(
        kinds=frozenset({"embedding"}),
        async_generation=False,  # one POST, one vector per input back — no job to poll
    )

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 60.0,
    ) -> None:
        self._transport = transport
        self._timeout = timeout_s

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """OpenAI does not support image generation in this adapter."""
        raise NotImplementedError("OpenAI embeddings engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """OpenAI does not support video generation in this adapter."""
        raise NotImplementedError("OpenAI embeddings engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """OpenAI does not support speech generation in this adapter."""
        raise NotImplementedError("OpenAI embeddings engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """OpenAI does not support transcription in this adapter."""
        raise NotImplementedError("OpenAI embeddings engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """POST the text and read the vectors back, in input order.

        A transport failure or a non-2xx answer raises as httpx raised it: the caller names the endpoint
        in its own message, so nothing is dressed up here."""
        if not req.model.strip():
            # The model is deployment-specific config, not a code default; posting an empty one would
            # only earn an engine 400 that names models nobody configured.
            raise UnusableReply("no embedding model configured: set companion.embeddings.model")
        data: dict[str, Any] = {
            "model": req.model,
            "input": req.input,
            "encoding_format": req.encoding_format,
        }
        headers = {"Authorization": f"Bearer {req.api_key}"} if req.api_key else {}
        async with httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(self._timeout, connect=10.0),
            transport=self._transport,
        ) as client:
            response = await client.post(_embeddings_url(req.base_url), json=data)
        response.raise_for_status()
        return _result_of(response, req)

    async def health(self) -> bool:
        """Unhealthy by answer, not by probe.

        Reachability belongs to an endpoint, and the endpoint arrives per request — the instance the
        registry holds has none to reach. Nothing calls this today (``task doctor`` probes chat engines,
        not media adapters)."""
        return False


# Register the adapter at import time
register(OpenAIEmbeddingsEngine())
