"""The two ways a person can summon the bot without opening a chat: a guest message, and an inline query.

A guest bot speaks on the person's behalf and waits on `answerGuestQuery`; an inline query waits on
articles from `answerInlineQuery`. Both are answered the same way — one plain airlie turn on an ephemeral
`sum-` thread, its streamed reply cut to what Telegram carries — and neither handler may raise into the
dispatcher: a summon that failed answers with a short error article, because a silent drop is the one
answer a waiting guest cannot tell from a slow one."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import TYPE_CHECKING, Any

from airlie.serve.telegram.clients import AirlieClient, AirlieHTTP, TelegramAPI, TelegramBot
from airlie.serve.telegram.store import Account, TelegramStore

if TYPE_CHECKING:
    # The dispatcher imports this module to route the guest and inline kinds; importing Update at runtime
    # would close that circle. Annotations are strings, so nothing needs it while the code runs.
    from airlie.serve.telegram.handler import Update

log = logging.getLogger("airlie.telegram.summon")

MAX_MESSAGE = 4096
"""Telegram's ceiling on one message's text: a generated reply and an article body are both cut to it."""

TITLE_MAX = 64
"""The ceiling on an article's title."""

EMPTY_TEXT = "[empty message]"
"""What a summon with no words asks: the turn needs a user message that says something."""

ANSWER_DEADLINE_S = 3.0
"""How long a summon waits on its turn before answering with the thinking article.

Telegram expires an inline query — and a guest query — while the bot is still working, and an answer
that arrives after the window is never delivered: the client keeps its spinner up forever, which is
what a mention of a bot that answers late looks like from the composer. The turn therefore gets this
deadline; whatever it has written by then is the answer, and a turn still running when the deadline
hits keeps running and delivers its full reply to the summoner's private chat, which has no window."""


def _thinking() -> dict[str, Any]:
    """The article a summon answers with when the turn is still working at the deadline."""
    return article(
        "airlie-thinking",
        "airlie",
        "Working on it — the full reply lands in your private chat with the bot shortly.",
    )


def article(result_id: str, title: str, text: str) -> dict[str, Any]:
    """One InlineQueryResultArticle: the Bot API's key names (type, id, title, input_message_content), the
    message the person sends inside `message_text`, both cut to the ceilings Telegram enforces."""
    return {
        "type": "article",
        "id": result_id,
        "title": title[:TITLE_MAX],
        "input_message_content": {"message_text": text[:MAX_MESSAGE]},
    }


def _refusal() -> dict[str, Any]:
    """The article an unlinked summon gets: a polite refusal that says how to fix it."""
    return article(
        "airlie-not-linked",
        "Not linked",
        "This Telegram account is not linked to an airlie person. "
        "Message the bot directly and send /link <code> first.",
    )


def _failure(e: BaseException) -> dict[str, Any]:
    """The article a failed summon gets: the short error. Neither client's error carries a token — the
    credential lives in the request URL, which no error text holds."""
    return article("airlie-error", "airlie", str(e))


async def generate(airlie: AirlieClient, account: Account, text: str) -> str:
    """One plain airlie turn on a fresh `sum-` thread, answered as one string.

    The turn route opens the thread on first use (the way the handler's `tg-` chats work), so a summon
    leaves no empty chat behind and never spends the empty-chats quota. Only `text-delta` events carry
    the reply; an `error` event ends the summon with what it said — a half-written answer is not one."""
    body: dict[str, Any] = {
        "id": f"sum-{uuid.uuid4().hex}",
        "kind": "plain",
        "messages": [
            {"id": f"t-{uuid.uuid4().hex}", "role": "user", "parts": [{"type": "text", "text": text}]}
        ],
    }
    parts: list[str] = []
    async for event in airlie.stream("/v1/airlie/chat/turn", account.airlie_token, body):
        kind = event.get("type", "")
        if kind == "text-delta":
            # The stream's deltas carry `delta`, not `text`: `text` is the message part's field, not the
            # event's, and reading it would collect nothing.
            parts.append(str(event.get("delta", "")))
        elif kind == "error":
            return f"[error] {event.get('errorText', '')}"[:MAX_MESSAGE]
    return "".join(parts)[:MAX_MESSAGE]


async def _within_deadline(gen: asyncio.Task[str]) -> str | None:
    """The turn's reply if it lands inside the answer window, None if the window closed first.

    The shield keeps the turn running past a timeout so the caller can hand it to the private-chat
    delivery instead of cutting an answer the person paid for."""
    try:
        return await asyncio.wait_for(asyncio.shield(gen), ANSWER_DEADLINE_S)
    except TimeoutError:
        return None


def _deliver_later(gen: asyncio.Task[str], bot: TelegramBot, chat_id: str) -> None:
    """Hand a still-running turn to the background: its full reply goes to the private chat."""
    asyncio.create_task(_deliver(gen, bot, chat_id))


async def _deliver(gen: asyncio.Task[str], bot: TelegramBot, chat_id: str) -> None:
    try:
        reply = await gen
    except (AirlieHTTP, TelegramAPI) as e:
        log.warning("background summon delivery failed: %s", e)
        return
    if reply:
        try:
            await bot.send_message(chat_id, reply[:MAX_MESSAGE])
        except TelegramAPI as e:
            log.warning("background summon send failed: %s", e)


async def handle_guest(update: Update, bot: TelegramBot, airlie: AirlieClient, store: TelegramStore) -> None:
    """Answer a guest message as the linked account's airlie person: an unlinked account gets the refusal,
    a slow turn answers with the thinking article and delivers in the background, a failed turn answers
    with the error — the guest is waiting either way."""
    try:
        account = store.account(update.telegram_user_id)
        if account is None:
            await bot.answer_guest_query(update.guest_query_id, _refusal())
            return
        asked = update.text or EMPTY_TEXT
        gen = asyncio.create_task(generate(airlie, account, asked))
        reply = await _within_deadline(gen)
        if reply is None:
            _deliver_later(gen, bot, str(update.telegram_user_id))
            await bot.answer_guest_query(update.guest_query_id, _thinking())
            return
        await bot.answer_guest_query(
            update.guest_query_id, article(uuid.uuid4().hex, asked, reply or "[empty reply]")
        )
    except (AirlieHTTP, TelegramAPI) as e:
        log.warning("guest summon from %s failed: %s", update.telegram_user_id, e)
        try:
            await bot.answer_guest_query(update.guest_query_id, _failure(e))
        except TelegramAPI as inner:
            log.warning("could not answer guest query %s at all: %s", update.guest_query_id, inner)


async def handle_inline(
    update: Update, bot: TelegramBot, airlie: AirlieClient, store: TelegramStore, *, cache_time: int = 300
) -> None:
    """Answer an inline query the way the guest is answered, as one article. No `next_offset` goes out:
    the client drops empty optional keys, and an absent offset already tells Telegram the results are
    finished."""
    try:
        account = store.account(update.telegram_user_id)
        if account is None:
            await bot.answer_inline_query(update.inline_query_id, [_refusal()], cache_time=cache_time)
            return
        asked = update.inline_query_text or EMPTY_TEXT
        gen = asyncio.create_task(generate(airlie, account, asked))
        reply = await _within_deadline(gen)
        if reply is None:
            _deliver_later(gen, bot, str(update.telegram_user_id))
            await bot.answer_inline_query(update.inline_query_id, [_thinking()], cache_time=cache_time)
            return
        await bot.answer_inline_query(
            update.inline_query_id,
            [article(uuid.uuid4().hex, asked, reply or "[empty reply]")],
            cache_time=cache_time,
        )
    except (AirlieHTTP, TelegramAPI) as e:
        log.warning("inline summon from %s failed: %s", update.telegram_user_id, e)
        try:
            await bot.answer_inline_query(update.inline_query_id, [_failure(e)], cache_time=cache_time)
        except TelegramAPI as inner:
            log.warning("could not answer inline query %s at all: %s", update.inline_query_id, inner)


async def handle_chosen(update: Update) -> None:
    """A chosen result is a receipt, not a question — Telegram has already sent the person the message,
    so this logs it and nothing goes back out."""
    log.info("inline result chosen by telegram user %s", update.telegram_user_id)


def results_button(url: str) -> dict[str, Any]:
    """The InlineQueryResultsButton opening airlie as a Web App, for a dispatcher to attach above results.
    The API documents only text/web_app/start_parameter here — the `type` tag belongs to menu buttons."""
    return {"text": "Open airlie", "web_app": {"url": url}}
