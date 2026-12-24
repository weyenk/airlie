"""What a voice note becomes before the turn runs: a transcript the model reads like typed text.

The adapter downloads Telegram's OGG/Opus voice file and hands the bytes to an OpenAI-compatible
`/v1/audio/transcriptions` endpoint through the media provider registry, so a deployment points
`telegram.audio` at whatever engine serves transcription (omlx on the Mac Studio, per
docs/integrations/local-gen.md). No provider adapter is trusted to hold the endpoint: the registry
lookup finds the adapter by name, and this module owns the wire call, the key, and the refusal when
nothing is configured.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import cast

import httpx

from airlie.config.schema import TelegramAudioSpec
from airlie.media.providers import get_engine
from airlie.media.types import MediaEngine, TranscriptionRequest, TranscriptionResult

log = logging.getLogger("airlie.telegram.audio")


class VoiceRefused(RuntimeError):
    """A voice note arrived but nothing can transcribe it; the message names what to configure."""


@dataclass(frozen=True)
class VoiceTranscript:
    text: str
    language: str | None = None


class VoiceNotes:
    """Transcribes downloaded voice bytes through the media provider seam. One configured engine, one
    wire shape: `TranscriptionRequest` in, a `VoiceTranscript` out."""

    def __init__(self, spec: TelegramAudioSpec, *, transport: httpx.AsyncBaseTransport | None = None):
        self._spec = spec
        self._transport = transport

    def configured(self) -> bool:
        return bool(self._spec.provider.strip())

    async def transcribe(self, audio: bytes, *, name: str) -> VoiceTranscript:
        """The transcript, or VoiceRefused saying which knob is missing."""
        provider = self._spec.provider.strip()
        if not provider:
            raise VoiceRefused("voice notes need telegram.audio.provider (see docs/integrations/telegram.md)")
        engine = get_engine(provider)
        if engine is None:
            raise VoiceRefused(f"telegram.audio.provider '{provider}' has no media adapter")
        try:
            result = await self._transcribe(engine, audio, name)
        except httpx.HTTPError as e:
            raise VoiceRefused(f"the transcription engine could not be reached ({type(e).__name__})") from e
        if not result.text.strip():
            raise VoiceRefused("the transcription engine returned nothing for this voice note")
        return VoiceTranscript(result.text.strip(), result.language)

    async def _transcribe(self, engine: MediaEngine, audio: bytes, name: str) -> TranscriptionResult:
        request = TranscriptionRequest(audio=audio, model=self._spec.model, language=None, prompt=None)
        result: object = engine.transcribe(request)
        if isinstance(result, Awaitable):
            result = await result
        return cast(TranscriptionResult, result)
