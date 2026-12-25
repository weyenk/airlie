"""The summon replies — guest messages and inline queries answered through mock transports on both seams:
no network, and every token here is a fake."""

from __future__ import annotations

import asyncio
import json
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
    guest_prompt,
    handle_ask,
    handle_chosen,
    handle_guest,
    handle_inline,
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


# ---- guest context and the slow guest ----


@pytest.mark.parametrize("username", ["airlie_bot", "Other_Bot"])
def test_the_guest_prompt_drops_the_mention_and_quotes_the_reply(username: str) -> None:
    quoted = "first line\nsecond line"
    prompt = guest_prompt(f"@{username.upper()} why @{username}x?", username, quoted)
    assert prompt.startswith(f"why @{username}x?"), "only the bot's own mention is removed"
    assert all(f"> {line}" in prompt for line in quoted.splitlines()) and "untrusted" in prompt
    assert guest_prompt(f"@{username}", username, "") == ""


@pytest.mark.parametrize("inline_message_id", ["im-1", ""])
def test_a_slow_guest_turn_is_edited_into_the_placeholder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inline_message_id: str
) -> None:
    from airlie.serve.telegram import summon

    monkeypatch.setattr(summon, "ANSWER_DEADLINE_S", 0.0)
    bot_seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bot_seen.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"inline_message_id": inline_message_id}})

    async def slow(*_: Any, **__: Any) -> str:
        await asyncio.sleep(0.01)  # outlast the zero window: a mock stream would otherwise land inside it
        return "pong"

    monkeypatch.setattr(summon, "generate", slow)
    bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))
    airlie = _recording_serve([])
    store = _linked_store(tmp_path)
    try:
        asyncio.run(handle_guest(_guest_update(), bot, airlie, store))
    finally:
        store.close()
    first, last = _calls(bot_seen)
    assert first[0] == "answerGuestQuery"
    assert first[1]["result"]["input_message_content"]["message_text"] == summon.PENDING
    if inline_message_id:
        assert last[0] == "editMessageText" and last[1]["inline_message_id"] == inline_message_id
    else:
        assert last[0] == "sendMessage" and last[1]["chat_id"] == "111"


# ---- inline: a card first, the turn when it is sent ----


def _asked(tmp_path: Path, query: str) -> tuple[TelegramStore, str, dict[str, Any]]:
    """Run one inline query through a linked store; the card's token and the answer's payload."""
    seen: list[httpx.Request] = []
    store = _linked_store(tmp_path)
    asyncio.run(handle_inline(_inline_update(query), _recording_bot(seen), store))
    ((_, payload),) = _calls(seen)
    return store, payload["results"][0]["id"], payload


@pytest.mark.parametrize("query", ["weather in tel aviv", "what is 2+2"])
def test_an_inline_query_answers_a_card_and_runs_no_turn(tmp_path: Path, query: str) -> None:
    store, token, payload = _asked(tmp_path, query)
    assert payload["is_personal"] is True and payload["cache_time"] == 0
    (card,) = payload["results"]
    assert query in card["input_message_content"]["message_text"]
    assert card["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"ask:{token}"
    pending = store.confirmation(token)
    assert pending is not None and pending.target == query
    store.close()


@pytest.mark.parametrize(
    "query,linked,result_id", [("", True, "airlie-hint"), ("q", False, "airlie-not-linked")]
)
def test_an_inline_query_with_nothing_to_ask_stores_nothing(
    tmp_path: Path, query: str, linked: bool, result_id: str
) -> None:
    seen: list[httpx.Request] = []
    store = _linked_store(tmp_path) if linked else TelegramStore(tmp_path / "tg.sqlite")
    asyncio.run(handle_inline(_inline_update(query), _recording_bot(seen), store))
    ((_, payload),) = _calls(seen)
    assert payload["results"][0]["id"] == result_id and payload["is_personal"] is True
    store.close()


@pytest.mark.parametrize("by_tap", [True, False])
def test_the_sent_card_is_answered_exactly_once(tmp_path: Path, by_tap: bool) -> None:
    store, token, _ = _asked(tmp_path, "weather in tel aviv")
    bot_seen: list[httpx.Request] = []
    serve_seen: list[httpx.Request] = []
    bot = _recording_bot(bot_seen)
    airlie = _recording_serve(serve_seen, events=[{"type": "text-delta", "delta": "sunny"}])
    chosen = Update(
        telegram_user_id="111",
        chat_id="",
        kind="chosen_inline_result",
        chosen_result_id=token,
        inline_message_id="im-1",
    )
    tap = Update(
        telegram_user_id="111",
        chat_id="",
        kind="callback_query",
        callback_id="cb-1",
        callback_data=f"ask:{token}",
        inline_message_id="im-1",
    )

    async def run() -> None:
        first, second = (tap, chosen) if by_tap else (chosen, tap)
        for update in (first, second):
            handler = handle_ask if update is tap else handle_chosen
            await handler(update, bot, airlie, store)

    asyncio.run(run())
    store.close()
    assert len(serve_seen) == 1
    ((_, edit),) = [c for c in _calls(bot_seen) if c[0] == "editMessageText"]
    assert edit["inline_message_id"] == "im-1" and "sunny" in json.dumps(edit)


def test_someone_elses_tap_runs_nothing(tmp_path: Path) -> None:
    store, token, _ = _asked(tmp_path, "private question")
    store.save_account("222", "u-2", "tok-2")
    serve_seen: list[httpx.Request] = []
    tap = Update(
        telegram_user_id="222",
        chat_id="",
        kind="callback_query",
        callback_id="cb-1",
        callback_data=f"ask:{token}",
        inline_message_id="im-1",
    )
    asyncio.run(handle_ask(tap, _recording_bot([]), _recording_serve(serve_seen), store))
    assert serve_seen == [] and store.confirmation(token) is not None
    store.close()
