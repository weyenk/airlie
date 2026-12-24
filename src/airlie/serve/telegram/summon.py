"""The two ways a person can summon the bot without opening a chat: a guest message, and an inline query.

A guest bot speaks on the person's behalf and waits on `answerGuestQuery`; an inline query waits on
articles from `answerInlineQuery`. Both are answered the same way — one plain airlie turn on an ephemeral
`sum-` thread, its streamed reply cut to what Telegram carries — and neither handler may raise into the
dispatcher: a summon that failed answers with a short error article, because a silent drop is the one
answer a waiting guest cannot tell from a slow one."""

from __future__ import annotations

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


async def handle_guest(update: Update, bot: TelegramBot, airlie: AirlieClient, store: TelegramStore) -> None:
    """Answer a guest message as the linked account's airlie person: an unlinked account gets the refusal,
    a failed turn answers with the error — the guest is waiting either way."""
    try:
        account = store.account(update.telegram_user_id)
        if account is None:
            await bot.answer_guest_query(update.guest_query_id, _refusal())
            return
        asked = update.text or EMPTY_TEXT
        reply = await generate(airlie, account, asked)
        await bot.answer_guest_query(update.guest_query_id, article(uuid.uuid4().hex, asked, reply))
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
        reply = await generate(airlie, account, asked)
        await bot.answer_inline_query(
            update.inline_query_id, [article(uuid.uuid4().hex, asked, reply)], cache_time=cache_time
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
