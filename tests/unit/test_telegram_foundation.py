"""The foundation of the Telegram AI-agent integration: the new update kinds parse, the client asks
Telegram for all of them, the store round-trips their state, and the config sections load. Fake dicts
and a mock transport only — no network, and every token here is a fake."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from pydantic import ValidationError

from airlie.config import load_config
from airlie.config.load import ConfigError
from airlie.config.schema import (
    TelegramBot2BotSpec,
    TelegramBusinessSpec,
    TelegramManagedSpec,
    TelegramMiniAppSpec,
    TelegramRichSpec,
    TelegramSpec,
    TelegramTopicsSpec,
)
from airlie.serve.telegram.app import parse_update
from airlie.serve.telegram.clients import AirlieClient, AirlieHTTP, TelegramBot
from airlie.serve.telegram.handler import Update, group_address, in_a_group
from airlie.serve.telegram.store import BusinessConnection, ManagedBot, TelegramStore, TopicChatRow

BOT = "123:abc-token"
"""A fake bot token: the client tests spy on payloads through a mock transport."""


# ---- parse_update: the new kinds ----


def test_a_guest_message_is_a_message_carrying_its_guest_query_id() -> None:
    update = parse_update(
        {
            "update_id": 11,
            "guest_message": {
                "guest_query_id": "gq-1",
                "from": {"id": 111, "is_bot": False},
                "chat": {"id": 222, "type": "private"},
                "text": "hello from the guest",
                "message_thread_id": 5,
                "is_topic_message": True,
            },
        }
    )
    assert update is not None
    assert update.kind == "guest_message"
    assert update.guest_query_id == "gq-1"
    assert (update.telegram_user_id, update.chat_id) == ("111", "222")
    assert update.text == "hello from the guest"
    assert update.message_thread_id == 5
    assert update.is_topic_message is True


def test_an_inline_query_carries_id_query_and_offset() -> None:
    update = parse_update(
        {
            "update_id": 12,
            "inline_query": {
                "id": "iq-1",
                "from": {"id": 111},
                "query": "weather in tel aviv",
                "offset": "2",
            },
        }
    )
    assert update is not None
    assert update.kind == "inline_query"
    assert update.inline_query_id == "iq-1"
    assert update.inline_query_text == "weather in tel aviv"
    assert update.inline_query_offset == "2"
    assert update.telegram_user_id == "111"
    assert update.chat_id == "", "an inline query has no chat"


def test_a_chosen_inline_result_names_who_chose() -> None:
    update = parse_update(
        {
            "update_id": 13,
            "chosen_inline_result": {"result_id": "r-1", "from": {"id": 111}, "query": "weather"},
        }
    )
    assert update is not None
    assert update.kind == "chosen_inline_result"
    assert update.telegram_user_id == "111"
    assert update.chat_id == ""


def test_the_polling_logging_pins_the_token_bearing_loggers() -> None:
    """A Bot API URL carries the token, and httpx logs URLs at INFO: the adapter pins httpx and
    httpcore to WARNING so the token never reaches the daemon log."""
    from airlie.serve.telegram.app import _configure_logging

    logging.getLogger("httpx").setLevel(logging.INFO)
    logging.getLogger("httpcore").setLevel(logging.INFO)
    _configure_logging()
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING


def test_a_managed_bot_update_names_the_owner_and_the_bot() -> None:
    update = parse_update(
        {
            "update_id": 14,
            "managed_bot": {"user": {"id": 111}, "bot": {"id": 999, "username": "my_helper_bot"}},
        }
    )
    assert update is not None
    assert update.kind == "managed_bot"
    assert update.telegram_user_id == "111"
    assert update.chat_id == ""
    assert update.bot_username == "my_helper_bot"
    assert update.managed_bot_id == 999, "the token methods act for the managed bot, not the owner"


def test_a_managed_bot_created_message_is_its_own_kind() -> None:
    """The creation receipt rides a message with managed_bot_created on it; routed as a plain
    textless message it would answer the service message with "Send text, or /help."."""
    update = parse_update(
        {
            "update_id": 16,
            "message": {
                "message_id": 3,
                "from": {"id": 111},
                "chat": {"id": 222},
                "managed_bot_created": {"bot": {"id": 999, "username": "my_helper_bot"}},
            },
        }
    )
    assert update is not None
    assert update.kind == "managed_bot_created"
    assert update.telegram_user_id == "111"
    assert update.managed_bot_id == 999
    assert update.bot_username == "my_helper_bot"


def test_a_business_connection_carries_id_user_and_rights() -> None:
    update = parse_update(
        {
            "update_id": 15,
            "business_connection": {
                "id": "bc-1",
                "user": {"id": 111},
                "user_chat_id": 111,
                "rights": {"can_reply": True, "can_read_messages": True, "can_edit_name": False},
                "is_enabled": True,
            },
        }
    )
    assert update is not None
    assert update.kind == "business_connection"
    assert update.business_connection_id == "bc-1"
    assert update.telegram_user_id == "111"
    assert update.business_rights == {
        "can_reply": True,
        "can_read_messages": True,
        "can_edit_name": False,
    }
    assert update.chat_id == ""


def test_a_business_message_carries_its_connection_and_thread() -> None:
    update = parse_update(
        {
            "update_id": 16,
            "business_message": {
                "message_id": 501,
                "from": {"id": 111, "is_bot": True},
                "chat": {"id": 222},
                "business_connection_id": "bc-1",
                "message_thread_id": 7,
                "text": "your order is on the way",
                "reply_to_message": {"message_id": 500},
            },
        }
    )
    assert update is not None
    assert update.kind == "business_message"
    assert update.business_connection_id == "bc-1"
    assert update.message_thread_id == 7
    assert update.reply_to_message_id == 500
    assert update.sender_is_bot is True
    assert update.text == "your order is on the way"


def test_an_edited_business_message_is_its_own_kind() -> None:
    update = parse_update(
        {
            "update_id": 17,
            "edited_business_message": {
                "from": {"id": 111},
                "chat": {"id": 222},
                "business_connection_id": "bc-1",
                "text": "oops",
            },
        }
    )
    assert update is not None
    assert update.kind == "edited_business_message"
    assert update.text == "oops"
    assert update.business_connection_id == "bc-1"


def test_deleted_business_messages_name_the_connection_and_chat() -> None:
    update = parse_update(
        {
            "update_id": 18,
            "deleted_business_messages": {
                "business_connection_id": "bc-1",
                "chat": {"id": 222},
                "message_ids": [500, 501],
            },
        }
    )
    assert update is not None
    assert update.kind == "deleted_business_messages"
    assert update.business_connection_id == "bc-1"
    assert update.chat_id == "222"
    assert update.telegram_user_id == "", "a deletion names the chat, not a person"


# ---- parse_update: what must not change ----


def test_plain_messages_still_parse_the_way_they_always_did() -> None:
    update = parse_update(
        {
            "message": {
                "from": {"id": 111},
                "chat": {"id": 222, "type": "private"},
                "text": "hi",
                "photo": [{"file_id": "old"}, {"file_id": "new"}],
            }
        }
    )
    assert update is not None
    assert update.kind == "message"
    assert (update.telegram_user_id, update.chat_id, update.text) == ("111", "222", "hi")
    assert update.photo_file_id == "new"
    assert update.voice_file_id == ""
    assert update.voice_name == ""
    assert update.document_file_id == ""
    assert update.document_name == ""
    # the new fields sit beside the old ones at their defaults
    assert update.message_thread_id == 0
    assert update.is_topic_message is False
    assert update.topic_name == ""
    assert update.sender_is_bot is False
    assert update.reply_to_message_id == 0
    assert update.reply_to_sender_username == ""
    assert update.business_connection_id == ""
    assert update.business_rights == {}
    assert update.guest_query_id == ""
    assert update.inline_query_id == ""
    assert update.inline_query_text == ""
    assert update.inline_query_offset == ""


def test_an_edited_message_still_parses_as_kind_message() -> None:
    update = parse_update({"edited_message": {"from": {"id": 111}, "chat": {"id": 222}, "text": "hi"}})
    assert update is not None
    assert update.kind == "message"
    assert update.text == "hi"


def test_a_callback_query_and_the_ignored_types_are_unchanged() -> None:
    callback = parse_update(
        {
            "callback_query": {
                "id": "c1",
                "from": {"id": 111},
                "message": {"chat": {"id": 222}},
                "data": "approve:tok",
            }
        }
    )
    assert callback is not None
    assert (callback.callback_id, callback.callback_data) == ("c1", "approve:tok")
    assert parse_update({"channel_post": {"text": "x"}}) is None
    assert parse_update({}) is None


def test_the_stop_press_still_parses_without_a_kind_change() -> None:
    update = parse_update({"stopped_message_generation": {"chat": {"id": 84366671}, "draft_id": 3}})
    assert update is not None
    assert update.kind == "message", "the Stop branch keeps its default kind; the handler owns it"
    assert update.stopped_draft_id == 3
    assert (update.telegram_user_id, update.chat_id) == ("84366671", "84366671")


def test_a_topic_service_message_carries_the_topic_name() -> None:
    created = parse_update(
        {
            "message": {
                "from": {"id": 111},
                "chat": {"id": 222},
                "message_thread_id": 9,
                "is_topic_message": True,
                "forum_topic_created": {"name": "Launch chat", "icon_color": 7322096},
            }
        }
    )
    assert created is not None
    assert created.topic_name == "Launch chat"
    edited = parse_update(
        {"message": {"from": {"id": 111}, "chat": {"id": 222}, "forum_topic_edited": {"name": "New name"}}}
    )
    assert edited is not None
    assert edited.topic_name == "New name"
    plain = parse_update({"message": {"from": {"id": 1}, "chat": {"id": 2}}})
    assert plain is not None
    assert plain.topic_name == ""


def test_a_reply_carries_the_username_of_whoever_it_replies_to() -> None:
    update = parse_update(
        {
            "message": {
                "from": {"id": 111},
                "chat": {"id": -5, "type": "supergroup"},
                "text": "and?",
                "reply_to_message": {"message_id": 7, "from": {"id": 9, "username": "airlie_bot"}},
            }
        }
    )
    assert update is not None
    assert update.reply_to_message_id == 7
    assert update.reply_to_sender_username == "airlie_bot"


# ---- the group gate: a group is answered only when the message is aimed at the bot ----

GROUP = Update(telegram_user_id="111", chat_id="-5", chat_type="group", text="dinner?")


def test_only_a_human_message_in_a_group_is_a_group_message() -> None:
    assert in_a_group(GROUP) is True
    assert in_a_group(replace(GROUP, chat_type="supergroup")) is True
    assert in_a_group(replace(GROUP, chat_type="private")) is False
    assert in_a_group(replace(GROUP, chat_type="")) is False  # Telegram always names one
    assert in_a_group(replace(GROUP, kind="business_message")) is False
    assert in_a_group(replace(GROUP, kind="inline_query")) is False


def test_a_group_message_that_addresses_nobody_is_dropped() -> None:
    assert group_address(GROUP, "airlie_bot") is None


def test_an_address_is_answered_with_the_name_taken_out_of_it() -> None:
    named = replace(GROUP, text="@Airlie_Bot what's for dinner")
    kept = group_address(named, "airlie_bot")
    assert kept is not None
    assert kept.text == "what's for dinner"
    # a name that merely starts with the bot's is another account, not this one
    assert group_address(replace(GROUP, text="@airlie_bot2 go"), "airlie_bot") is None


def test_a_reply_to_the_bots_own_message_is_an_address() -> None:
    replied = replace(GROUP, reply_to_sender_username="airlie_bot")
    assert group_address(replied, "airlie_bot") is replied
    assert group_address(replace(GROUP, reply_to_sender_username="ashley"), "airlie_bot") is None


def test_a_reply_sender_username_match_is_case_insensitive() -> None:
    replied = replace(GROUP, reply_to_sender_username="Airlie_Bot")

    assert group_address(replied, "airlie_bot") == replied


def test_a_command_a_tap_a_service_message_and_a_bot_pass_through_untouched() -> None:
    command = replace(GROUP, text="/help")
    tap = replace(GROUP, callback_data="approve:tok")
    service = replace(GROUP, topic_name="Launch chat")
    peer = replace(GROUP, sender_is_bot=True)
    assert group_address(command, "airlie_bot") is command
    assert group_address(tap, "airlie_bot") is tap
    assert group_address(service, "airlie_bot") is service
    assert group_address(peer, "airlie_bot") is peer
    # a leading space is not a command: `_route` reads " /help" as plain text, so the gate must too
    assert group_address(replace(GROUP, text=" /help"), "airlie_bot") is None


def test_a_command_addressed_to_another_bot_is_not_this_bots() -> None:
    # An @suffix naming another bot is not an address to this one, and an unknown username
    # cannot settle which bot a suffix names, so both are dropped.
    assert group_address(replace(GROUP, text="/help@other_bot"), "airlie_bot") is None
    assert group_address(replace(GROUP, text="/help@airlie_bot"), "airlie_bot") is not None
    assert group_address(replace(GROUP, text="/help@AIRLIE_BOT"), "airlie_bot") is not None
    assert group_address(replace(GROUP, text="/help@airlie_bot"), "") is None


def test_a_name_with_no_words_is_not_a_question_but_a_photo_still_is() -> None:
    assert group_address(replace(GROUP, text="@airlie_bot"), "airlie_bot") is None
    # addressed, but with nothing to read: a photo on its own is still a question
    silent = replace(GROUP, text="", reply_to_sender_username="airlie_bot")
    assert group_address(silent, "airlie_bot") is None
    assert group_address(replace(silent, photo_file_id="p1"), "airlie_bot") is not None


@pytest.mark.parametrize(
    "attachment",
    [
        {"photo_file_id": "p1"},
        {"voice_file_id": "v1"},
        {"document_file_id": "d1"},
    ],
    ids=["photo", "voice", "document"],
)
def test_an_addressed_attachment_without_words_is_a_question(attachment: dict[str, str]) -> None:
    addressed = replace(GROUP, text="@airlie_bot", **attachment)

    assert group_address(addressed, "airlie_bot") == replace(addressed, text="")


def test_an_unknown_username_answers_nothing_in_a_group() -> None:
    assert group_address(replace(GROUP, text="@airlie_bot go"), "") is None


def test_update_construction_without_the_new_fields_keeps_their_defaults() -> None:
    update = Update(telegram_user_id="111", chat_id="222")
    assert update.kind == "message"
    assert update.message_thread_id == 0
    assert update.is_topic_message is False
    assert update.topic_name == ""
    assert update.guest_query_id == ""
    assert update.inline_query_id == ""
    assert update.inline_query_text == ""
    assert update.inline_query_offset == ""
    assert update.business_connection_id == ""
    assert update.business_rights == {}
    assert update.sender_is_bot is False
    assert update.reply_to_message_id == 0
    assert update.reply_to_sender_username == ""


# ---- TelegramBot: the wire ----


def _recording_bot(seen: list[httpx.Request]) -> TelegramBot:
    """A bot whose every reply is ok: True, with each request recorded for the payload assertions."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True, "result": True})

    return TelegramBot(BOT, transport=httpx.MockTransport(handler))


def _calls(seen: list[httpx.Request]) -> list[tuple[str, dict[str, Any]]]:
    """Each recorded POST as (Bot API method, payload). The token lives in the URL path, so only the
    method segment is kept — a test never sees the token."""
    return [(request.url.path.rsplit("/", 1)[-1], json.loads(request.content)) for request in seen]


def test_get_updates_asks_telegram_for_every_kind_the_adapter_knows() -> None:
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)

    async def poll() -> list[Any]:
        return await bot.get_updates(offset=1, timeout=30)

    try:
        assert asyncio.run(poll()) == []
    finally:
        asyncio.run(bot.close())
    allowed = json.loads(seen[0].content)["allowed_updates"]
    for kind in (
        "message",
        "edited_message",
        "callback_query",
        "stopped_message_generation",
        "guest_message",
        "inline_query",
        "chosen_inline_result",
        "managed_bot",
        "business_connection",
        "business_message",
        "edited_business_message",
        "deleted_business_messages",
    ):
        assert kind in allowed, f"getUpdates never delivers {kind}: it is not in allowed_updates"


def test_send_message_carries_thread_and_connection_only_when_set() -> None:
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)

    async def sends() -> None:
        await bot.send_message(222, "plain")
        await bot.send_message(222, "in a topic", message_thread_id=9)
        await bot.send_message(222, "on behalf", business_connection_id="bc-1")

    try:
        asyncio.run(sends())
    finally:
        asyncio.run(bot.close())
    plain, threaded, behalf = (json.loads(request.content) for request in seen)
    assert "message_thread_id" not in plain
    assert "business_connection_id" not in plain
    assert threaded["message_thread_id"] == 9
    assert "business_connection_id" not in threaded
    assert behalf["business_connection_id"] == "bc-1"
    assert "message_thread_id" not in behalf


def test_a_markdown_refusal_still_sends_the_reply_in_its_thread() -> None:
    """The plain retry is the same message: it must keep the topic and the business connection."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(200, json={"ok": False, "description": "can't parse entities"})
        return httpx.Response(200, json={"ok": True, "result": {}})

    bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))

    async def send() -> None:
        await bot.send_message(222, "hi", message_thread_id=9, business_connection_id="bc-1")

    try:
        asyncio.run(send())
    finally:
        asyncio.run(bot.close())
    assert len(seen) == 2, "the refusal retries as plain text"
    retry = json.loads(seen[1].content)
    assert retry["text"] == "hi"
    assert retry["message_thread_id"] == 9
    assert retry["business_connection_id"] == "bc-1"
    assert "parse_mode" not in retry


def test_a_stale_thread_still_delivers_the_reply_to_the_chat() -> None:
    """A topic Telegram no longer knows (closed since the update was sent) must not cost the
    reply: the send retries once, in the same format, without the thread."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(
                200, json={"ok": False, "description": "Bad Request: message thread not found"}
            )
        return httpx.Response(200, json={"ok": True, "result": {}})

    bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))

    async def send() -> None:
        await bot.send_message(222, "hi", message_thread_id=9)

    try:
        asyncio.run(send())
    finally:
        asyncio.run(bot.close())
    assert len(seen) == 2, "the refusal retries without the thread"
    retry = json.loads(seen[1].content)
    assert "message_thread_id" not in retry
    assert retry["text"] == "hi"
    assert retry["parse_mode"] == "MarkdownV2"


def test_the_topic_methods_wrap_the_forum_topic_api() -> None:
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)

    async def calls() -> None:
        await bot.create_forum_topic(222, "Launch", icon_color=7322096, icon_custom_emoji_id="e1")
        await bot.create_forum_topic(222, "Plain")
        await bot.edit_forum_topic(222, 9, name="Renamed")
        await bot.edit_forum_topic(222, 9, icon_custom_emoji_id="e2")

    try:
        asyncio.run(calls())
    finally:
        asyncio.run(bot.close())
    first, second, third, fourth = _calls(seen)
    assert first == (
        "createForumTopic",
        {"chat_id": 222, "name": "Launch", "icon_color": 7322096, "icon_custom_emoji_id": "e1"},
    )
    assert second == ("createForumTopic", {"chat_id": 222, "name": "Plain"})
    assert third == ("editForumTopic", {"chat_id": 222, "message_thread_id": 9, "name": "Renamed"})
    assert fourth == (
        "editForumTopic",
        {"chat_id": 222, "message_thread_id": 9, "icon_custom_emoji_id": "e2"},
    )


def test_the_guest_and_inline_wrappers_carry_their_exact_payloads() -> None:
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)

    async def calls() -> None:
        await bot.answer_guest_query("gq-1", {"type": "article", "id": "r1"})
        await bot.answer_inline_query("iq-1", [{"type": "article", "id": "r1"}], cache_time=30)
        await bot.answer_inline_query("iq-2", [], is_personal=False)

    try:
        asyncio.run(calls())
    finally:
        asyncio.run(bot.close())
    guest, inline, personal = _calls(seen)
    assert guest == (
        "answerGuestQuery",
        {"guest_query_id": "gq-1", "result": {"type": "article", "id": "r1"}},
    )
    assert inline == (
        "answerInlineQuery",
        {"inline_query_id": "iq-1", "results": [{"type": "article", "id": "r1"}], "cache_time": 30},
    )
    assert personal == ("answerInlineQuery", {"inline_query_id": "iq-2", "results": [], "is_personal": False})


def test_optional_payload_keys_are_dropped_when_unset() -> None:
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)

    async def calls() -> None:
        await bot.answer_inline_query("iq-1", [])
        await bot.answer_inline_query("iq-2", [], next_offset="")
        await bot.set_chat_menu_button()

    try:
        asyncio.run(calls())
    finally:
        asyncio.run(bot.close())
    plain, offset, menu = _calls(seen)
    assert plain == ("answerInlineQuery", {"inline_query_id": "iq-1", "results": []})
    assert offset == ("answerInlineQuery", {"inline_query_id": "iq-2", "results": []})
    assert menu == ("setChatMenuButton", {})


def test_the_managed_bot_wrappers_wrap_their_api() -> None:
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)

    async def calls() -> None:
        await bot.get_managed_bot_token(111)
        await bot.replace_managed_bot_token(111)
        await bot.set_managed_bot_access_settings(111, is_access_restricted=True, added_user_ids=[222, 333])
        await bot.set_managed_bot_access_settings(111, is_access_restricted=False)

    try:
        asyncio.run(calls())
    finally:
        asyncio.run(bot.close())
    get_token, replace, restrict, open_up = _calls(seen)
    assert get_token == ("getManagedBotToken", {"user_id": 111})
    assert replace == ("replaceManagedBotToken", {"user_id": 111})
    assert restrict == (
        "setManagedBotAccessSettings",
        {"user_id": 111, "is_access_restricted": True, "added_user_ids": [222, 333]},
    )
    assert open_up == ("setManagedBotAccessSettings", {"user_id": 111, "is_access_restricted": False})


def test_the_managed_bot_token_is_returned_and_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    managed_token = "999:managed-bot-token"  # fake

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "result": managed_token})

    bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))
    with caplog.at_level(logging.DEBUG):
        token = asyncio.run(bot.get_managed_bot_token(111))
    asyncio.run(bot.close())
    assert token == managed_token
    assert managed_token not in caplog.text


def test_the_business_wrappers_wrap_their_api() -> None:
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)

    async def calls() -> None:
        await bot.read_business_message("bc-1", 333, 501)
        await bot.delete_business_messages("bc-1", [500, 501])

    try:
        asyncio.run(calls())
    finally:
        asyncio.run(bot.close())
    read, delete = _calls(seen)
    assert read == (
        "readBusinessMessage",
        {"business_connection_id": "bc-1", "chat_id": 333, "message_id": 501},
    )
    assert delete == ("deleteBusinessMessages", {"business_connection_id": "bc-1", "message_ids": [500, 501]})


def test_send_rich_message_dumps_its_markup_like_send_message() -> None:
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)

    async def send() -> None:
        await bot.send_rich_message(
            222,
            {"blocks": [{"type": "paragraph", "text": "hi"}]},
            message_thread_id=9,
            business_connection_id="bc-1",
            reply_markup={"inline_keyboard": []},
        )

    try:
        asyncio.run(send())
    finally:
        asyncio.run(bot.close())
    (method, body) = _calls(seen)[0]
    assert method == "sendRichMessage"
    assert body["chat_id"] == 222
    assert body["rich_message"] == {"blocks": [{"type": "paragraph", "text": "hi"}]}
    assert body["message_thread_id"] == 9
    assert body["business_connection_id"] == "bc-1"
    assert body["reply_markup"] == json.dumps({"inline_keyboard": []})


# ---- the store ----


def test_topic_chats_round_trip_and_carry_a_selection(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    row = TopicChatRow(
        thread_id="t-topic-1",
        telegram_user_id="111",
        chat_id="-100123",
        message_thread_id="9",
        kind="plain",
        selection="",
    )
    store.save_topic_chat(row)
    assert store.topic_chat("111", "-100123", "9") == row
    assert store.topic_chat("111", "-100123", "8") is None

    got = store.topic_chat("111", "-100123", "9")
    assert got is not None

    # the row survives a restart: the tables are created if not exists, rows are rows
    store.close()
    reopened = TelegramStore(tmp_path / "tg.sqlite")
    assert reopened.topic_chat("111", "-100123", "9") == got
    reopened.close()


def test_bot2bot_seen_is_keyed_by_chat_and_message(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    assert store.seen("222", 500) is False
    store.mark_seen("222", 500)
    assert store.seen("222", 500) is True
    # Message ids are per-chat: chat 333's 500 is a different message, not a replay of 222's.
    assert store.seen("333", 500) is False
    assert store.seen("222", 501) is False
    store.mark_seen("222", 500)  # marking twice is not an error
    assert store.seen("222", 500) is True
    store.close()


def test_opening_a_store_with_the_old_seen_schema_rebuilds_only_that_cache(tmp_path: Path) -> None:
    path = tmp_path / "tg.sqlite"
    store = TelegramStore(path)
    store.save_account("111", "u-1", "raw")
    store.conn.execute("drop table bot2bot_seen")
    store.conn.execute("create table bot2bot_seen (message_id integer primary key, seen_at real not null)")
    store.conn.execute("insert into bot2bot_seen (message_id, seen_at) values (500, 1.0)")
    store.close()

    upgraded = TelegramStore(path)
    assert upgraded.account("111") is not None, "the migration leaves other state alone"
    assert upgraded.seen("222", 500) is False, "old rows cannot be attributed to a chat"
    upgraded.mark_seen("222", 500)
    assert upgraded.seen("222", 500) is True
    assert upgraded.seen("333", 500) is False
    upgraded.close()


def test_rate_allow_caps_per_window_and_resets_when_it_expires(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    # two replies per 60 s window
    assert store.rate_allow("bot-a", now=0.0, window_s=60.0, max_replies=2) is True
    assert store.rate_allow("bot-a", now=10.0, window_s=60.0, max_replies=2) is True
    assert store.rate_allow("bot-a", now=20.0, window_s=60.0, max_replies=2) is False
    assert store.rate_allow("bot-a", now=30.0, window_s=60.0, max_replies=2) is False, (
        "the cap is not counted past"
    )
    # a window starts fresh once it has expired; other senders have their own
    assert store.rate_allow("bot-b", now=61.0, window_s=60.0, max_replies=2) is True
    assert store.rate_allow("bot-a", now=61.0, window_s=60.0, max_replies=2) is True
    assert store.rate_allow("bot-a", now=62.0, window_s=60.0, max_replies=2) is True
    assert store.rate_allow("bot-a", now=63.0, window_s=60.0, max_replies=2) is False
    # a cap of zero never replies
    assert store.rate_allow("bot-c", now=0.0, window_s=60.0, max_replies=0) is False
    store.close()


def test_managed_bots_round_trip_their_token(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    assert store.get_managed("111") is None
    store.save_managed("111", "my_helper_bot", "999:tok")
    assert store.get_managed("111") == ManagedBot("111", "my_helper_bot", "999:tok")
    # a replaced token overwrites, it does not pile up
    store.save_managed("111", "my_helper_bot", "999:tok-2")
    assert store.get_managed("111") == ManagedBot("111", "my_helper_bot", "999:tok-2")
    assert store.all_managed() == [store.get_managed("111")]
    store.close()


def test_business_connections_store_rights_as_json(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    assert store.get_business("bc-1") is None
    store.save_business("bc-1", "111", {"can_reply": True, "can_edit_name": False}, True)
    assert store.get_business("bc-1") == BusinessConnection(
        "bc-1", "111", {"can_reply": True, "can_edit_name": False}, True
    )
    # the rights column is a JSON string, per the schema
    (raw,) = store.conn.execute(
        "select rights from business_connections where connection_id = ?", ("bc-1",)
    ).fetchone()
    assert json.loads(raw) == {"can_reply": True, "can_edit_name": False}
    # a connection update replaces rights and flips is_enabled
    store.save_business("bc-1", "111", {"can_reply": True}, False)
    assert store.get_business("bc-1") == BusinessConnection("bc-1", "111", {"can_reply": True}, False)
    store.close()


# ---- the config ----


def test_the_new_telegram_sections_load_with_their_defaults() -> None:
    spec = TelegramSpec()
    assert spec.topics == TelegramTopicsSpec()
    assert spec.rich == TelegramRichSpec()
    assert spec.bot2bot == TelegramBot2BotSpec()
    assert spec.managed == TelegramManagedSpec()
    assert spec.business == TelegramBusinessSpec()
    assert spec.miniapp == TelegramMiniAppSpec()
    # the documented defaults, spelled out
    assert spec.topics.enabled is True
    assert spec.rich.enabled is True
    assert spec.bot2bot.enabled is True
    assert spec.bot2bot.allowed_bots == []
    assert spec.bot2bot.max_replies_per_hour == 60
    assert spec.bot2bot.max_depth == 4
    assert spec.managed.enabled is True
    assert spec.guest.enabled is True and spec.inline.enabled is True
    assert spec.business.auto_reply is False
    assert spec.business.enabled is False
    assert spec.business.mutation_actions == []
    assert spec.miniapp.enabled is False
    assert spec.miniapp.url == ""


def test_an_unknown_key_under_telegram_still_raises() -> None:
    with pytest.raises(ValidationError):
        TelegramSpec(bot2bot={"enabled": True, "maxdepth": 1})
    with pytest.raises(ValidationError):
        TelegramSpec(topics={"enabled": True, "nope": 1})
    with pytest.raises(ValidationError):
        TelegramSpec(nope=1)


def test_a_full_config_accepts_the_new_keys_and_still_rejects_typos(tmp_path: Path) -> None:
    from tests.support.serve import cfg

    path = tmp_path / "airlie.yaml"
    cfg(tmp_path)  # writes the minimal valid config the other suites use
    data = yaml.safe_load(path.read_text())
    data["telegram"] = {
        "bot2bot": {"allowed_bots": ["helper"], "max_replies_per_hour": 10},
        "miniapp": {"enabled": True, "url": "https://app.example"},
    }
    path.write_text(yaml.safe_dump(data))
    loaded = load_config(path)
    assert loaded.telegram.bot2bot.allowed_bots == ["helper"]
    assert loaded.telegram.bot2bot.max_replies_per_hour == 10
    assert loaded.telegram.miniapp.enabled is True
    assert loaded.telegram.miniapp.url == "https://app.example"

    data["telegram"] = {"business": {"mutation_actions": ["delete"]}, "topics": {"enabled": False}}
    path.write_text(yaml.safe_dump(data))
    loaded = load_config(path)
    assert loaded.telegram.business.mutation_actions == ["delete"]
    assert loaded.telegram.topics.enabled is False

    data["telegram"] = {"bot2bot": {"allow_ed_bots": []}}
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ConfigError):
        load_config(path)


# ---- AirlieClient.stream: the seam's failures are the seam's ----


def _streaming_client(body: str | Exception) -> AirlieClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if isinstance(body, Exception):
            raise body
        return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream"})

    return AirlieClient("http://serve.test", transport=httpx.MockTransport(handler))


def test_a_malformed_sse_line_becomes_airlie_http() -> None:
    client = _streaming_client('data: {"type": "text-delta"}\n\ndata: {not json\n\ndata: [DONE]\n\n')

    async def pull() -> list[dict[str, Any]]:
        return [event async for event in client.stream("/v1/airlie/chat/turn", "tok", {})]

    try:
        with pytest.raises(AirlieHTTP) as raised:
            asyncio.run(pull())
        assert "malformed SSE" in str(raised.value)
    finally:
        asyncio.run(client.close())


def test_a_cut_stream_becomes_airlie_http() -> None:
    client = _streaming_client(httpx.ReadError("connection lost mid-stream"))

    async def pull() -> list[dict[str, Any]]:
        return [event async for event in client.stream("/v1/airlie/chat/turn", "tok", {})]

    try:
        with pytest.raises(AirlieHTTP) as raised:
            asyncio.run(pull())
        assert raised.value.status == 0
    finally:
        asyncio.run(client.close())


def test_dropping_an_account_takes_its_topic_managed_and_business_rows(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_account("111", "u-1", "raw")
    store.save_topic_chat(TopicChatRow("t1", "111", "222", "7", "plain", "", "ops"))
    store.save_managed("111", "helper", "secret-token")
    store.save_business("c1", "111", {"can_reply": True}, True)
    store.rate_allow("bot:111", 1.0, 3600.0, 5)
    store.drop_account("111")
    assert store.topic_chat("111", "222", "7") is None
    assert store.get_managed("111") is None
    assert store.get_business("c1") is None
    assert store.conn.execute("select count(*) from bot2bot_rate").fetchone()[0] == 0
    store.close()
