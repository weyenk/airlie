"""Replies as Telegram rich messages.

sendMessage carries MarkdownV2, which has no headings or tables and needs the reply converted first.
A rich message takes the model's Markdown as written and Telegram parses it. Every send has a plain
fallback, so a rich refusal never costs the person the answer.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from airlie.serve.telegram.clients import TelegramAPI, TelegramBot

if TYPE_CHECKING:
    # Imported only for annotations: the handler dispatches to this module, so a runtime import of
    # Update back into handler would close the circle.
    from airlie.serve.telegram.handler import Update

log = logging.getLogger("airlie.telegram.rich")

RICH_TEXT_LIMIT = 32768
"""Telegram's cap on a rich message's text. Text over the cap is refused before the call: the
caller's plain fallback carries the answer within sendMessage's own limit."""


def rich_for(text: str) -> dict[str, Any]:
    """A rich message payload: exactly one of html/markdown/blocks is allowed, and Telegram's own
    Markdown parser covers what a model writes (headings, emphasis, links, lists, tables, fences)."""
    return {"markdown": text}


async def send_rich(
    bot: TelegramBot,
    chat_id: int | str,
    text: str,
    *,
    thread_id: int = 0,
    business_connection_id: str = "",
) -> bool:
    """One rich send; True when Telegram took it.

    False on a Bot API refusal — or on text over the cap, which is refused without a call, because
    the answer would not fit anyway. The caller falls back to sendMessage, which always fits.
    """
    if len(text) > RICH_TEXT_LIMIT:
        return False
    try:
        await bot.send_rich_message(
            chat_id,
            rich_for(text),
            message_thread_id=thread_id or None,
            business_connection_id=business_connection_id or None,
        )
    except TelegramAPI as e:
        # The refusal is worth a line so the fallback is diagnosable; the token never is, and no
        # error text from the client carries it.
        log.warning("rich message refused, falling back to plain: %s", e)
        return False
    return True


async def reply(
    bot: TelegramBot,
    update: Update,
    text: str,
    *,
    thread_id: int | None = None,
    business_connection_id: str = "",
) -> bool:
    """Answer an update with a rich message; True when the rich path worked.

    The thread follows the update's own topic unless the caller pins one, so a reply lands where the
    question was asked. On a refusal the same text goes out as plain sendMessage, in the same topic:
    the person never loses an answer to a rich-message problem, nor a reply's place in a thread.
    """
    thread = thread_id if thread_id is not None else update.message_thread_id
    if await send_rich(
        bot,
        update.chat_id,
        text,
        thread_id=thread,
        business_connection_id=business_connection_id,
    ):
        return True
    if thread:
        await bot.send_message(update.chat_id, text, message_thread_id=thread)
    else:
        await bot.send_message(update.chat_id, text)
    return False
