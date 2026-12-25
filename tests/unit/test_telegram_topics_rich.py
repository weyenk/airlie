"""Private-chat topics and rich replies at the adapter's own seams.

resolve_thread, handle_service and the /topic command run against a fake Bot API whose replies come
from an httpx.MockTransport — the same shape tests/unit/test_telegram_foundation.py uses — and the
rich builder is pinned block by block against the InputRichBlock shapes. No network, and every token
here is a fake.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from airlie.serve.telegram.clients import TelegramBot
from airlie.serve.telegram.handler import Update
from airlie.serve.telegram.rich import RICH_TEXT_LIMIT, blocks_for, reply, rich_for, send_rich
from airlie.serve.telegram.store import Account, TelegramStore, TopicChatRow
from airlie.serve.telegram.topics import command, handle_service, resolve_thread, thread_target

BOT = "123:abc-token"
"""A fake bot token: the tests spy on payloads through a mock transport."""

ACCOUNT = Account("111", "u-1", "fake-airlie-token")


def _recording_bot(seen: list[httpx.Request], *, result: Any = True) -> TelegramBot:
    """A bot whose every reply is ok: True, with each request recorded for the payload assertions."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True, "result": result})

    return TelegramBot(BOT, transport=httpx.MockTransport(handler))


def _calls(seen: list[httpx.Request]) -> list[tuple[str, dict[str, Any]]]:
    """Each recorded POST as (Bot API method, payload). The token lives in the URL path, so only the
    method segment is kept — a test never sees the token."""
    return [(request.url.path.rsplit("/", 1)[-1], json.loads(request.content)) for request in seen]


# ---- thread_target ----


def test_thread_target_rides_only_a_topic_message() -> None:
    threaded = Update(telegram_user_id="111", chat_id="222", message_thread_id=9)
    plain = Update(telegram_user_id="111", chat_id="222")
    assert thread_target(threaded) == {"message_thread_id": 9}
    assert thread_target(plain) == {}
    assert thread_target(threaded, enabled=False) == {}


# ---- resolve_thread ----


async def test_resolve_thread_creates_once_and_reuses(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    first = await resolve_thread(store, "111", "222", 9, name="Launch")
    second = await resolve_thread(store, "111", "222", 9, name="Renamed")
    assert first.thread_id == second.thread_id, "the same topic keeps its thread"
    assert second.name == "Launch", "reuse returns the stored row; the new name is not a rename"
    assert store.topic_chat("111", "222", "9") == first
    other = await resolve_thread(store, "111", "222", 10)
    assert other.thread_id != first.thread_id, "a different topic gets its own thread"
    assert (other.kind, other.message_thread_id, other.chat_id) == ("plain", "10", "222")
    store.close()


# ---- handle_service ----


async def test_handle_service_creates_on_created_and_renames_on_edited(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    created = Update(telegram_user_id="111", chat_id="222", message_thread_id=9, topic_name="Launch")
    assert await handle_service(created, bot, store) is True
    row = store.topic_chat("111", "222", "9")
    assert row is not None
    assert row.name == "Launch"
    edited = Update(telegram_user_id="111", chat_id="222", message_thread_id=9, topic_name="New name")
    assert await handle_service(edited, bot, store) is True
    renamed = store.topic_chat("111", "222", "9")
    assert renamed is not None
    assert renamed.name == "New name"
    assert renamed.thread_id == row.thread_id, "an edit keeps the thread"
    assert seen == [], "a service message gets no reply"
    await bot.close()
    store.close()


async def test_a_plain_message_is_not_a_service_message(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    plain = Update(telegram_user_id="111", chat_id="222", text="hi", message_thread_id=9)
    assert await handle_service(plain, bot, store) is False
    guest = Update(kind="guest_message", telegram_user_id="111", chat_id="222", topic_name="Launch")
    assert await handle_service(guest, bot, store) is False
    assert store.topic_chat("111", "222", "9") is None
    assert seen == []
    await bot.close()
    store.close()


# ---- the /topic command ----


async def test_topic_list_shows_the_chat_rows_in_the_topic_they_were_asked_in(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_topic_chat(TopicChatRow("t-9", "111", "222", "9", "plain", "", "Launch"))
    store.save_topic_chat(TopicChatRow("t-12", "111", "222", "12", "plain", "", "Plans"))
    store.save_topic_chat(TopicChatRow("t-1", "222", "222", "1", "plain", "", "Someone else's"))
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    update = Update(telegram_user_id="111", chat_id="222", message_thread_id=7)
    assert await command(update, ACCOUNT, [], bot, store) is True
    ((method, body),) = _calls(seen)
    assert method == "sendMessage"
    assert "thread 9 — Launch" in body["text"]
    assert "thread 12 — Plans" in body["text"]
    assert "Someone else's" not in body["text"], "the listing is this account's own"
    assert body["message_thread_id"] == 7, "the answer rides the topic the command came from"
    await bot.close()
    store.close()


async def test_topic_list_without_topics_says_so(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    update = Update(telegram_user_id="111", chat_id="222")
    assert await command(update, ACCOUNT, [], bot, store) is True
    ((method, body),) = _calls(seen)
    assert method == "sendMessage"
    assert "No topics yet" in body["text"]
    await bot.close()
    store.close()


async def test_topic_new_opens_a_topic_and_links_its_thread(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("createForumTopic"):
            made = {"message_thread_id": 42, "name": "Launch chat"}
            return httpx.Response(200, json={"ok": True, "result": made})
        return httpx.Response(200, json={"ok": True, "result": True})

    bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))
    update = Update(telegram_user_id="111", chat_id="222")
    assert await command(update, ACCOUNT, ["new", "Launch", "chat"], bot, store) is True
    create, confirm = _calls(seen)
    assert create == ("createForumTopic", {"chat_id": "222", "name": "Launch chat"})
    row = store.topic_chat("111", "222", "42")
    assert row is not None
    assert row.name == "Launch chat"
    assert confirm[0] == "sendMessage"
    await bot.close()
    store.close()


async def test_topic_rename_edits_telegram_and_the_row(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_topic_chat(TopicChatRow("t-42", "111", "222", "42", "plain", "", "Old"))
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    update = Update(telegram_user_id="111", chat_id="222")
    assert await command(update, ACCOUNT, ["rename", "42", "New"], bot, store) is True
    calls = _calls(seen)
    assert calls[0] == ("editForumTopic", {"chat_id": "222", "message_thread_id": 42, "name": "New"})
    row = store.topic_chat("111", "222", "42")
    assert row is not None
    assert row.name == "New"
    await bot.close()
    store.close()


async def test_rename_refuses_a_thread_the_account_does_not_own(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_topic_chat(TopicChatRow("t-42", "222", "222", "42", "plain", "", "Other"))
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    update = Update(telegram_user_id="111", chat_id="222")
    assert await command(update, ACCOUNT, ["rename", "42", "Mine"], bot, store) is True
    ((method, body),) = _calls(seen)
    assert method == "sendMessage", "the refusal is a message, and editForumTopic is never called"
    other = store.topic_chat("222", "222", "42")
    assert other is not None
    assert other.name == "Other", "the owner's row is untouched"
    await bot.close()
    store.close()


async def test_an_unlinked_account_is_told_politely(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    update = Update(telegram_user_id="111", chat_id="222")
    assert await command(update, None, ["new", "x"], bot, store) is True
    ((method, body),) = _calls(seen)
    assert method == "sendMessage"
    assert "not linked" in body["text"]
    await bot.close()
    store.close()


async def test_an_unknown_subcommand_is_not_consumed(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    update = Update(telegram_user_id="111", chat_id="222")
    assert await command(update, ACCOUNT, ["frobnicate"], bot, store) is False
    assert seen == []
    await bot.close()
    store.close()


# ---- the rich builder ----


def test_headings_lists_code_and_paragraphs_become_their_blocks() -> None:
    text = "# Title\n## Sub\n\n- one\n- two\n\n```py\nprint(1)\n```\n\nBody **bold** stays."
    assert blocks_for(text) == [
        {"type": "heading", "text": "Title", "size": 1},
        {"type": "heading", "text": "Sub", "size": 2},
        {
            "type": "list",
            "items": [
                {"blocks": [{"type": "paragraph", "text": "one"}]},
                {"blocks": [{"type": "paragraph", "text": "two"}]},
            ],
        },
        {"type": "pre", "text": "print(1)", "language": "py"},
        {"type": "paragraph", "text": "Body **bold** stays."},
    ]


def test_an_unfenced_fence_and_a_plain_block_carry_no_language() -> None:
    assert blocks_for("```\nx = 1\n```") == [{"type": "pre", "text": "x = 1"}]
    assert blocks_for("just words") == [{"type": "paragraph", "text": "just words"}]


def test_buttons_crowd_into_one_row_and_eight_is_the_cap() -> None:
    pairs = [(f"b{i}", f"d{i}") for i in range(10)]
    blocks = blocks_for("pick one", buttons=pairs)
    assert blocks[0] == {"type": "paragraph", "text": "pick one"}
    assert blocks[1] == {
        "type": "buttons",
        "buttons": [{"text": f"b{i}", "callback_data": f"d{i}"} for i in range(8)],
    }, "the ninth and tenth buttons are dropped"
    assert blocks_for("plain") == [{"type": "paragraph", "text": "plain"}], "no buttons, no row"


def test_rich_for_picks_blocks_and_only_blocks() -> None:
    rich = rich_for("# hi", buttons=[("Go", "go:1")])
    assert set(rich) == {"blocks"}, "exactly one of html/markdown/blocks, and it is blocks"
    assert rich["blocks"][0] == {"type": "heading", "text": "hi", "size": 1}
    assert rich["blocks"][1]["type"] == "buttons"


# ---- the rich send and its fallback ----


async def test_send_rich_carries_thread_and_connection_only_when_set() -> None:
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    assert await send_rich(bot, 222, "hi") is True
    assert await send_rich(bot, 222, "hi", thread_id=9, business_connection_id="bc-1") is True
    await bot.close()
    plain, threaded = _calls(seen)
    assert plain[0] == "sendRichMessage"
    assert plain[1]["rich_message"] == {"blocks": [{"type": "paragraph", "text": "hi"}]}
    assert "message_thread_id" not in plain[1]
    assert "business_connection_id" not in plain[1]
    assert threaded[1]["message_thread_id"] == 9
    assert threaded[1]["business_connection_id"] == "bc-1"


async def test_send_rich_refuses_over_the_cap_without_calling() -> None:
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    assert await send_rich(bot, 222, "x" * (RICH_TEXT_LIMIT + 1)) is False
    assert await send_rich(bot, 222, "x" * RICH_TEXT_LIMIT) is True
    assert len(seen) == 1, "only the in-limit text reached Telegram"
    await bot.close()


async def test_a_rich_refusal_is_false_and_reply_falls_back_to_plain() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("sendRichMessage"):
            return httpx.Response(400, json={"ok": False, "description": "Bad Request: no rich here"})
        return httpx.Response(200, json={"ok": True, "result": {}})

    bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))
    update = Update(telegram_user_id="111", chat_id="222")
    assert await send_rich(bot, "222", "the answer") is False
    assert await reply(bot, update, "the answer") is False, "the plain fallback ran, so rich did not"
    calls = _calls(seen)
    assert [method for method, _ in calls] == ["sendRichMessage", "sendRichMessage", "sendMessage"]
    assert calls[-1][1]["text"] == "the answer", "the person keeps the answer"
    await bot.close()


async def test_reply_follows_the_update_topic_unless_pinned() -> None:
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    threaded = Update(telegram_user_id="111", chat_id="222", message_thread_id=9)
    assert await reply(bot, threaded, "in the topic") is True
    assert await reply(bot, threaded, "pinned", thread_id=5) is True
    assert await reply(bot, Update(telegram_user_id="111", chat_id="222"), "no topic") is True
    await bot.close()
    first, second, third = (body for _, body in _calls(seen))
    assert first["message_thread_id"] == 9, "the reply lands in the topic the question came from"
    assert second["message_thread_id"] == 5, "an explicit thread wins"
    assert "message_thread_id" not in third
