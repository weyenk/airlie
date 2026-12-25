"""OpenAI-compatible speech adapter — the second media adapter that talks to a live endpoint.

An OpenAI-compatible TTS server takes text at ``POST {base_url}/audio/speech`` as a JSON body and
answers with the synthesized audio as the response body. That covers OpenAI itself and every local
engine that mimics its wire shape (omlx on the Mac Studio, per docs/integrations/local-gen.md), which
is why a single adapter serves every deployment. The endpoint, key, model and voice travel on the
request rather than on this instance: ``airlie.media.providers`` binds one adapter per provider name
at import time, so an instance cannot hold a per-deployment URL. See ``SpeechRequest``.

Every other adapter in this package except ``openai_transcription`` is still a structural placeholder
(see PROVIDER_ADAPTERS_VERIFICATION_REPORT.md). These two are real because Telegram voice notes are
turned into the model's next message by one, and a Telegram voice reply is turned back into voice by
the other — and a fabricated transcript or voice is worse than a refused call, which is why the other
adapters in these two families raise ``NotImplementedError`` rather than return mock bytes.
"""

from __future__ import annotations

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


def _speech_url(base_url: str) -> str:
    """The speech endpoint under ``base_url``, tolerating a root given with or without ``/v1``.

    Engines are configured by their OpenAI-compatible root, and operators write both
    ``http://host:8000`` and ``http://host:8000/v1``; the wire wants the latter.
    """
    base = base_url.strip().rstrip("/")
    if not base:
        raise ValueError("SpeechRequest.base_url is empty: this adapter has no endpoint to post to")
    if not base.endswith("/v1"):
        base = f"{base}/v1"
    return f"{base}/audio/speech"


def _audio_of(response: httpx.Response, req: SpeechRequest) -> SpeechResult:
    """The synthesized audio out of the reply, or a refusal when the reply is not audio.

    A TTS engine answers with the bytes themselves; a body that is JSON or HTML (a proxy's sign-in
    page, an error wrapped in a 200) would otherwise be uploaded as if it were a voice note. An
    unnamed content type is taken as audio — some engines answer the bytes without naming them.
    """
    if not response.content:
        raise UnusableReply("the engine answered with no audio")
    media_type = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type and not (media_type.startswith("audio/") or media_type == "application/octet-stream"):
        raise UnusableReply(f"the engine's reply is not audio ({media_type})")
    return SpeechResult(audio=response.content, format=req.response_format)


class OpenAISpeechEngine:
    """OpenAI-compatible speech (TTS), and the local engines that answer its wire shape."""

    name = "openai_speech"

    capabilities = MediaCapabilities(
        kinds=frozenset({"speech"}),
        async_generation=False,  # one POST, one voice back — no job to poll
        # opus first: a Telegram voice note has to be OGG/Opus to render as one.
        supported_formats=("opus", "mp3", "aac", "flac", "wav", "pcm"),
    )

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = 120.0,
    ) -> None:
        self._transport = transport
        self._timeout = timeout_s

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """OpenAI does not support image generation in this adapter."""
        raise NotImplementedError("OpenAI speech engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """OpenAI does not support video generation in this adapter."""
        raise NotImplementedError("OpenAI speech engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """POST the text and read the audio back.

        A transport failure or a non-2xx answer raises as httpx raised it: the caller names the endpoint
        in its own message, so nothing is dressed up here.
        """
        body: dict[str, Any] = {"input": req.text, "response_format": req.response_format}
        if req.model.strip():
            body["model"] = req.model.strip()
        if req.voice.strip():
            body["voice"] = req.voice.strip()
        if req.speed is not None:
            body["speed"] = req.speed

        headers = {"Authorization": f"Bearer {req.api_key}"} if req.api_key else {}
        async with httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(self._timeout, connect=10.0),
            transport=self._transport,
        ) as client:
            response = await client.post(_speech_url(req.base_url), json=body)
        response.raise_for_status()
        return _audio_of(response, req)

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """OpenAI does not support transcription in this adapter."""
        raise NotImplementedError("OpenAI speech engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """OpenAI does not support embeddings in this adapter."""
        raise NotImplementedError("OpenAI speech engine does not support embeddings")

    async def health(self) -> bool:
        """Unhealthy by answer, not by probe.

        Reachability belongs to an endpoint, and the endpoint arrives per request — the instance the
        registry holds has none to reach. False is the honest reading of "cannot confirm". Nothing calls
        this today (``task doctor`` probes chat engines, not media adapters).
        """
        return False


# Register the adapter at import time
register(OpenAISpeechEngine())
