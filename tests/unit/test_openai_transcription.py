"""The OpenAI-compatible transcription adapter's wire shape: what a Whisper-compatible engine is sent
and what comes back from it. ``httpx.MockTransport`` stands in for the engine, so none of this touches a
network. The Telegram-facing mapping of config onto these requests is tests/unit/test_telegram_audio.py.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import httpx
import pytest

from airlie.media.providers.openai_transcription import OpenAITranscriptionEngine
from airlie.media.types import TranscriptionRequest, UnusableReply

ENDPOINT = "http://engine:8000/v1"
AUDIO = b"OggS\x00\x02fake-opus-bytes"

Handler = Callable[[httpx.Request], httpx.Response]


def make_request(**over: object) -> TranscriptionRequest:
    req = TranscriptionRequest(audio=AUDIO, model="parakeet-tdt-0.6b-v3", base_url=ENDPOINT)
    return replace(req, **over)  # type: ignore[type-arg]


def replies(*, json: Any = None, text: str = "", status: int = 200) -> Handler:
    """A handler answering every request with a fresh copy of one reply, since a Response is consumed."""

    def handler(request: httpx.Request) -> httpx.Response:
        if json is not None:
            return httpx.Response(status, json=json)
        return httpx.Response(status, text=text)

    return handler


def transcript(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"text": "pick up milk"})


def engine_that_answers(handler: Handler, sent: list[httpx.Request]) -> OpenAITranscriptionEngine:
    """The adapter with a transport that records what it was asked and answers with `handler`."""

    def seen(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return handler(request)

    return OpenAITranscriptionEngine(transport=httpx.MockTransport(seen))


async def test_it_posts_the_audio_to_the_transcriptions_endpoint() -> None:
    sent: list[httpx.Request] = []

    await engine_that_answers(transcript, sent).transcribe(make_request())

    assert sent[0].method == "POST"
    assert sent[0].url.path == "/v1/audio/transcriptions"


async def test_a_root_given_without_v1_gets_one_and_a_trailing_slash_does_not_double_it() -> None:
    for base_url in ("http://engine:8000", "http://engine:8000/", "http://engine:8000/v1/"):
        sent: list[httpx.Request] = []
        await engine_that_answers(transcript, sent).transcribe(make_request(base_url=base_url))
        assert sent[0].url.path == "/v1/audio/transcriptions"


async def test_an_empty_base_url_says_there_is_no_endpoint_rather_than_posting_nowhere() -> None:
    with pytest.raises(ValueError, match="base_url"):
        await OpenAITranscriptionEngine().transcribe(make_request(base_url=""))


async def test_the_audio_rides_up_as_a_file_part_carried_as_ogg() -> None:
    sent: list[httpx.Request] = []

    await engine_that_answers(transcript, sent).transcribe(make_request())

    body = sent[0].content
    assert sent[0].headers["content-type"].startswith("multipart/form-data")
    assert b'name="file"' in body
    assert b'filename="voice.ogg"' in body
    assert b"audio/ogg" in body
    assert AUDIO in body


async def test_a_filename_that_is_not_ogg_is_not_claimed_as_ogg() -> None:
    sent: list[httpx.Request] = []

    await engine_that_answers(transcript, sent).transcribe(make_request(filename="clip.mp3"))

    body = sent[0].content
    assert b'filename="clip.mp3"' in body
    assert b"audio/ogg" not in body


async def test_the_key_becomes_a_bearer_header() -> None:
    sent: list[httpx.Request] = []

    await engine_that_answers(transcript, sent).transcribe(make_request(api_key="sk-engine"))

    assert sent[0].headers["authorization"] == "Bearer sk-engine"


async def test_no_key_sends_no_authorization_header() -> None:
    sent: list[httpx.Request] = []

    await engine_that_answers(transcript, sent).transcribe(make_request(api_key=""))

    assert "authorization" not in sent[0].headers


async def test_model_language_and_prompt_travel_as_form_fields() -> None:
    sent: list[httpx.Request] = []

    await engine_that_answers(transcript, sent).transcribe(make_request(language="en", prompt="ECFF names"))

    body = sent[0].content
    assert b'name="model"' in body
    assert b"parakeet-tdt-0.6b-v3" in body
    assert b'name="language"' in body
    assert b'name="prompt"' in body
    assert b"ECFF names" in body
    assert b'name="response_format"' in body


async def test_an_engine_that_holds_its_own_default_is_not_sent_a_model() -> None:
    sent: list[httpx.Request] = []

    await engine_that_answers(transcript, sent).transcribe(make_request(model="  "))

    assert b'name="model"' not in sent[0].content


async def test_the_transcript_and_whatever_else_the_engine_read_back_comes_through() -> None:
    verbose = {
        "text": "pick up milk",
        "language": "en",
        "duration": 2.5,
        "segments": [{"text": "pick up milk"}],
    }

    result = await engine_that_answers(replies(json=verbose), []).transcribe(make_request())

    assert result.text == "pick up milk"
    assert result.language == "en"
    assert result.duration_seconds == 2.5
    assert result.segments == [{"text": "pick up milk"}]


async def test_fields_a_plain_json_reply_omits_stay_absent_rather_than_invented() -> None:
    result = await engine_that_answers(replies(json={"text": "hi"}), []).transcribe(make_request())

    assert result.text == "hi"
    assert result.language is None
    assert result.duration_seconds is None
    assert result.segments == []


async def test_an_engine_answering_with_the_bare_transcript_still_counts() -> None:
    result = await engine_that_answers(replies(text="  pick up milk \n"), []).transcribe(make_request())

    assert result.text == "pick up milk"


async def test_an_engine_answering_without_a_transcript_returns_nothing() -> None:
    result = await engine_that_answers(replies(json={"error": "no model named that"}), []).transcribe(
        make_request()
    )

    assert result.text == ""


@pytest.mark.parametrize("status", [400, 401, 503])
async def test_a_refused_request_raises_with_the_status_the_engine_gave(status: int) -> None:
    engine = engine_that_answers(replies(status=status, text="model not found"), [])

    with pytest.raises(httpx.HTTPStatusError) as raised:
        await engine.transcribe(make_request())

    assert raised.value.response.status_code == status


async def test_health_reports_unhealthy_for_an_instance_that_holds_no_endpoint() -> None:
    # The placeholder returned True for every adapter, which made an unconfigured engine look healthy.
    assert await OpenAITranscriptionEngine().health() is False


def test_the_adapter_advertises_the_format_telegram_voice_notes_arrive_in() -> None:
    formats = OpenAITranscriptionEngine().capabilities.supported_formats

    assert "ogg" in formats
    assert "opus" in formats


async def test_a_reply_whose_text_is_null_is_nothing_rather_than_the_word_none() -> None:
    result = await engine_that_answers(replies(json={"text": None}), []).transcribe(make_request())

    assert result.text == ""


async def test_a_transcript_sent_as_a_json_string_loses_its_quotes() -> None:
    result = await engine_that_answers(replies(json="pick up milk"), []).transcribe(make_request())

    assert result.text == "pick up milk"


@pytest.mark.parametrize(
    "reply",
    [
        {"html": "<!doctype html><title>Sign in</title>"},
        {"json": [{"error": "x"}]},
        {"content": b"\x00\x01", "headers": {"content-type": "application/octet-stream"}},
    ],
    ids=["html", "json-list", "bytes"],
)
async def test_a_successful_reply_that_is_no_transcript_is_refused(reply: dict[str, Any]) -> None:
    engine = engine_that_answers(lambda request: httpx.Response(200, **reply), [])

    with pytest.raises(UnusableReply, match="not a transcript"):
        await engine.transcribe(make_request())


@pytest.mark.parametrize(
    ("filename", "mime"),
    [("song.MP3", b"audio/mpeg"), ("memo.m4a", b"audio/mp4"), ("file_1.oga", b"audio/ogg")],
)
async def test_the_media_type_follows_the_extension(filename: str, mime: bytes) -> None:
    sent: list[httpx.Request] = []

    await engine_that_answers(transcript, sent).transcribe(make_request(filename=filename))

    assert b"Content-Type: " + mime in sent[0].content
