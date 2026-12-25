"""``VoiceReplies``: how ``telegram.audio.reply`` becomes a synthesis request, and what happens when it
cannot become one. The media adapter is replaced here — its own wire is tests/unit/test_openai_speech.py
— so each case pins one decision this module owns: which knob is missing, which environment variable
holds the key, which fields inherit from the inbound side, and which failure text the adapter logs.
"""

from __future__ import annotations

import httpx
import pytest

from airlie.config.schema import TelegramAudioReplySpec, TelegramAudioSpec
from airlie.media.providers import available_providers, load_all_providers
from airlie.media.types import MediaCapabilities, SpeechRequest, SpeechResult, UnusableReply
from airlie.serve.telegram import speech as speech_module
from airlie.serve.telegram.speech import SpeechRefused, VoiceReplies

BASE_URL = "http://engine:8000/v1"

load_all_providers()
KNOWN_SPEAKERS = [name for name in available_providers() if name.endswith("_speech")]


class StubEngine:
    """A media adapter that records what it was asked and answers as the test says."""

    name = "stub_speech"
    capabilities = MediaCapabilities(
        kinds=frozenset({"speech"}), async_generation=False, supported_formats=("opus",)
    )

    def __init__(self, *, audio: bytes = b"OggS\x00\x02opus", error: Exception | None = None):
        self.requests: list[SpeechRequest] = []
        self._audio = audio
        self._error = error

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        self.requests.append(req)
        if self._error is not None:
            raise self._error
        return SpeechResult(audio=self._audio, format=req.response_format)


def spec(**over: object) -> TelegramAudioSpec:
    fields: dict[str, object] = {"provider": "openai_transcription", "base_url": BASE_URL}
    fields.update(over)
    return TelegramAudioSpec(**fields)  # type: ignore[arg-type]


def replies(**over: object) -> TelegramAudioReplySpec:
    fields: dict[str, object] = {"provider": "openai_speech"}
    fields.update(over)
    return TelegramAudioReplySpec(**fields)  # type: ignore[arg-type]


def use(monkeypatch: pytest.MonkeyPatch, engine: StubEngine | None) -> None:
    monkeypatch.setattr(speech_module, "get_engine", lambda name: engine)


def status_error(status: int, body: str) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", f"{BASE_URL}/audio/speech")
    return httpx.HTTPStatusError(
        f"{status}", request=request, response=httpx.Response(status, text=body, request=request)
    )


def test_no_reply_provider_means_not_configured() -> None:
    assert VoiceReplies(spec(reply=replies(provider=""))).configured() is False


def test_a_reply_provider_of_any_name_means_configured() -> None:
    assert VoiceReplies(spec(reply=replies())).configured() is True


async def test_a_reply_with_no_provider_is_refused_naming_the_knob(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use(monkeypatch, StubEngine())

    with pytest.raises(SpeechRefused, match="telegram.audio.reply.provider"):
        await VoiceReplies(spec(reply=replies(provider=""))).speak("the trade cleared")


async def test_a_reply_with_no_endpoint_anywhere_is_refused_rather_than_speaking_to_nowhere(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = StubEngine()
    use(monkeypatch, engine)

    with pytest.raises(SpeechRefused, match="base_url"):
        await VoiceReplies(spec(base_url="", reply=replies())).speak("the trade cleared")

    assert engine.requests == []


async def test_a_provider_name_with_no_adapter_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use(monkeypatch, None)

    with pytest.raises(SpeechRefused, match="kokoro_speech.*no media adapter"):
        await VoiceReplies(spec(reply=replies(provider="kokoro_speech"))).speak("the trade cleared")


async def test_the_text_model_voice_speed_and_format_travel_to_the_adapter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = StubEngine()
    use(monkeypatch, engine)
    monkeypatch.setenv("TTS_KEY", "omlx-key")

    notes = VoiceReplies(
        spec(reply=replies(model="Kokoro-82M-bf16", voice="af_heart", speed=1.05, api_key_env="TTS_KEY"))
    )
    audio = await notes.speak("the trade cleared")

    request = engine.requests[0]
    assert request.text == "the trade cleared"
    assert request.model == "Kokoro-82M-bf16"
    assert request.voice == "af_heart"
    assert request.speed == 1.05
    assert request.response_format == "opus"  # a Telegram voice note has to be OGG/Opus
    assert request.api_key == "omlx-key"
    assert audio == b"OggS\x00\x02opus"


async def test_an_empty_base_url_or_api_key_env_inherits_the_inbound_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = StubEngine()
    use(monkeypatch, engine)
    monkeypatch.setenv("AIRLIE_TELEGRAM_AUDIO_API_KEY", "shared-key")

    # One engine usually serves both directions: omlx transcribes the note and speaks the answer.
    await VoiceReplies(spec(reply=replies())).speak("the trade cleared")

    request = engine.requests[0]
    assert request.base_url == BASE_URL
    assert request.api_key == "shared-key"


async def test_the_replies_own_endpoint_and_key_win_over_the_inbound_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = StubEngine()
    use(monkeypatch, engine)
    monkeypatch.setenv("TTS_KEY", "reply-key")

    await VoiceReplies(spec(reply=replies(base_url="http://tts:9000/v1", api_key_env="TTS_KEY"))).speak(
        "the trade cleared"
    )

    request = engine.requests[0]
    assert request.base_url == "http://tts:9000/v1"
    assert request.api_key == "reply-key"


async def test_a_refused_call_says_what_the_engine_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use(monkeypatch, StubEngine(error=status_error(400, "voice 'alloy' is not served here")))
    monkeypatch.delenv("AIRLIE_TELEGRAM_AUDIO_API_KEY", raising=False)

    with pytest.raises(SpeechRefused) as raised:
        await VoiceReplies(spec(reply=replies()), {}).speak("the trade cleared")

    assert "400" in str(raised.value)
    assert "not served here" in str(raised.value)


async def test_an_unreachable_engine_says_so_rather_than_blaming_the_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = httpx.Request("POST", f"{BASE_URL}/audio/speech")
    use(monkeypatch, StubEngine(error=httpx.ConnectError("refused", request=request)))
    monkeypatch.delenv("AIRLIE_TELEGRAM_AUDIO_API_KEY", raising=False)

    with pytest.raises(SpeechRefused, match="could not be reached.*ConnectError"):
        await VoiceReplies(spec(reply=replies()), {}).speak("the trade cleared")


async def test_an_engine_answer_of_no_audio_is_refused_rather_than_uploaded_as_silence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use(monkeypatch, StubEngine(audio=b""))
    monkeypatch.delenv("AIRLIE_TELEGRAM_AUDIO_API_KEY", raising=False)

    with pytest.raises(SpeechRefused, match="returned nothing"):
        await VoiceReplies(spec(reply=replies()), {}).speak("the trade cleared")


async def test_a_reply_that_is_no_audio_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    use(
        monkeypatch,
        StubEngine(error=UnusableReply("the engine's reply is not audio (text/html)")),
    )
    monkeypatch.delenv("AIRLIE_TELEGRAM_AUDIO_API_KEY", raising=False)

    with pytest.raises(SpeechRefused, match="not audio"):
        await VoiceReplies(spec(reply=replies()), {}).speak("the trade cleared")


@pytest.mark.parametrize("provider", sorted(p for p in KNOWN_SPEAKERS if p != "openai_speech"))
async def test_an_adapter_that_is_not_implemented_is_refused_rather_than_inventing_a_voice(
    provider: str,
) -> None:
    with pytest.raises(SpeechRefused, match=f"{provider}.*not implemented"):
        await VoiceReplies(spec(reply=replies(provider=provider)), {}).speak("the trade cleared")


@pytest.mark.parametrize("base_url", ["http://host:port/v1", "http://[::1/v1", "engine/v1"])
async def test_a_malformed_endpoint_is_refused_naming_the_knob(base_url: str) -> None:
    with pytest.raises(SpeechRefused, match=r"not a usable http\(s\) URL"):
        await VoiceReplies(spec(reply=replies(base_url=base_url)), {}).speak("the trade cleared")
