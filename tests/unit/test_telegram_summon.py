"""The summon replies — guest messages and inline queries answered through mock transports on both seams:
no network, and every token here is a fake."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from airlie.serve.telegram.clients import AirlieClient, TelegramBot
from airlie.serve.telegram.handler import Update
from airlie.serve.telegram.store import Account, TelegramStore
from airlie.serve.telegram.summon import (
    article,
    generate,
    handle_chosen,
    handle_guest,
    handle_inline,
    results_button,
)

BOT = "123:abc-token"
"""A fake bot token: the tests spy on payloads through the mock transports."""

SERVE = "http://serve.test"


# ---- fakes ----


def _recording_bot(seen: list[httpx.Request], *, ok: bool = True) -> TelegramBot:
    """A bot whose every reply is `ok` (or refused), with each request recorded for the payload checks."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if not ok:
            return httpx.Response(200, json={"ok": False, "description": "guest query is gone"})
        return httpx.Response(200, json={"ok": True, "result": True})

    return TelegramBot(BOT, transport=httpx.MockTransport(handler))


def _calls(seen: list[httpx.Request]) -> list[tuple[str, dict[str, Any]]]:
    """Each recorded POST as (Bot API method, payload). The token lives in the URL path, so only the
    method segment is kept — a test never sees the token."""
    return [(request.url.path.rsplit("/", 1)[-1], json.loads(request.content)) for request in seen]


def _recording_serve(
    seen: list[httpx.Request], *, events: list[dict[str, Any]] | None = None, status: int = 200
) -> AirlieClient:
    """A serve whose every turn answers as one SSE stream: the events given, then `[DONE]`. A status of
    400 and up is what makes `stream` raise `AirlieHTTP`."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if status >= 400:
            return httpx.Response(status, json={"error": "engine is down"})
        body = "".join(f"data: {json.dumps(event)}\n" for event in (events or [])) + "data: [DONE]\n"
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    return AirlieClient(SERVE, transport=httpx.MockTransport(handler))


def _guest_update(text: str = "hello from the guest") -> Update:
    return Update(
        telegram_user_id="111", chat_id="222", text=text, kind="guest_message", guest_query_id="gq-1"
    )


def _inline_update(query: str = "weather in tel aviv") -> Update:
    return Update(
        telegram_user_id="111",
        chat_id="",
        kind="inline_query",
        inline_query_id="iq-1",
        inline_query_text=query,
    )


def _linked_store(tmp_path: Path) -> TelegramStore:
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_account("111", "u-1", "tok-1")
    return store


def _account() -> Account:
    return Account("111", "u-1", "tok-1")


# ---- article ----


def test_the_article_carries_the_telegram_key_names() -> None:
    made = article("r-1", "T" * 100, "x" * 5000)
    assert made == {
        "type": "article",
        "id": "r-1",
        "title": "T" * 64,
        "input_message_content": {"message_text": "x" * 4096},
    }


def test_the_results_button_is_one_web_app_button() -> None:
    # The API documents InlineQueryResultsButton as text/web_app/start_parameter only; a `type` tag
    # belongs to menu buttons, so sending one risks a refusal for a field that was never accepted.
    assert results_button("https://airlie.test/studio") == {
        "text": "Open airlie",
        "web_app": {"url": "https://airlie.test/studio"},
    }


# ---- generate ----


def test_generate_collects_the_deltas_in_order() -> None:
    seen: list[httpx.Request] = []
    airlie = _recording_serve(
        seen,
        events=[
            {"type": "start"},
            {"type": "text-delta", "delta": "hello "},
            {"type": "text-delta", "delta": "guest"},
        ],
    )

    async def run() -> str:
        return await generate(airlie, _account(), "hi there")

    try:
        assert asyncio.run(run()) == "hello guest"
    finally:
        asyncio.run(airlie.close())
    assert len(seen) == 1, "one summon is one turn"
    assert seen[0].url.path == "/v1/airlie/chat/turn"
    body = json.loads(seen[0].content)
    assert body["id"].startswith("sum-"), "the ephemeral thread is the summon's own"
    assert body["kind"] == "plain"
    message = body["messages"][0]
    assert message["role"] == "user"
    assert message["parts"] == [{"type": "text", "text": "hi there"}]


def test_generate_cuts_the_reply_to_what_telegram_carries() -> None:
    seen: list[httpx.Request] = []
    airlie = _recording_serve(
        seen,
        events=[{"type": "text-delta", "delta": "a" * 3000}, {"type": "text-delta", "delta": "b" * 3000}],
    )

    async def run() -> str:
        return await generate(airlie, _account(), "hi")

    try:
        reply = asyncio.run(run())
    finally:
        asyncio.run(airlie.close())
    assert reply == "a" * 3000 + "b" * 1096
    assert len(reply) == 4096


def test_generate_answers_with_the_error_when_the_turn_fails() -> None:
    seen: list[httpx.Request] = []
    airlie = _recording_serve(
        seen,
        events=[
            {"type": "text-delta", "delta": "half an answer"},
            {"type": "error", "errorText": "engine timeout"},
        ],
    )

    async def run() -> str:
        return await generate(airlie, _account(), "hi")

    try:
        # A half-written answer is not an answer: the error is what the summoner gets.
        assert asyncio.run(run()) == "[error] engine timeout"
    finally:
        asyncio.run(airlie.close())


def test_generate_returns_empty_when_nothing_arrived() -> None:
    seen: list[httpx.Request] = []
    airlie = _recording_serve(seen, events=[{"type": "start"}])

    async def run() -> str:
        return await generate(airlie, _account(), "hi")

    try:
        assert asyncio.run(run()) == ""
    finally:
        asyncio.run(airlie.close())


# ---- handle_guest ----


def test_handle_guest_refuses_when_the_account_is_not_linked(tmp_path: Path) -> None:
    bot_seen: list[httpx.Request] = []
    serve_seen: list[httpx.Request] = []
    bot = _recording_bot(bot_seen)
    airlie = _recording_serve(serve_seen)
    store = TelegramStore(tmp_path / "tg.sqlite")

    async def run() -> None:
        await handle_guest(_guest_update(), bot, airlie, store)

    try:
        asyncio.run(run())
    finally:
        store.close()
        asyncio.run(airlie.close())
        asyncio.run(bot.close())
    assert serve_seen == [], "an unlinked guest never reaches airlie"
    (method, payload) = _calls(bot_seen)[0]
    assert method == "answerGuestQuery"
    assert payload["guest_query_id"] == "gq-1"
    result = payload["result"]
    assert result["type"] == "article"
    assert "link" in result["input_message_content"]["message_text"], "the refusal says how to fix it"


def test_handle_guest_answers_with_the_generated_reply(tmp_path: Path) -> None:
    bot_seen: list[httpx.Request] = []
    serve_seen: list[httpx.Request] = []
    bot = _recording_bot(bot_seen)
    airlie = _recording_serve(serve_seen, events=[{"type": "text-delta", "delta": "the answer"}])
    store = _linked_store(tmp_path)

    async def run() -> None:
        await handle_guest(_guest_update(), bot, airlie, store)

    try:
        asyncio.run(run())
    finally:
        store.close()
        asyncio.run(airlie.close())
        asyncio.run(bot.close())
    (method, payload) = _calls(bot_seen)[0]
    assert method == "answerGuestQuery"
    result = payload["result"]
    assert result["input_message_content"]["message_text"] == "the answer"
    assert result["title"] == "hello from the guest"
    body = json.loads(serve_seen[0].content)
    assert body["id"].startswith("sum-")
    assert body["messages"][0]["parts"][0]["text"] == "hello from the guest"


def test_handle_guest_answers_the_hint_when_the_guest_said_nothing(tmp_path: Path) -> None:
    """A guest message with no words is a name, not a question: the hint article answers it and no
    turn runs, so an empty summon cannot greet the guest back with a reply to nothing."""
    bot_seen: list[httpx.Request] = []
    serve_seen: list[httpx.Request] = []
    bot = _recording_bot(bot_seen)
    airlie = _recording_serve(serve_seen)
    store = _linked_store(tmp_path)

    async def run() -> None:
        await handle_guest(_guest_update(text=""), bot, airlie, store)

    try:
        asyncio.run(run())
    finally:
        store.close()
        asyncio.run(airlie.close())
        asyncio.run(bot.close())
    assert serve_seen == []
    answered = [p for m, p in _calls(bot_seen) if m == "answerGuestQuery"][0]
    assert answered["result"]["id"] == "airlie-hint"


def test_handle_guest_never_raises_when_airlie_is_down(tmp_path: Path) -> None:
    bot_seen: list[httpx.Request] = []
    serve_seen: list[httpx.Request] = []
    bot = _recording_bot(bot_seen)
    airlie = _recording_serve(serve_seen, status=500)
    store = _linked_store(tmp_path)

    async def run() -> None:
        await handle_guest(_guest_update(), bot, airlie, store)  # must not raise

    try:
        asyncio.run(run())
    finally:
        store.close()
        asyncio.run(airlie.close())
        asyncio.run(bot.close())
    (method, payload) = _calls(bot_seen)[0]
    assert method == "answerGuestQuery"
    assert "500" in payload["result"]["input_message_content"]["message_text"], "the short error travels"


def test_handle_guest_never_raises_when_telegram_refuses_the_answer(tmp_path: Path) -> None:
    """Both the reply and the error article come back refused: the summon still ends without raising."""
    bot_seen: list[httpx.Request] = []
    serve_seen: list[httpx.Request] = []
    bot = _recording_bot(bot_seen, ok=False)
    airlie = _recording_serve(serve_seen, events=[{"type": "text-delta", "delta": "the answer"}])
    store = _linked_store(tmp_path)

    async def run() -> None:
        await handle_guest(_guest_update(), bot, airlie, store)  # must not raise

    try:
        asyncio.run(run())
    finally:
        store.close()
        asyncio.run(airlie.close())
        asyncio.run(bot.close())
    assert len(bot_seen) == 2, "the reply, then the error article"


# ---- handle_inline ----


def test_handle_inline_answers_with_one_result_and_the_cache_time(tmp_path: Path) -> None:
    bot_seen: list[httpx.Request] = []
    serve_seen: list[httpx.Request] = []
    bot = _recording_bot(bot_seen)
    airlie = _recording_serve(serve_seen, events=[{"type": "text-delta", "delta": "sunny, 24°"}])
    store = _linked_store(tmp_path)

    async def run() -> None:
        await handle_inline(_inline_update(), bot, airlie, store, cache_time=60)

    try:
        asyncio.run(run())
    finally:
        store.close()
        asyncio.run(airlie.close())
        asyncio.run(bot.close())
    (method, payload) = _calls(bot_seen)[0]
    assert method == "answerInlineQuery"
    assert payload["inline_query_id"] == "iq-1"
    assert payload["cache_time"] == 60
    assert payload["is_personal"] is True, "the answer is one person's: Telegram must not share it"
    assert "next_offset" not in payload, "one result and no pagination: the offset is left out"
    results = payload["results"]
    assert len(results) == 1
    assert results[0]["input_message_content"]["message_text"] == "sunny, 24°"
    body = json.loads(serve_seen[0].content)
    assert body["id"].startswith("sum-")
    assert body["messages"][0]["parts"][0]["text"] == "weather in tel aviv"


def test_handle_inline_caches_for_five_minutes_by_default(tmp_path: Path) -> None:
    bot_seen: list[httpx.Request] = []
    serve_seen: list[httpx.Request] = []
    bot = _recording_bot(bot_seen)
    airlie = _recording_serve(serve_seen, events=[{"type": "text-delta", "delta": "sunny"}])
    store = _linked_store(tmp_path)

    async def run() -> None:
        await handle_inline(_inline_update(), bot, airlie, store)

    try:
        asyncio.run(run())
    finally:
        store.close()
        asyncio.run(airlie.close())
        asyncio.run(bot.close())
    (_, payload) = _calls(bot_seen)[0]
    assert payload["cache_time"] == 300


def test_every_inline_answer_is_personal_so_results_never_cross_users(tmp_path: Path) -> None:
    """An inline answer the bot does not mark personal is cached per query and served to every user
    who asks the same thing. Every path out of handle_inline — refusal, hint, the answer — must carry
    is_personal, or one person's private reply reaches another."""
    bot_seen: list[httpx.Request] = []
    bot = _recording_bot(bot_seen)
    airlie = _recording_serve([], events=[{"type": "text-delta", "delta": "private answer"}])
    linked = _linked_store(tmp_path)
    unlinked = TelegramStore(tmp_path / "other.sqlite")

    async def run() -> None:
        # refusal: an unlinked asker
        await handle_inline(_inline_update(), bot, airlie, unlinked)
        # hint: a mention with no words
        await handle_inline(_inline_update(""), bot, airlie, linked)
        # the answer itself
        await handle_inline(_inline_update("secret question"), bot, airlie, linked)

    try:
        asyncio.run(run())
    finally:
        linked.close()
        unlinked.close()
        asyncio.run(airlie.close())
        asyncio.run(bot.close())
    answers = [payload for method, payload in _calls(bot_seen) if method == "answerInlineQuery"]
    assert len(answers) == 3, "one answer per path: refusal, hint, answer"
    assert all(payload.get("is_personal") is True for payload in answers), (
        "every inline answer must be personal: a cached non-personal result crosses users"
    )


def test_handle_inline_refuses_when_the_account_is_not_linked(tmp_path: Path) -> None:
    bot_seen: list[httpx.Request] = []
    serve_seen: list[httpx.Request] = []
    bot = _recording_bot(bot_seen)
    airlie = _recording_serve(serve_seen)
    store = TelegramStore(tmp_path / "tg.sqlite")

    async def run() -> None:
        await handle_inline(_inline_update(), bot, airlie, store)

    try:
        asyncio.run(run())
    finally:
        store.close()
        asyncio.run(airlie.close())
        asyncio.run(bot.close())
    assert serve_seen == [], "an unlinked asker never reaches airlie"
    (_, payload) = _calls(bot_seen)[0]
    results = payload["results"]
    assert len(results) == 1
    assert "link" in results[0]["input_message_content"]["message_text"]


def test_handle_inline_never_raises_when_airlie_is_down(tmp_path: Path) -> None:
    bot_seen: list[httpx.Request] = []
    serve_seen: list[httpx.Request] = []
    bot = _recording_bot(bot_seen)
    airlie = _recording_serve(serve_seen, status=503)
    store = _linked_store(tmp_path)

    async def run() -> None:
        await handle_inline(_inline_update(), bot, airlie, store)  # must not raise

    try:
        asyncio.run(run())
    finally:
        store.close()
        asyncio.run(airlie.close())
        asyncio.run(bot.close())
    (method, payload) = _calls(bot_seen)[0]
    assert method == "answerInlineQuery"
    assert "503" in payload["results"][0]["input_message_content"]["message_text"]


# ---- the answer window ----


def test_a_mention_only_query_gets_the_hint_and_runs_no_turn(tmp_path: Path) -> None:
    """A name with no words is not a question: the summon answers the hint article and spends no turn,
    so a bare mention cannot greet the person back with a full reply to nothing."""
    serve_seen: list[httpx.Request] = []
    airlie = _recording_serve(serve_seen)
    bot_seen: list[httpx.Request] = []
    bot = _recording_bot(bot_seen)
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_account("111", "u-1", "raw")
    update = Update(
        telegram_user_id="111",
        chat_id="",
        kind="inline_query",
        inline_query_id="iq-1",
        inline_query_text="",
    )

    async def run() -> None:
        await handle_inline(update, bot, airlie, store)

    try:
        asyncio.run(run())
    finally:
        store.close()
        asyncio.run(airlie.close())
        asyncio.run(bot.close())
    assert serve_seen == []
    answered = [p for m, p in _calls(bot_seen) if m == "answerInlineQuery"][0]
    assert answered["results"][0]["id"] == "airlie-hint"


def test_concurrent_retries_of_the_same_summon_share_one_turn_and_one_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A picker that has not resolved re-sends the query. Every copy of one ask must ride the turn
    already in flight, so the private chat receives one delivery, not one per retry."""
    from airlie.serve.telegram import summon

    monkeypatch.setattr(summon, "ANSWER_DEADLINE_S", 0.0)
    serve_seen: list[httpx.Request] = []
    airlie = _recording_serve(serve_seen, events=[{"type": "text-delta", "delta": "pong"}])
    bot_seen: list[httpx.Request] = []
    bot = _recording_bot(bot_seen)
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_account("111", "u-1", "raw")
    summon._INFLIGHT.clear()
    summon._DELIVERIES.clear()

    async def run() -> None:
        await asyncio.gather(
            handle_inline(_inline_update("same ask"), bot, airlie, store),
            handle_inline(_inline_update("same ask"), bot, airlie, store),
        )
        await asyncio.sleep(0.05)  # let the single background delivery finish

    try:
        asyncio.run(run())
    finally:
        store.close()
        asyncio.run(airlie.close())
        asyncio.run(bot.close())
        summon._INFLIGHT.clear()
        summon._DELIVERIES.clear()
    assert len(serve_seen) == 1, "retries of one ask must share a single turn"
    sends = [payload for method, payload in _calls(bot_seen) if method == "sendMessage"]
    assert len(sends) == 1, "one ask must deliver once"


def test_a_turn_that_misses_the_window_answers_thinking_and_delivers_in_the_background(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real engine outlives Telegram's answer window. With the window closed before the turn lands,
    the summon answers the thinking article inside the window and the full reply goes to the private
    chat afterwards, which has no window."""
    from airlie.serve.telegram import summon

    monkeypatch.setattr(summon, "ANSWER_DEADLINE_S", 0.0)
    bot_seen: list[httpx.Request] = []
    bot = _recording_bot(bot_seen)
    airlie = _recording_serve([], events=[{"type": "text-delta", "delta": "pong"}])
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_account("111", "u-1", "raw")

    async def run() -> None:
        await handle_inline(_inline_update(), bot, airlie, store)
        await asyncio.sleep(0.05)  # let the background delivery finish inside the same loop

    try:
        asyncio.run(run())
    finally:
        store.close()
        asyncio.run(airlie.close())
        asyncio.run(bot.close())
    methods = [method for method, _ in _calls(bot_seen)]
    assert "answerInlineQuery" in methods
    answered = [p for m, p in _calls(bot_seen) if m == "answerInlineQuery"][0]
    assert answered["results"][0]["id"] == "airlie-thinking"
    sent = [p for m, p in _calls(bot_seen) if m == "sendMessage"]
    assert sent and sent[0]["text"] == "pong" and sent[0]["chat_id"] == "111"


def test_a_turn_that_lands_inside_the_window_answers_with_it_and_sends_nothing_extra(
    tmp_path: Path,
) -> None:
    bot_seen: list[httpx.Request] = []
    bot = _recording_bot(bot_seen)
    airlie = _recording_serve([], events=[{"type": "text-delta", "delta": "pong"}])
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_account("111", "u-1", "raw")

    async def run() -> None:
        await handle_inline(_inline_update(), bot, airlie, store)

    try:
        asyncio.run(run())
    finally:
        store.close()
        asyncio.run(airlie.close())
        asyncio.run(bot.close())
    answered = [p for m, p in _calls(bot_seen) if m == "answerInlineQuery"][0]
    assert "pong" in answered["results"][0]["input_message_content"]["message_text"]
    assert not [m for m, _ in _calls(bot_seen) if m == "sendMessage"]


# ---- handle_chosen ----


def test_handle_chosen_logs_and_sends_nothing(caplog: pytest.LogCaptureFixture) -> None:
    # The signature carries no outbound seam at all: a chosen result is a receipt, so the only thing
    # this can do is log it.
    update = Update(telegram_user_id="111", chat_id="", kind="chosen_inline_result")
    with caplog.at_level(logging.INFO):
        asyncio.run(handle_chosen(update))
    assert "111" in caplog.text
