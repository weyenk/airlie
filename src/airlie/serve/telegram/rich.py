"""Replies as Telegram rich message blocks.

sendMessage carries MarkdownV2, and a structured answer — headings, lists, code — arrives as a wall
of escaped punctuation. Rich messages carry the same content as real blocks, and this module is the
small, pure builder between a reply's Markdown-ish text and those blocks: what it recognizes becomes
a block, and what it does not passes through as paragraph text with its markers intact (markdown.py
serves sendMessage and is deliberately not run here). Every send has a plain fallback, so a rich
refusal never costs the person the answer.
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

MAX_BUTTONS = 8
"""One buttons block holds 1-8 buttons shown in a single row; a ninth would be dropped, not sent."""

_FENCE = "```"


def blocks_for(text: str, *, buttons: list[tuple[str, str]] | None = None) -> list[dict[str, Any]]:
    """Compact Markdown-ish text as InputRichBlock dicts.

    Recognized: ``#`` and ``##`` headings, runs of ``-`` items grouped into one list block, fenced
    code (the fence's language tag rides along when it has one), and blank-line-separated paragraphs.
    Everything else — bold and link markers, tables, deeper headings — is paragraph text with its
    markers intact: a construct Telegram cannot render is still readable words, which is the whole
    point of the fallback below.
    """
    blocks: list[dict[str, Any]] = []
    lines = text.split("\n")
    paragraph: list[str] = []
    items: list[str] = []

    def flush_paragraph() -> None:
        if paragraph:
            blocks.append({"type": "paragraph", "text": "\n".join(paragraph)})
            paragraph.clear()

    def flush_items() -> None:
        if items:
            blocks.append(
                {
                    "type": "list",
                    "items": [{"blocks": [{"type": "paragraph", "text": item}]} for item in items],
                }
            )
            items.clear()

    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if stripped.startswith(_FENCE):
            flush_paragraph()
            flush_items()
            language = stripped[len(_FENCE) :].strip()
            body: list[str] = []
            i += 1
            while i < len(lines) and lines[i].strip() != _FENCE:
                body.append(lines[i])
                i += 1
            code: dict[str, Any] = {"type": "pre", "text": "\n".join(body)}
            if language:
                code["language"] = language
            blocks.append(code)
            i += 1  # the closing fence is markup, not body
            continue
        if stripped.startswith("## "):
            flush_paragraph()
            flush_items()
            blocks.append({"type": "heading", "text": stripped[3:].strip(), "size": 2})
        elif stripped.startswith("# "):
            flush_paragraph()
            flush_items()
            blocks.append({"type": "heading", "text": stripped[2:].strip(), "size": 1})
        elif stripped.startswith("- "):
            flush_paragraph()
            items.append(stripped[2:].strip())
        elif not stripped:
            flush_paragraph()
            flush_items()
        else:
            flush_items()
            paragraph.append(stripped)
        i += 1
    flush_paragraph()
    flush_items()
    if buttons:
        # The row comes last: buttons answer the text above them, the way an inline keyboard sits
        # under a message. Beyond the row's eight, the rest are dropped rather than sent.
        blocks.append(
            {
                "type": "buttons",
                "buttons": [{"text": label, "callback_data": data} for label, data in buttons[:MAX_BUTTONS]],
            }
        )
    return blocks


def rich_for(text: str, *, buttons: list[tuple[str, str]] | None = None) -> dict[str, Any]:
    """A rich message payload: exactly one of html/markdown/blocks is allowed, and blocks is this
    builder's — the other two would put the parsing back on Telegram's side."""
    return {"blocks": blocks_for(text, buttons=buttons)}


async def send_rich(
    bot: TelegramBot,
    chat_id: int | str,
    text: str,
    *,
    thread_id: int = 0,
    buttons: list[tuple[str, str]] | None = None,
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
            rich_for(text, buttons=buttons),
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
    buttons: list[tuple[str, str]] | None = None,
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
        buttons=buttons,
        business_connection_id=business_connection_id,
    ):
        return True
    if thread:
        await bot.send_message(update.chat_id, text, message_thread_id=thread)
    else:
        await bot.send_message(update.chat_id, text)
    return False
