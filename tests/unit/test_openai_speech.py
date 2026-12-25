"""The OpenAI-compatible speech adapter's wire shape: what an OpenAI-compatible TTS engine is sent
and what comes back from it. ``httpx.MockTransport`` stands in for the engine, so none of this touches a
network. The Telegram-facing mapping of config onto these requests is tests/unit/test_telegram_speech.py.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace

import httpx
import pytest

from airlie.media.providers.openai_speech import OpenAISpeechEngine
from airlie.media.types import SpeechRequest, UnusableReply

ENDPOINT = "http://engine:8000/v1"
OPUS = b"OggS\x00\x02fake-opus-bytes"

Handler = Callable[[httpx.Request], httpx.Response]


def make_request(**over: object) -> SpeechRequest:
    req = SpeechRequest(
        text="the trade cleared", model="Kokoro-82M-bf16", base_url=ENDPOINT, response_format="opus"
    )
    return replace(req, **over)  # type: ignore[type-arg]


def audio_reply(*, content: bytes = OPUS, content_type: str = "audio/opus", status: int = 200) -> Handler:
    """A handler answering every request with the audio bytes (or what stands in for them)."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=content, headers={"content-type": content_type})

    return handler


def engine_that_answers(handler: Handler, sent: list[httpx.Request]) -> OpenAISpeechEngine:
    """The adapter with a transport that records what it was asked and answers with `handler`."""

    def seen(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return handler(request)

    return OpenAISpeechEngine(transport=httpx.MockTransport(seen))


async def test_it_posts_the_text_to_the_speech_endpoint() -> None:
    sent: list[httpx.Request] = []

    await engine_that_answers(audio_reply(), sent).generate_speech(make_request())

    assert sent[0].method == "POST"
    assert sent[0].url.path == "/v1/audio/speech"


async def test_a_root_given_without_v1_gets_one_and_a_trailing_slash_does_not_double_it() -> None:
    for base_url in ("http://engine:8000", "http://engine:8000/", "http://engine:8000/v1/"):
        sent: list[httpx.Request] = []
        await engine_that_answers(audio_reply(), sent).generate_speech(make_request(base_url=base_url))
        assert sent[0].url.path == "/v1/audio/speech"


async def test_an_empty_base_url_says_there_is_no_endpoint_rather_than_posting_nowhere() -> None:
    with pytest.raises(ValueError, match="base_url"):
        await OpenAISpeechEngine().generate_speech(make_request(base_url=""))


async def test_the_text_model_voice_speed_and_format_ride_as_a_json_body() -> None:
    sent: list[httpx.Request] = []

    await engine_that_answers(audio_reply(), sent).generate_speech(make_request(voice="af_heart", speed=1.05))

    assert sent[0].headers["content-type"].startswith("application/json")
    assert json.loads(sent[0].content) == {
        "input": "the trade cleared",
        "model": "Kokoro-82M-bf16",
        "voice": "af_heart",
        "speed": 1.05,
        "response_format": "opus",
    }


async def test_a_model_voice_or_speed_left_unset_is_not_sent_rather_than_invented() -> None:
    sent: list[httpx.Request] = []

    await engine_that_answers(audio_reply(), sent).generate_speech(
        make_request(model="  ", voice="", speed=None)
    )

    assert set(json.loads(sent[0].content)) == {"input", "response_format"}


async def test_the_key_becomes_a_bearer_header() -> None:
    sent: list[httpx.Request] = []

    await engine_that_answers(audio_reply(), sent).generate_speech(make_request(api_key="omlx-key"))

    assert sent[0].headers["authorization"] == "Bearer omlx-key"


async def test_no_key_sends_no_authorization_header() -> None:
    sent: list[httpx.Request] = []

    await engine_that_answers(audio_reply(), sent).generate_speech(make_request(api_key=""))

    assert "authorization" not in sent[0].headers


async def test_the_audio_comes_back_as_the_result_untouched() -> None:
    result = await engine_that_answers(audio_reply(), []).generate_speech(make_request())

    assert result.audio == OPUS
    assert result.format == "opus"


@pytest.mark.parametrize("status", [400, 401, 503])
async def test_a_refused_request_raises_with_the_status_the_engine_gave(status: int) -> None:
    engine = engine_that_answers(audio_reply(status=status, content=b"model not found"), [])

    with pytest.raises(httpx.HTTPStatusError) as raised:
        await engine.generate_speech(make_request())

    assert raised.value.response.status_code == status


async def test_health_reports_unhealthy_for_an_instance_that_holds_no_endpoint() -> None:
    # The placeholder returned True for every adapter, which made an unconfigured engine look healthy.
    assert await OpenAISpeechEngine().health() is False


def test_the_adapter_advertises_the_format_a_telegram_voice_note_must_arrive_in() -> None:
    formats = OpenAISpeechEngine().capabilities.supported_formats

    assert "opus" in formats


@pytest.mark.parametrize(
    ("content", "content_type"),
    [
        (b'{"error": "voice not found"}', "application/json"),
        (b"<!doctype html><title>Sign in</title>", "text/html"),
        (b"voice not found", "text/plain"),
    ],
    ids=["json", "html", "text"],
)
async def test_a_successful_reply_that_is_no_audio_is_refused(content: bytes, content_type: str) -> None:
    engine = engine_that_answers(
        lambda request: httpx.Response(200, content=content, headers={"content-type": content_type}), []
    )

    with pytest.raises(UnusableReply, match="not audio"):
        await engine.generate_speech(make_request())


async def test_an_empty_reply_is_refused_rather_than_uploaded_as_silence() -> None:
    engine = engine_that_answers(lambda request: httpx.Response(200, content=b""), [])

    with pytest.raises(UnusableReply, match="no audio"):
        await engine.generate_speech(make_request())


async def test_a_reply_with_no_content_type_is_still_taken_as_audio() -> None:
    # Some engines answer the bytes without naming them; the bytes are the answer either way.
    engine = engine_that_answers(lambda request: httpx.Response(200, content=OPUS), [])

    result = await engine.generate_speech(make_request())

    assert result.audio == OPUS
