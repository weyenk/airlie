"""``VoiceNotes``: how ``telegram.audio`` becomes a transcription request, and what a sender is told
when it cannot become one. The media adapter is replaced here — its own wire is
tests/unit/test_openai_transcription.py — so each case pins one decision this module owns: which knob is
missing, which environment variable holds the key, and which failure text reaches the person on Telegram.
"""

from __future__ import annotations

import httpx
import pytest

from airlie.config.schema import TelegramAudioSpec
from airlie.media.providers import available_providers, load_all_providers
from airlie.media.types import MediaCapabilities, TranscriptionRequest, TranscriptionResult, UnusableReply
from airlie.serve.telegram import audio as audio_module
from airlie.serve.telegram.audio import VoiceNotes, VoiceRefused

BASE_URL = "http://engine:8000/v1"

load_all_providers()
KNOWN_TRANSCRIBERS = [name for name in available_providers() if name.endswith("_transcription")]


class StubEngine:
    """A media adapter that records what it was asked and answers as the test says."""

    name = "stub_transcription"
    capabilities = MediaCapabilities(
        kinds=frozenset({"transcription"}), async_generation=False, supported_formats=("ogg",)
    )

    def __init__(
        self,
        *,
        text: str = "pick up milk",
        language: str | None = "en",
        error: Exception | None = None,
    ):
        self.requests: list[TranscriptionRequest] = []
        self._text = text
        self._language = language
        self._error = error

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        self.requests.append(req)
        if self._error is not None:
            raise self._error
        return TranscriptionResult(text=self._text, language=self._language)


def spec(**over: object) -> TelegramAudioSpec:
    fields: dict[str, object] = {"provider": "openai_transcription", "model": "parakeet-tdt-0.6b-v3"}
    fields.update(over)
    return TelegramAudioSpec(**fields)  # type: ignore[arg-type]


def use(monkeypatch: pytest.MonkeyPatch, engine: StubEngine | None) -> None:
    monkeypatch.setattr(audio_module, "get_engine", lambda name: engine)


def status_error(status: int, body: str) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", f"{BASE_URL}/audio/transcriptions")
    return httpx.HTTPStatusError(
        f"{status}", request=request, response=httpx.Response(status, text=body, request=request)
    )


def test_no_provider_means_not_configured() -> None:
    assert VoiceNotes(spec(provider="")).configured() is False


def test_a_provider_of_any_name_means_configured() -> None:
    assert VoiceNotes(spec()).configured() is True


async def test_a_voice_note_with_no_provider_is_refused_naming_the_knob(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use(monkeypatch, StubEngine())

    with pytest.raises(VoiceRefused, match="telegram.audio.provider"):
        await VoiceNotes(spec(provider="")).transcribe(b"OggS", name="voice.ogg")


async def test_a_provider_with_no_endpoint_is_refused_rather_than_sending_audio_elsewhere(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = StubEngine()
    use(monkeypatch, engine)

    with pytest.raises(VoiceRefused, match="telegram.audio.base_url"):
        await VoiceNotes(spec(base_url="")).transcribe(b"OggS", name="voice.ogg")

    assert engine.requests == []


async def test_a_provider_name_with_no_adapter_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use(monkeypatch, None)

    with pytest.raises(VoiceRefused, match="whisper_transcription.*no media adapter"):
        await VoiceNotes(spec(provider="whisper_transcription", base_url=BASE_URL)).transcribe(
            b"OggS", name="voice.ogg"
        )


async def test_the_endpoint_model_and_filename_the_sender_sent_travel_to_the_adapter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = StubEngine()
    use(monkeypatch, engine)
    monkeypatch.delenv("AIRLIE_TELEGRAM_AUDIO_API_KEY", raising=False)

    await VoiceNotes(spec(base_url=BASE_URL)).transcribe(b"OggS\x00\x02bytes", name="voice.ogg")

    request = engine.requests[0]
    assert request.base_url == BASE_URL
    assert request.model == "parakeet-tdt-0.6b-v3"
    assert request.filename == "voice.ogg"
    assert request.audio == b"OggS\x00\x02bytes"
    assert request.api_key == ""


async def test_the_key_comes_from_the_environment_variable_the_config_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = StubEngine()
    use(monkeypatch, engine)
    monkeypatch.setenv("STUDIO_STT_KEY", "omlx-key")

    notes = VoiceNotes(spec(base_url=BASE_URL, api_key_env="STUDIO_STT_KEY"))

    await notes.transcribe(b"OggS", name="voice.ogg")

    assert engine.requests[0].api_key == "omlx-key"


async def test_the_transcript_reaches_the_handler_stripped_and_with_its_language(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use(monkeypatch, StubEngine(text="\n  pick up milk  \n", language="en"))
    monkeypatch.delenv("AIRLIE_TELEGRAM_AUDIO_API_KEY", raising=False)

    transcript = await VoiceNotes(spec(base_url=BASE_URL)).transcribe(b"OggS", name="voice.ogg")

    assert transcript.text == "pick up milk"
    assert transcript.language == "en"


async def test_an_engine_answer_of_nothing_is_refused_rather_than_passing_on_an_empty_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use(monkeypatch, StubEngine(text="   "))
    monkeypatch.delenv("AIRLIE_TELEGRAM_AUDIO_API_KEY", raising=False)

    with pytest.raises(VoiceRefused, match="returned nothing"):
        await VoiceNotes(spec(base_url=BASE_URL)).transcribe(b"OggS", name="voice.ogg")


async def test_a_refused_call_says_what_the_engine_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use(monkeypatch, StubEngine(error=status_error(400, "model 'parakeet' is not served here")))
    monkeypatch.delenv("AIRLIE_TELEGRAM_AUDIO_API_KEY", raising=False)

    with pytest.raises(VoiceRefused) as raised:
        await VoiceNotes(spec(base_url=BASE_URL)).transcribe(b"OggS", name="voice.ogg")

    assert "400" in str(raised.value)
    assert "not served here" in str(raised.value)


async def test_an_unreachable_engine_says_so_rather_than_blaming_the_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = httpx.Request("POST", f"{BASE_URL}/audio/transcriptions")
    use(monkeypatch, StubEngine(error=httpx.ConnectError("refused", request=request)))
    monkeypatch.delenv("AIRLIE_TELEGRAM_AUDIO_API_KEY", raising=False)

    with pytest.raises(VoiceRefused, match="could not be reached.*ConnectError"):
        await VoiceNotes(spec(base_url=BASE_URL)).transcribe(b"OggS", name="voice.ogg")


async def test_the_key_is_looked_up_in_the_environment_the_adapter_hands_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = StubEngine()
    use(monkeypatch, engine)
    monkeypatch.delenv("AIRLIE_TELEGRAM_AUDIO_API_KEY", raising=False)

    notes = VoiceNotes(spec(base_url=BASE_URL), {"AIRLIE_TELEGRAM_AUDIO_API_KEY": "from-file\n"})
    await notes.transcribe(b"OggS", name="voice.ogg")

    assert engine.requests[0].api_key == "from-file"


@pytest.mark.parametrize("provider", sorted(p for p in KNOWN_TRANSCRIBERS if p != "openai_transcription"))
async def test_an_adapter_that_is_not_implemented_is_refused_rather_than_inventing_words(
    provider: str,
) -> None:
    with pytest.raises(VoiceRefused, match=f"{provider}.*not implemented"):
        await VoiceNotes(spec(provider=provider, base_url=BASE_URL), {}).transcribe(b"OggS", name="voice.ogg")


async def test_a_reply_that_is_no_transcript_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    use(monkeypatch, StubEngine(error=UnusableReply("the engine's reply is not a transcript (text/html)")))

    with pytest.raises(VoiceRefused, match="not a transcript"):
        await VoiceNotes(spec(base_url=BASE_URL), {}).transcribe(b"OggS", name="voice.ogg")


@pytest.mark.parametrize("base_url", ["http://host:port/v1", "http://[::1/v1", "engine/v1"])
async def test_a_malformed_endpoint_is_refused_naming_the_knob(base_url: str) -> None:
    with pytest.raises(VoiceRefused, match="telegram.audio.base_url"):
        await VoiceNotes(spec(base_url=base_url), {}).transcribe(b"OggS", name="voice.ogg")
