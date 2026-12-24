"""What a voice note becomes before the turn runs: a transcript the model reads like typed text.

Telegram's OGG/Opus voice bytes arrive here, and this module turns ``telegram.audio`` into a
``TranscriptionRequest``: the endpoint, the model name, the key read out of the environment under the
configured variable, and the refusal when a knob is missing. The wire call is the media adapter's —
``openai_transcription`` posts ``/v1/audio/transcriptions`` — so a deployment points
``telegram.audio.base_url`` at whatever engine serves transcription (omlx on the Mac Studio, per
docs/integrations/local-gen.md). What stays in this module is the part that knows Telegram: which
failure a sender is told about, and what the model sees when the engine answered.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass
from typing import cast

import httpx

from airlie.config.schema import TelegramAudioSpec
from airlie.media.providers import get_engine
from airlie.media.types import MediaEngine, TranscriptionRequest, TranscriptionResult, UnusableReply

log = logging.getLogger("airlie.telegram.audio")


class VoiceRefused(RuntimeError):
    """A voice note arrived but nothing can transcribe it; the message names what to configure."""


@dataclass(frozen=True)
class VoiceTranscript:
    text: str
    language: str | None = None


class VoiceNotes:
    """Maps ``telegram.audio`` onto the media seam, and refuses in the sender's terms when it cannot."""

    def __init__(self, spec: TelegramAudioSpec, env: Mapping[str, str] | None = None) -> None:
        """`env` is where the key is looked up: the adapter passes `credential_env`, which carries
        telegram.env as well as the process environment. None reads the process environment alone."""
        self._spec = spec
        self._env = os.environ if env is None else env

    def configured(self) -> bool:
        return bool(self._spec.provider.strip())

    async def transcribe(self, audio: bytes, *, name: str) -> VoiceTranscript:
        """The transcript, or VoiceRefused saying which knob is missing or what the engine answered."""
        provider = self._spec.provider.strip()
        if not provider:
            raise VoiceRefused("voice notes need telegram.audio.provider (see docs/integrations/telegram.md)")
        base_url = self._spec.base_url.strip()
        if not base_url:
            # No built-in default on purpose: the whole point is that audio goes to the operator's own
            # engine, so a missing endpoint is a refusal rather than a call to someone else's API.
            raise VoiceRefused(
                "voice notes need telegram.audio.base_url (the OpenAI-compatible transcription endpoint)"
            )
        engine = get_engine(provider)
        if engine is None:
            raise VoiceRefused(f"telegram.audio.provider '{provider}' has no media adapter")
        request = TranscriptionRequest(
            audio=audio,
            model=self._spec.model,
            language=None,
            prompt=None,
            base_url=base_url,
            api_key=self._env.get(self._spec.api_key_env, "").strip(),
            filename=name,
        )
        try:
            result = await self._transcribe(engine, request)
        except httpx.HTTPStatusError as e:
            # A 4xx usually means the model name or the audio shape, which the body says and the
            # transport failure message would hide.
            raise VoiceRefused(
                f"the transcription engine answered {e.response.status_code}: {e.response.text[:200]}"
            ) from e
        except (httpx.InvalidURL, httpx.UnsupportedProtocol) as e:
            # InvalidURL is not an httpx.HTTPError, so the clause below would let it through.
            raise VoiceRefused(f"telegram.audio.base_url is not a usable http(s) URL ({e})") from e
        except (NotImplementedError, UnusableReply) as e:
            raise VoiceRefused(f"telegram.audio.provider '{provider}' gave no transcript: {e}") from e
        except httpx.HTTPError as e:
            raise VoiceRefused(f"the transcription engine could not be reached ({type(e).__name__})") from e
        if not result.text.strip():
            raise VoiceRefused("the transcription engine returned nothing for this voice note")
        log.info("transcribed %d bytes of voice to %d characters", len(audio), len(result.text.strip()))
        return VoiceTranscript(result.text.strip(), result.language)

    async def _transcribe(self, engine: MediaEngine, request: TranscriptionRequest) -> TranscriptionResult:
        result: object = engine.transcribe(request)
        if isinstance(result, Awaitable):
            result = await result
        return cast(TranscriptionResult, result)
