"""OpenAI-compatible transcription adapter — the one media adapter that talks to a live endpoint.

A Whisper-compatible server takes audio at ``POST {base_url}/audio/transcriptions`` as a multipart body
and answers with the transcript. That covers OpenAI itself and every local engine that mimics its wire
shape (omlx on the Mac Studio, per docs/integrations/local-gen.md), which is why a single adapter serves
every deployment. The endpoint, key and model travel on the request rather than on this instance:
``airlie.media.providers`` binds one adapter per provider name at import time, so an instance cannot
hold a per-deployment URL. See ``TranscriptionRequest``.

Every other adapter in this package except ``openai_speech`` is still a structural placeholder (see
PROVIDER_ADAPTERS_VERIFICATION_REPORT.md). These two are real because Telegram voice notes are turned
into the model's next message by one, and a Telegram voice reply is turned back into voice by the
other — and a fabricated transcript or voice is worse than a refused call, which is why the other
adapters in these two families raise ``NotImplementedError`` rather than return mock bytes.
"""

from __future__ import annotations

from pathlib import PurePosixPath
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

_MIME_BY_SUFFIX = {
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".mpga": "audio/mpeg",
    ".mpeg": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".wav": "audio/wav",
    ".webm": "audio/webm",
    ".flac": "audio/flac",
}


def _transcriptions_url(base_url: str) -> str:
    """The transcriptions endpoint under ``base_url``, tolerating a root given with or without ``/v1``.

    Engines are configured by their OpenAI-compatible root, and operators write both
    ``http://host:8000`` and ``http://host:8000/v1``; the wire wants the latter.
    """
    base = base_url.strip().rstrip("/")
    if not base:
        raise ValueError("TranscriptionRequest.base_url is empty: this adapter has no endpoint to post to")
    if not base.endswith("/v1"):
        base = f"{base}/v1"
    return f"{base}/audio/transcriptions"


def _file_part(req: TranscriptionRequest) -> dict[str, tuple[str, bytes, str]]:
    """The audio as the ``file`` part. Its name carries the format for servers that sniff the extension."""
    name = req.filename.strip() or "voice.ogg"
    mime = _MIME_BY_SUFFIX.get(PurePosixPath(name).suffix.lower(), "application/octet-stream")
    return {"file": (name, req.audio, mime)}


def _result_of(response: httpx.Response, req: TranscriptionRequest) -> TranscriptionResult:
    """The transcript out of the reply. Fields a ``json`` reply omits stay absent, not invented.

    Some local engines answer with the bare transcript whatever ``response_format`` asks for, so a JSON
    string or a ``text/plain`` body counts as one. Any other body (a proxy's HTML page, a JSON list) is
    refused: it would otherwise be read as what the speaker said.
    """
    media_type = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    body: Any
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, str):
        return TranscriptionResult(text=body.strip(), language=req.language)
    if not isinstance(body, dict):
        if media_type != "text/plain":
            raise UnusableReply(f"the engine's reply is not a transcript ({media_type or 'no content type'})")
        return TranscriptionResult(text=response.text.strip(), language=req.language)
    text = body.get("text")
    language = body.get("language")
    duration = body.get("duration")
    segments = body.get("segments")
    return TranscriptionResult(
        text=text if isinstance(text, str) else "",
        language=language if isinstance(language, str) else req.language,
        duration_seconds=float(duration) if isinstance(duration, (int, float)) else None,
        segments=segments if isinstance(segments, list) else [],
    )


class OpenAITranscriptionEngine:
    """OpenAI-compatible transcription (Whisper, and the local engines that answer its wire shape)."""

    name = "openai_transcription"

    capabilities = MediaCapabilities(
        kinds=frozenset({"transcription"}),
        async_generation=False,  # one POST, one transcript back — no job to poll
        # ogg/opus first: the voice notes Telegram sends are OGG/Opus.
        supported_formats=("ogg", "opus", "mp3", "mp4", "m4a", "mpeg", "mpga", "wav", "webm", "flac"),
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
        raise NotImplementedError("OpenAI transcription engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """OpenAI does not support video generation in this adapter."""
        raise NotImplementedError("OpenAI transcription engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """OpenAI does not support speech generation in this adapter."""
        raise NotImplementedError("OpenAI transcription engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """POST the audio and read the transcript back.

        A transport failure or a non-2xx answer raises as httpx raised it: the caller names the endpoint
        in its own message, so nothing is dressed up here.
        """
        data: dict[str, str] = {"response_format": req.response_format}
        if req.model.strip():
            data["model"] = req.model.strip()
        if req.language:
            data["language"] = req.language
        if req.prompt:
            data["prompt"] = req.prompt

        headers = {"Authorization": f"Bearer {req.api_key}"} if req.api_key else {}
        async with httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(self._timeout, connect=10.0),
            transport=self._transport,
        ) as client:
            response = await client.post(_transcriptions_url(req.base_url), files=_file_part(req), data=data)
        response.raise_for_status()
        return _result_of(response, req)

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """OpenAI does not support embeddings in this adapter."""
        raise NotImplementedError("OpenAI transcription engine does not support embeddings")

    async def health(self) -> bool:
        """Unhealthy by answer, not by probe.

        Reachability belongs to an endpoint, and the endpoint arrives per request — the instance the
        registry holds has none to reach. The placeholder returned True for every adapter, which made an
        unconfigured engine look healthy; False is the honest reading of "cannot confirm". Nothing calls
        this today (``task doctor`` probes chat engines, not media adapters).
        """
        return False


# Register the adapter at import time
register(OpenAITranscriptionEngine())
