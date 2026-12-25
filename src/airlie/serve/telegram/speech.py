"""What a finished reply becomes when the sender spoke: speech the chat hears back.

``telegram.audio.reply`` is the mirror of ``telegram.audio``: the second says which engine turns text
back into a voice note, the first turns the voice note into the model's next message. This module maps
the reply knobs onto a ``SpeechRequest`` — endpoint, model, voice, speed, key — and refuses when a knob
is missing, exactly as ``audio.py`` does for transcription. One engine usually serves both directions
(omlx on the Mac Studio does), so an empty ``reply.base_url`` or ``reply.api_key_env`` inherits the one
``telegram.audio`` carries.

The synthesis itself is the media adapter's — ``openai_speech`` posts ``/v1/audio/speech`` — so a
deployment points the reply at whatever engine serves speech. What stays here is the part that knows
Telegram: the OGG/Opus format a voice note has to be, and the refusal when the engine cannot answer.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Awaitable, Mapping
from typing import cast

import httpx

from airlie.config.schema import TelegramAudioSpec
from airlie.media.providers import get_engine
from airlie.media.types import MediaEngine, SpeechRequest, SpeechResult, UnusableReply

log = logging.getLogger("airlie.telegram.speech")

MAX_SPEECH_CHARS = 3000
"""How much of a reply is spoken. Telegram renders a voice note only up to about 1 MB, and OGG/Opus at
the rates a TTS engine outputs holds a few minutes of speech; a reply longer than this is left as the
text it already is rather than truncated mid-sentence."""


class SpeechRefused(RuntimeError):
    """A reply should have been spoken but nothing can synthesize it; the message names what to configure."""


class VoiceReplies:
    """Maps ``telegram.audio.reply`` onto the media seam, and refuses when it cannot synthesize."""

    def __init__(self, spec: TelegramAudioSpec, env: Mapping[str, str] | None = None) -> None:
        """`env` is where the key is looked up, as in `VoiceNotes`: the adapter passes
        `credential_env`, which carries telegram.env as well as the process environment. None reads the
        process environment alone."""
        self._spec = spec
        self._reply = spec.reply
        self._env = os.environ if env is None else env

    def configured(self) -> bool:
        return bool(self._reply.provider.strip())

    async def speak(self, text: str) -> bytes:
        """The OGG/Opus bytes of `text` spoken, or SpeechRefused saying which knob is missing or what
        the engine answered."""
        provider = self._reply.provider.strip()
        if not provider:
            raise SpeechRefused(
                "voice replies need telegram.audio.reply.provider (see docs/integrations/telegram.md)"
            )
        base_url = self._reply.base_url.strip() or self._spec.base_url.strip()
        if not base_url:
            # No built-in default on purpose, as in audio.py: the reply goes to the operator's own
            # engine, so a missing endpoint is a refusal rather than a call to someone else's API.
            raise SpeechRefused(
                "voice replies need an endpoint: telegram.audio.reply.base_url, or "
                "telegram.audio.base_url, which it inherits"
            )
        engine = get_engine(provider)
        if engine is None:
            raise SpeechRefused(f"telegram.audio.reply.provider '{provider}' has no media adapter")
        api_key_env = self._reply.api_key_env.strip() or self._spec.api_key_env.strip()
        request = SpeechRequest(
            text=text,
            model=self._reply.model,
            voice=self._reply.voice,
            speed=self._reply.speed,
            response_format="opus",  # a Telegram voice note has to be OGG/Opus to render as one
            base_url=base_url,
            api_key=self._env.get(api_key_env, "").strip(),
        )
        try:
            result = await self._speak(engine, request)
        except httpx.HTTPStatusError as e:
            # A 4xx usually means the model or voice name, which the body says and the transport
            # failure message would hide.
            raise SpeechRefused(
                f"the speech engine answered {e.response.status_code}: {e.response.text[:200]}"
            ) from e
        except (httpx.InvalidURL, httpx.UnsupportedProtocol) as e:
            # InvalidURL is not an httpx.HTTPError, so the clause below would let it through.
            raise SpeechRefused(f"telegram.audio.reply.base_url is not a usable http(s) URL ({e})") from e
        except (NotImplementedError, UnusableReply) as e:
            raise SpeechRefused(f"telegram.audio.reply.provider '{provider}' gave no audio: {e}") from e
        except httpx.HTTPError as e:
            raise SpeechRefused(f"the speech engine could not be reached ({type(e).__name__})") from e
        if not result.audio:
            raise SpeechRefused("the speech engine returned nothing for this reply")
        log.info("synthesized %d characters of reply to %d bytes of voice", len(text), len(result.audio))
        return result.audio

    async def _speak(self, engine: MediaEngine, request: SpeechRequest) -> SpeechResult:
        result: object = engine.generate_speech(request)
        if isinstance(result, Awaitable):
            result = await result
        return cast(SpeechResult, result)
