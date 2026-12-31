"""Bot-to-bot guards: what the adapter does with a message another bot sent.

Two bots that answer each other can loop forever — A replies to B, B answers the reply, and on it
goes until something stops it. Everything here bounds that exchange: an allowlist decides whose
bots may be answered at all, a seen-set keeps a replay from answering twice, a per-sender window
caps replies per hour, and a depth cap bounds the chain inside one chat. A refusal is silent on
purpose: an error reply would hand the other bot something to answer, so silence is the loop-safe
answer. A human speaking in the same chat breaks the chain, and the depth starts over.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING

from airlie.config.schema import TelegramBot2BotSpec
from airlie.serve.telegram import topics
from airlie.serve.telegram.clients import AirlieClient, AirlieHTTP, TelegramAPI, TelegramBot
from airlie.serve.telegram.store import Account, TelegramStore

if TYPE_CHECKING:
    from airlie.serve.telegram.handler import Update

log = logging.getLogger("airlie.telegram.bot2bot")

MAX_MESSAGE = 4096
"""The Bot API's whole-message ceiling — the same slice the handler puts on its own replies."""

RATE_WINDOW_S = 3600.0
"""The rate window is one hour: the config field it caps is called max_replies_per_hour."""


async def guard(
    store: TelegramStore, update: Update, cfg: TelegramBot2BotSpec, now: float
) -> tuple[bool, str]:
    """Whether this update may be answered, and the reason it may not.

    The order is the cheapness of the checks: a human sender costs nothing to refuse, then an
    unallowlisted bot, then a replay, then the sender's rate window (which counts an allowed
    reply), then the chat's depth. The caller logs the reason and sends nothing — an answer to a
    refused message would only feed the loop."""
    if not cfg.enabled:
        return False, "disabled"
    if not update.sender_is_bot:
        return False, "not a bot"
    allowed = [name.lower() for name in cfg.allowed_bots]
    if not allowed or update.sender_username.lower() not in allowed:
        return False, "not allowlisted"
    # The seen key is the (chat, message) pair: message ids are per-chat, so one chat's replay must
    # not refuse the same id arriving in another chat.
    if update.message_id and store.seen(str(update.chat_id), update.message_id):
        return False, "replay"
    key = f"bot:{update.telegram_user_id}"
    if not store.rate_allow(key, now, RATE_WINDOW_S, cfg.max_replies_per_hour):
        return False, "rate"
    if store.depth_of(str(update.chat_id), cfg.depth_idle_s) >= cfg.max_depth:
        return False, "depth"
    store.mark_seen(str(update.chat_id), update.message_id)
    return True, ""


async def handle(
    update: Update,
    bot: TelegramBot,
    airlie: AirlieClient,
    store: TelegramStore,
    account: Account | None,
    cfg: TelegramBot2BotSpec,
    now: float,
    *,
    topics_enabled: bool = True,
) -> None:
    """Answer one allowed bot-to-bot message; stay silent for everything else.

    A refusal is logged with its reason and sends nothing. An allowed message bumps the chat's
    depth, runs a minimal plain turn under the bot sender's own linked airlie credential (never a
    shared key), and sends the reply back to the chat that asked — in the topic the message landed
    in, so an answer to a topic question does not land in General. A failed turn or send is logged
    and sends nothing: silence cannot feed the loop."""
    ok, reason = await guard(store, update, cfg, now)
    if not ok:
        log.warning(
            "bot-to-bot refused (%s): sender %s, chat %s", reason, update.telegram_user_id, update.chat_id
        )
        return
    linked = store.account(update.telegram_user_id)
    if linked is None:
        log.warning("bot-to-bot refused (unlinked): sender %s has no airlie account", update.telegram_user_id)
        return
    store.bump_depth(str(update.chat_id), cfg.depth_idle_s)
    token = account.airlie_token if account is not None else linked.airlie_token
    try:
        reply = await _turn(airlie, token, update.text)
        if reply:
            await bot.send_message(
                update.chat_id,
                reply[:MAX_MESSAGE],
                **topics.thread_target(update, enabled=topics_enabled),
            )
    except (AirlieHTTP, TelegramAPI) as e:
        log.warning("bot-to-bot reply failed: %s", e)


async def reset_for_human(store: TelegramStore, chat_id: str) -> None:
    """A human message in a chat breaks the exchange chain: the caller invokes this so the depth
    starts over for whoever speaks next."""
    store.reset_depth(str(chat_id))


async def _turn(airlie: AirlieClient, token: str, text: str) -> str:
    """One plain-chat turn in a fresh ephemeral thread: the bot's message in, the reply text out.

    The turn route opens the thread on the spot — the same way the handler's own `tg-` ids work,
    and the only way a thread can carry a name this module chooses, because the threads route
    picks its ids itself — and the `b2b-` prefix marks the thread as bot-to-bot in the listing.
    Only text-delta events are read: a bot sender has no tools to approve and no preview to
    stream."""
    thread_id = f"b2b-{uuid.uuid4().hex}"
    message = {"id": f"t-{uuid.uuid4().hex}", "role": "user", "parts": [{"type": "text", "text": text}]}
    # A bot-to-bot exchange happens in a room others can read: recall stays out of it.
    body = {"id": thread_id, "kind": "plain", "messages": [message], "private": False}
    parts: list[str] = []
    async for event in airlie.stream("/v1/airlie/chat/turn", token, body):
        kind = event.get("type", "")
        if kind == "text-delta":
            # The deltas carry `delta`; `text` is the message part's field, not the event's.
            parts.append(str(event.get("delta", "")))
        elif kind == "error":
            # A failed turn must not be silent: the loop stays quiet on purpose, but the operator's
            # log is where a bot-to-bot exchange dying gets explained.
            log.warning("bot-to-bot turn failed: %s", event.get("errorText", ""))
            return ""
    return "".join(parts).strip()
