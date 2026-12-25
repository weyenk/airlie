"""The bot-to-bot guards and the managed-bot lifecycle, driven by fake transports only — no network.

Every token here is fake. The caplog assertions carry the rule that matters most: a managed-bot
token is a credential and never reaches a log record or a sent message."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from airlie.config.schema import TelegramBot2BotSpec, TelegramManagedSpec
from airlie.serve.telegram.bot2bot import guard, handle, reset_for_human
from airlie.serve.telegram.clients import AirlieClient, TelegramBot
from airlie.serve.telegram.handler import Update
from airlie.serve.telegram.managed import answer_owner, command, handle_created, request
from airlie.serve.telegram.markdown import telegram_markdown
from airlie.serve.telegram.store import Account, ManagedBot, TelegramStore

BOT = "123:fake-adapter-token"
MANAGED = "999:fake-managed-token"


@pytest.fixture()
def store(tmp_path: Path) -> Iterator[TelegramStore]:
    s = TelegramStore(tmp_path / "tg.sqlite")
    s.save_account("111", "u-owner", "owner-token")  # the managed-bot owner is a linked person
    yield s
    s.close()


OWNER = Account("111", "u-owner", "owner-token")


def _bot_message(message_id: int = 10, **fields: Any) -> Update:
    """A message another bot sent: an allowlisted sender, in a chat, with its own id."""
    base: dict[str, Any] = {
        "telegram_user_id": "999",
        "chat_id": "222",
        "text": "ping",
        "sender_is_bot": True,
        "sender_username": "helper",
        "message_id": message_id,
    }
    base.update(fields)
    return Update(**base)


def _b2b(**fields: Any) -> TelegramBot2BotSpec:
    defaults: dict[str, Any] = {"allowed_bots": ["helper"]}
    defaults.update(fields)
    return TelegramBot2BotSpec(**defaults)


def _managed(**fields: Any) -> TelegramManagedSpec:
    defaults: dict[str, Any] = {"enabled": True}
    defaults.update(fields)
    return TelegramManagedSpec(**defaults)


def _call(request: httpx.Request) -> tuple[str, dict[str, Any]]:
    """One recorded POST as (Bot API method, payload). The token lives in the URL path, so only the
    method segment is kept — a test never sees a token."""
    return (request.url.path.rsplit("/", 1)[-1], json.loads(request.content))


def _calls(seen: list[httpx.Request]) -> list[tuple[str, dict[str, Any]]]:
    return [_call(request) for request in seen]


@contextlib.contextmanager
def _recording(result: Any = True) -> Iterator[tuple[list[httpx.Request], TelegramBot]]:
    """A bot whose every reply is ok, with each request recorded for the payload assertions."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True, "result": result})

    bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))
    try:
        yield seen, bot
    finally:
        asyncio.run(bot.close())


@contextlib.contextmanager
def _airlie(reply: str = "pong", status: int = 200) -> Iterator[tuple[list[httpx.Request], AirlieClient]]:
    """An airlie serve whose turn answers with one text-delta and [DONE], or with `status`."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if status >= 400:
            return httpx.Response(status, text="boom")
        event = json.dumps({"type": "text-delta", "delta": reply})
        content = f"data: {event}\n\ndata: [DONE]\n\n".encode()
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=content)

    client = AirlieClient("http://airlie.test", transport=httpx.MockTransport(handler))
    try:
        yield seen, client
    finally:
        asyncio.run(client.close())


def _spy_temp_bots(
    monkeypatch: pytest.MonkeyPatch, seen: list[httpx.Request]
) -> tuple[list[tuple[str, float]], list[int]]:
    """Swap managed.TelegramBot for one that records its construction and never touches the
    network; returns the (token, timeout) pairs it was built with and the close count."""
    built: list[tuple[str, float]] = []
    closed: list[int] = []

    class Spy(TelegramBot):
        def __init__(self, token: str, *, timeout: float = 30.0) -> None:
            built.append((token, timeout))

            def handler(request: httpx.Request) -> httpx.Response:
                seen.append(request)
                return httpx.Response(200, json={"ok": True, "result": True})

            super().__init__(token, transport=httpx.MockTransport(handler), timeout=timeout)

        async def close(self) -> None:
            closed.append(1)
            await super().close()

    monkeypatch.setattr("airlie.serve.telegram.managed.TelegramBot", Spy)
    return built, closed


# ---- guard: the refusal order, one case each ----


def test_guard_refuses_a_human_sender(store: TelegramStore) -> None:
    ok, reason = asyncio.run(guard(store, _bot_message(sender_is_bot=False), _b2b(), 0.0))
    assert (ok, reason) == (False, "not a bot")


def test_guard_refuses_a_bot_that_is_not_allowlisted(store: TelegramStore) -> None:
    ok, reason = asyncio.run(guard(store, _bot_message(sender_username="random"), _b2b(), 0.0))
    assert (ok, reason) == (False, "not allowlisted")


def test_guard_refuses_every_bot_when_the_allowlist_is_empty(store: TelegramStore) -> None:
    ok, reason = asyncio.run(guard(store, _bot_message(), _b2b(allowed_bots=[]), 0.0))
    assert (ok, reason) == (False, "not allowlisted")


def test_the_allowlist_ignores_case(store: TelegramStore) -> None:
    ok, reason = asyncio.run(guard(store, _bot_message(sender_username="Helper"), _b2b(), 0.0))
    assert (ok, reason) == (True, "")


def test_guard_refuses_a_replayed_message_id(store: TelegramStore) -> None:
    store.mark_seen("222", 10)
    ok, reason = asyncio.run(guard(store, _bot_message(message_id=10), _b2b(), 0.0))
    assert (ok, reason) == (False, "replay")


def test_the_same_message_id_in_another_chat_is_not_a_replay(store: TelegramStore) -> None:
    """Message ids are per-chat: chat 222's 10 being seen must not refuse chat 333's 10."""
    store.mark_seen("222", 10)
    ok, reason = asyncio.run(guard(store, _bot_message(message_id=10, chat_id="333"), _b2b(), 0.0))
    assert (ok, reason) == (True, "")


def test_guard_stops_at_the_first_refusal(store: TelegramStore) -> None:
    """The order is the contract: an unallowlisted bot is refused as such even when its message
    is also a replay."""
    store.mark_seen("222", 10)
    update = _bot_message(message_id=10, sender_username="random")
    ok, reason = asyncio.run(guard(store, update, _b2b(), 0.0))
    assert (ok, reason) == (False, "not allowlisted")


def test_guard_refuses_at_the_rate_cap(store: TelegramStore) -> None:
    cfg = _b2b(max_replies_per_hour=1)
    first, _ = asyncio.run(guard(store, _bot_message(message_id=1), cfg, 0.0))
    assert first is True
    ok, reason = asyncio.run(guard(store, _bot_message(message_id=2), cfg, 10.0))
    assert (ok, reason) == (False, "rate")


def test_guard_refuses_at_the_depth_cap(store: TelegramStore) -> None:
    cfg = _b2b(max_depth=2)
    store.bump_depth("222")
    store.bump_depth("222")
    ok, reason = asyncio.run(guard(store, _bot_message(), cfg, 0.0))
    assert (ok, reason) == (False, "depth")


def test_guard_refuses_when_bot_to_bot_is_disabled(store: TelegramStore) -> None:
    ok, reason = asyncio.run(guard(store, _bot_message(), _b2b(enabled=False), 0.0))
    assert (ok, reason) == (False, "disabled")


def test_the_allow_path_marks_the_message_seen(store: TelegramStore) -> None:
    ok, reason = asyncio.run(guard(store, _bot_message(message_id=77), _b2b(), 0.0))
    assert (ok, reason) == (True, "")
    assert store.seen("222", 77) is True


# ---- reset_for_human ----


def test_reset_for_human_clears_the_chat_depth(store: TelegramStore) -> None:
    store.bump_depth("222")
    store.bump_depth("222")
    asyncio.run(reset_for_human(store, "222"))
    assert store.depth_of("222") == 0


# ---- handle ----


def test_handle_sends_nothing_when_refused(store: TelegramStore) -> None:
    update = _bot_message(sender_is_bot=False)
    with _recording() as (seen, bot), _airlie() as (airlie_seen, airlie):
        asyncio.run(handle(update, bot, airlie, store, None, _b2b(), 0.0))
    assert seen == [] and airlie_seen == [], "a refused message is answered with silence"
    assert store.depth_of("222") == 0


def test_handle_refuses_an_unlinked_sender_before_bumping_depth(
    store: TelegramStore, caplog: pytest.LogCaptureFixture
) -> None:
    with _recording() as (seen, bot), _airlie() as (airlie_seen, airlie), caplog.at_level(logging.DEBUG):
        asyncio.run(handle(_bot_message(), bot, airlie, store, None, _b2b(), 0.0))
    assert seen == [] and airlie_seen == []
    assert store.depth_of("222") == 0, "the unlinked refusal happens before any depth bump"
    assert "unlinked" in caplog.text


def test_handle_answers_an_allowed_message(store: TelegramStore) -> None:
    store.save_account("999", "u-1", "tok-1")
    account = Account("999", "u-1", "tok-1")
    with _recording() as (seen, bot), _airlie(reply="pong") as (airlie_seen, airlie):
        asyncio.run(handle(_bot_message(), bot, airlie, store, account, _b2b(), 0.0))
    method, payload = _call(seen[0])
    assert method == "sendMessage"
    assert payload["chat_id"] == "222"
    assert payload["text"] == telegram_markdown("pong")
    turn_method, turn_body = _call(airlie_seen[0])
    assert turn_method == "turn"
    assert turn_body["id"].startswith("b2b-"), "the ephemeral thread names itself bot-to-bot"
    assert turn_body["kind"] == "plain"
    assert turn_body["messages"][0]["parts"][0]["text"] == "ping"
    assert airlie_seen[0].headers["Authorization"] == "Bearer tok-1", "the sender's own credential"
    assert store.seen("222", 10) is True
    assert store.depth_of("222") == 1


def test_handle_replies_in_the_topic_the_message_asked_in(store: TelegramStore) -> None:
    """A bot message that landed in a forum topic gets its answer in that topic, not in General."""
    store.save_account("999", "u-1", "tok-1")
    with _recording() as (seen, bot), _airlie(reply="pong") as (airlie_seen, airlie):
        asyncio.run(handle(_bot_message(message_thread_id=9), bot, airlie, store, None, _b2b(), 0.0))
    payload = _call(seen[0])[1]
    assert payload["chat_id"] == "222"
    assert payload["message_thread_id"] == 9


def test_handle_drops_the_topic_when_topics_are_off(store: TelegramStore) -> None:
    store.save_account("999", "u-1", "tok-1")
    with _recording() as (seen, bot), _airlie(reply="pong") as (airlie_seen, airlie):
        asyncio.run(
            handle(
                _bot_message(message_thread_id=9),
                bot,
                airlie,
                store,
                None,
                _b2b(),
                0.0,
                topics_enabled=False,
            )
        )
    payload = _call(seen[0])[1]
    assert "message_thread_id" not in payload


def test_handle_falls_back_to_the_stored_account(store: TelegramStore) -> None:
    store.save_account("999", "u-1", "tok-1")
    with _recording() as (seen, bot), _airlie(reply="pong") as (airlie_seen, airlie):
        asyncio.run(handle(_bot_message(), bot, airlie, store, None, _b2b(), 0.0))
    assert airlie_seen[0].headers["Authorization"] == "Bearer tok-1"
    assert _call(seen[0])[1]["text"] == telegram_markdown("pong")


def test_handle_stays_silent_when_airlie_fails(
    store: TelegramStore, caplog: pytest.LogCaptureFixture
) -> None:
    store.save_account("999", "u-1", "tok-1")
    with (
        _recording() as (seen, bot),
        _airlie(status=500) as (airlie_seen, airlie),
        caplog.at_level(logging.DEBUG),
    ):
        asyncio.run(handle(_bot_message(), bot, airlie, store, None, _b2b(), 0.0))
    assert seen == [], "a failed turn sends nothing"
    assert "bot-to-bot reply failed" in caplog.text


# ---- request: the button ----


def test_request_offers_the_managed_bot_button() -> None:
    update = Update(telegram_user_id="111", chat_id="222")
    with _recording() as (seen, bot):
        offered = asyncio.run(request(update, bot, _managed()))
    assert offered is True
    method, payload = _call(seen[0])
    assert method == "sendMessage"
    markup = json.loads(payload["reply_markup"])
    # request_managed_bot is a KeyboardButton field: a reply keyboard, not an inline one.
    button = markup["keyboard"][0][0]
    assert button["text"] == "Create managed bot"
    assert button["request_managed_bot"] == {"request_id": 1, "suggested_name": "airlie-agent"}


def test_request_is_politely_refused_when_disabled() -> None:
    update = Update(telegram_user_id="111", chat_id="222")
    with _recording() as (seen, bot):
        offered = asyncio.run(request(update, bot, _managed(enabled=False)))
    assert offered is False
    method, payload = _call(seen[0])
    assert method == "sendMessage"
    assert "reply_markup" not in payload, "no button while the feature is off"


# ---- handle_created ----


def test_handle_created_stores_the_token_and_never_prints_it(
    store: TelegramStore, caplog: pytest.LogCaptureFixture
) -> None:
    update = Update(
        kind="managed_bot",
        telegram_user_id="111",
        chat_id="",
        managed_bot_id=999,
        bot_username="helper_bot",
    )
    with _recording(result=MANAGED) as (seen, bot), caplog.at_level(logging.DEBUG):
        asyncio.run(handle_created(update, bot, store))
    row = store.get_managed("111")
    assert row is not None
    assert row.token == MANAGED
    assert row.bot_username == "helper_bot"
    assert row.bot_id == 999, "the token methods act for the managed bot, not the owner"
    methods = [method for method, _ in _calls(seen)]
    assert methods == ["getManagedBotToken", "sendMessage"]
    assert _call(seen[0])[1] == {"user_id": 999}
    dm = json.loads(seen[1].content)
    assert dm["chat_id"] == "111"
    assert MANAGED not in dm["text"]
    assert "/managedbot" in dm["text"]
    assert MANAGED not in caplog.text


def test_handle_created_says_so_when_the_update_carries_no_bot_id(store: TelegramStore) -> None:
    """The token methods refuse the owner's id with "user is not a bot"; an update without the bot's
    own id gets a plain explanation instead of a refused call."""
    update = Update(kind="managed_bot", telegram_user_id="111", chat_id="")
    with _recording() as (seen, bot):
        asyncio.run(handle_created(update, bot, store))
    methods = {method for method, _ in _calls(seen)}
    assert methods == {"sendMessage"}
    assert "no bot id" in json.loads(seen[0].content)["text"]
    assert store.get_managed("111") is None


def test_handle_created_refuses_when_one_is_already_stored(store: TelegramStore) -> None:
    store.save_managed("111", "helper_bot", "old-token")
    update = Update(kind="managed_bot", telegram_user_id="111", chat_id="")
    with _recording() as (seen, bot):
        asyncio.run(handle_created(update, bot, store))
    methods = {method for method, _ in _calls(seen)}
    assert methods == {"sendMessage"}, "the token is never asked for twice"
    assert "already" in json.loads(seen[0].content)["text"].lower()


def test_handle_created_is_silent_when_the_same_bot_arrives_twice(store: TelegramStore) -> None:
    """Telegram can deliver one creation as both the managed_bot update and the managed_bot_created
    receipt. The second arrival of the same bot must store nothing and say nothing: a second receipt
    reads as an error for a creation that is fine."""
    update = Update(
        kind="managed_bot",
        telegram_user_id="111",
        chat_id="",
        managed_bot_id=999,
        bot_username="helper_bot",
    )
    with _recording(result=MANAGED) as (seen, bot):
        asyncio.run(handle_created(update, bot, store))
        asyncio.run(
            handle_created(
                Update(
                    kind="managed_bot_created",
                    telegram_user_id="111",
                    chat_id="111",
                    managed_bot_id=999,
                    bot_username="helper_bot",
                ),
                bot,
                store,
            )
        )  # the receipt of the same creation
    row = store.get_managed("111")
    assert row is not None and row.bot_id == 999
    methods = [method for method, _ in _calls(seen)]
    assert methods == ["getManagedBotToken", "sendMessage"], "one creation, one token, one receipt"


# ---- command: list ----


def test_managedbot_lists_the_owner_row_without_a_username(store: TelegramStore) -> None:
    store.save_managed("111", "", MANAGED)
    update = Update(telegram_user_id="111", chat_id="222")
    with _recording() as (seen, bot):
        handled = asyncio.run(command(update, OWNER, [], bot, store, _managed()))
    assert handled is True
    text = json.loads(seen[0].content)["text"]
    assert text == telegram_markdown("owner 111 bot @(unknown)")
    assert MANAGED not in text


def test_managedbot_lists_the_username_when_known(store: TelegramStore) -> None:
    store.save_managed("111", "helper_bot", MANAGED)
    update = Update(telegram_user_id="111", chat_id="222")
    with _recording() as (seen, bot):
        handled = asyncio.run(command(update, OWNER, [], bot, store, _managed()))
    assert handled is True
    text = json.loads(seen[0].content)["text"]
    assert text == telegram_markdown("owner 111 bot @helper_bot")


def test_managedbot_offers_the_create_button_when_nothing_is_stored(store: TelegramStore) -> None:
    """A bare /managedbot with no row is the entry point to the flow, not a dead end: the reply
    carries the request_managed_bot button."""
    update = Update(telegram_user_id="111", chat_id="222")
    with _recording() as (seen, bot):
        handled = asyncio.run(command(update, OWNER, [], bot, store, _managed()))
    assert handled is True
    payload = json.loads(seen[0].content)
    markup = json.loads(payload["reply_markup"])
    # request_managed_bot lives on KeyboardButton: a reply keyboard, not an inline one.
    button = markup["keyboard"][0][0]
    assert button["request_managed_bot"]["request_id"] == 1


def test_managedbot_says_none_when_the_feature_is_off(store: TelegramStore) -> None:
    update = Update(telegram_user_id="111", chat_id="222")
    with _recording() as (seen, bot):
        handled = asyncio.run(command(update, OWNER, [], bot, store, _managed(enabled=False)))
    assert handled is True
    assert json.loads(seen[0].content)["text"] == telegram_markdown(
        "Managed bots are not enabled on this adapter."
    )


# ---- command: rotate ----


def test_rotate_needs_the_feature_enabled(store: TelegramStore) -> None:
    store.save_managed("111", "", "old-token")
    update = Update(telegram_user_id="111", chat_id="222")
    with _recording() as (seen, bot):
        handled = asyncio.run(command(update, OWNER, ["rotate"], bot, store, _managed(enabled=False)))
    assert handled is True
    methods = {method for method, _ in _calls(seen)}
    assert "replaceManagedBotToken" not in methods
    assert json.loads(seen[0].content)["text"] == telegram_markdown(
        "Managed bots are not enabled on this adapter."
    )


def test_rotate_replaces_the_stored_token(store: TelegramStore, caplog: pytest.LogCaptureFixture) -> None:
    store.save_managed("111", "helper_bot", "old-token", 999)
    update = Update(telegram_user_id="111", chat_id="222")
    with _recording(result="999:fresh-token") as (seen, bot), caplog.at_level(logging.DEBUG):
        handled = asyncio.run(command(update, OWNER, ["rotate"], bot, store, _managed()))
    assert handled is True
    replace, payload = _call(seen[0])
    assert replace == "replaceManagedBotToken"
    assert payload == {"user_id": 999}
    row = store.get_managed("111")
    assert row is not None
    assert row.token == "999:fresh-token"
    assert row.bot_username == "helper_bot", "a rotation keeps the row's username"
    confirm = json.loads(seen[1].content)["text"]
    assert "999:fresh-token" not in confirm
    assert "999:fresh-token" not in caplog.text


def test_rotate_without_a_stored_bot_says_so(store: TelegramStore) -> None:
    update = Update(telegram_user_id="111", chat_id="222")
    with _recording() as (seen, bot):
        handled = asyncio.run(command(update, OWNER, ["rotate"], bot, store, _managed()))
    assert handled is True
    methods = {method for method, _ in _calls(seen)}
    assert methods == {"sendMessage"}


# ---- command: access ----


def test_access_sets_the_restriction(store: TelegramStore) -> None:
    store.save_managed("111", "", MANAGED, 999)
    update = Update(telegram_user_id="111", chat_id="222")
    with _recording() as (seen, bot):
        handled_on = asyncio.run(command(update, OWNER, ["access", "on"], bot, store, _managed()))
        handled_off = asyncio.run(command(update, OWNER, ["access", "off"], bot, store, _managed()))
    assert (handled_on, handled_off) == (True, True)
    on_method, on_payload = _call(seen[0])
    off_method, off_payload = _call(seen[2])
    assert on_method == "setManagedBotAccessSettings"
    assert on_payload == {"user_id": 999, "is_access_restricted": True}
    assert off_method == "setManagedBotAccessSettings"
    assert off_payload == {"user_id": 999, "is_access_restricted": False}


def test_access_usage_and_missing_row(store: TelegramStore) -> None:
    store.save_managed("111", "", MANAGED)
    update = Update(telegram_user_id="111", chat_id="222")
    with _recording() as (seen, bot):
        asyncio.run(command(update, OWNER, ["access"], bot, store, _managed()))
        asyncio.run(command(update, OWNER, ["access", "maybe"], bot, store, _managed()))
        store.conn.execute("delete from managed_bots")
        asyncio.run(command(update, OWNER, ["access", "on"], bot, store, _managed()))
    texts = [json.loads(request.content)["text"] for request in seen]
    assert texts[0] == telegram_markdown("Usage: /managedbot access on|off")
    assert texts[1] == texts[0]
    assert texts[2] == telegram_markdown("No managed bot stored yet.")


# ---- command: send ----


def test_send_needs_the_feature_enabled(store: TelegramStore, monkeypatch: pytest.MonkeyPatch) -> None:
    store.save_managed("111", "", MANAGED)
    built, _ = _spy_temp_bots(monkeypatch, [])
    update = Update(telegram_user_id="111", chat_id="222")
    with _recording() as (seen, bot):
        handled = asyncio.run(
            command(
                update,
                OWNER,
                ["send", "--chat-id", "333", "--text", "hi", "yes"],
                bot,
                store,
                _managed(enabled=False),
            )
        )
    assert handled is True
    assert built == [], "a disabled adapter builds no temporary bot"
    assert json.loads(seen[0].content)["text"] == telegram_markdown(
        "Managed bots are not enabled on this adapter."
    )


def test_send_needs_a_stored_token(store: TelegramStore, monkeypatch: pytest.MonkeyPatch) -> None:
    built, _ = _spy_temp_bots(monkeypatch, [])
    update = Update(telegram_user_id="111", chat_id="222")
    with _recording() as (seen, bot):
        handled = asyncio.run(
            command(
                update, OWNER, ["send", "--chat-id", "333", "--text", "hi", "yes"], bot, store, _managed()
            )
        )
    assert handled is True
    assert built == []
    assert "No managed bot" in json.loads(seen[0].content)["text"]


def test_send_without_the_yes_is_a_usage_hint(store: TelegramStore, monkeypatch: pytest.MonkeyPatch) -> None:
    store.save_managed("111", "", MANAGED)
    built, _ = _spy_temp_bots(monkeypatch, [])
    update = Update(telegram_user_id="111", chat_id="222")
    with _recording() as (seen, bot):
        handled = asyncio.run(
            command(update, OWNER, ["send", "--chat-id", "333", "--text", "hi"], bot, store, _managed())
        )
        asyncio.run(
            command(update, OWNER, ["yes", "--chat-id", "333", "--text", "hi"], bot, store, _managed())
        )
    assert handled is True
    assert built == [], "no send happens without the trailing yes"
    texts = [json.loads(request.content)["text"] for request in seen]
    assert all("Usage" in text for text in texts)


def test_send_uses_a_temporary_bot_and_never_logs_the_token(
    store: TelegramStore, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    store.save_managed("111", "", MANAGED)
    temp_seen: list[httpx.Request] = []
    built, closed = _spy_temp_bots(monkeypatch, temp_seen)
    update = Update(telegram_user_id="111", chat_id="222")
    with _recording() as (seen, bot), caplog.at_level(logging.DEBUG):
        handled = asyncio.run(
            command(
                update,
                OWNER,
                ["send", "--chat-id", "333", "--text", "hello", "yes"],
                bot,
                store,
                _managed(),
            )
        )
    assert handled is True
    assert built == [(MANAGED, 15.0)], "the stored token runs a temporary client at timeout 15"
    assert closed == [1], "the temporary client is closed after the send"
    method, payload = _call(temp_seen[0])
    assert method == "sendMessage"
    assert payload["chat_id"] == "333"
    assert payload["text"] == telegram_markdown("hello")
    assert json.loads(seen[0].content)["text"] == telegram_markdown("Sent as the managed bot.")
    # httpx logs every request URL, and the client's own design is that the token lives in that URL
    # (clients.py: "it lives in the URL, which no error text carries") — production never surfaces
    # httpx's INFO records, so what this proves is the adapter's own logging: no record outside
    # httpx, and no sent message, carries the token.
    leaked = [
        record
        for record in caplog.records
        if not record.name.startswith("httpx") and MANAGED in record.getMessage()
    ]
    assert leaked == []
    assert all(MANAGED not in json.loads(request.content).get("text", "") for request in seen)


def test_send_joins_every_word_after_text(store: TelegramStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """The send is typed by a person: every word up to the next flag is the message, not just the
    first one after --text."""
    store.save_managed("111", "", MANAGED)
    temp_seen: list[httpx.Request] = []
    _spy_temp_bots(monkeypatch, temp_seen)
    update = Update(telegram_user_id="111", chat_id="222")
    with _recording() as (seen, bot):
        handled = asyncio.run(
            command(
                update,
                OWNER,
                ["send", "--chat-id", "333", "--text", "hello", "world", "again", "yes"],
                bot,
                store,
                _managed(),
            )
        )
    assert handled is True
    payload = _call(temp_seen[0])[1]
    assert payload["text"] == telegram_markdown("hello world again")


# ---- command: anything else ----


def test_an_unhandled_subcommand_returns_false(store: TelegramStore) -> None:
    update = Update(telegram_user_id="111", chat_id="222")
    with _recording() as (seen, bot):
        handled = asyncio.run(command(update, OWNER, ["bogus"], bot, store, _managed()))
    assert handled is False
    assert seen == [], "an unhandled subcommand answers nothing"


def test_managedbot_refuses_an_unlinked_account(store: TelegramStore) -> None:
    update = Update(telegram_user_id="999", chat_id="222")
    with _recording() as (seen, bot):
        asyncio.run(command(update, None, [], bot, store, _managed()))
        asyncio.run(
            handle_created(
                Update(kind="managed_bot", telegram_user_id="999", chat_id="", managed_bot_id=5), bot, store
            )
        )
    assert "not linked" in seen[0].content.decode()
    assert len(seen) == 1 and store.get_managed("999") is None


def test_a_token_change_update_refetches_and_the_receipt_does_not(store: TelegramStore) -> None:
    store.save_managed("111", "helper_bot", "old-token", 999)
    with _recording(result=MANAGED) as (seen, bot):
        for kind in ("managed_bot_created", "managed_bot"):
            update = Update(kind=kind, telegram_user_id="111", chat_id="", managed_bot_id=999)
            asyncio.run(handle_created(update, bot, store))
    assert [method for method, _ in _calls(seen)] == ["getManagedBotToken"]
    row = store.get_managed("111")
    assert row is not None and row.token == MANAGED


@pytest.mark.parametrize("sender", [111, 222])
def test_a_managed_bot_answers_only_its_owner(store: TelegramStore, sender: int) -> None:
    body = {"message": {"from": {"id": sender}, "chat": {"id": sender, "type": "private"}, "text": "hi"}}
    row = ManagedBot("111", "helper_bot", MANAGED, 999)
    with _recording() as (seen, bot), _airlie(reply="pong") as (turns, airlie):
        asyncio.run(answer_owner(body, row, bot, airlie, store))
    assert len(seen) == len(turns) == int(sender == 111)


def test_an_idle_bot_chain_starts_over(tmp_path: Path) -> None:
    now = [1000.0]
    s = TelegramStore(tmp_path / "idle.sqlite", now=lambda: now[0])
    cfg = _b2b(max_depth=1, depth_idle_s=60.0)
    s.bump_depth("222")
    assert asyncio.run(guard(s, _bot_message(message_id=1), cfg, now[0]))[1] == "depth"
    now[0] += 61.0
    assert asyncio.run(guard(s, _bot_message(message_id=2), cfg, now[0]))[0] is True
    s.close()
