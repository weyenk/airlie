"""The business-bot seam: the adapter answering on behalf of a connected business account.

Three update kinds land here. A `business_connection` remembers the rights the owner granted and
confirms them to the owner by DM. A `business_message` runs one minimal plain turn as the linked
person and, only when the rights allow it, replies on the account's behalf and marks the message
read. `deleted_business_messages` is the owner's own tidying: it is logged and nothing else
happens, because there is nothing to answer and nothing to undo.

Every entry point is best-effort: a business failure is logged, never raised into the poll loop,
and never costs the owner a message they did not ask for. The token and the owner's credential
never appear in a log line.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import TYPE_CHECKING

from airlie.config.schema import TelegramBusinessSpec
from airlie.serve.telegram.clients import AirlieClient, TelegramAPI, TelegramBot
from airlie.serve.telegram.store import Account, BusinessConnection, TelegramStore

if TYPE_CHECKING:  # handler owns the Update type; importing it at run time would close the loop once
    from airlie.serve.telegram.handler import Update  # the dispatcher wires this module into handler

log = logging.getLogger("airlie.telegram.business")

SEND_DRAFT = "business_send"
"""The confirmation action of a drafted customer reply; the store gives it a longer life."""

DELETE_USAGE = "Usage: /business delete <connection_id> <message_id> [<message_id>...] yes"


async def handle_connection(
    update: Update, bot: TelegramBot, store: TelegramStore, cfg: TelegramBusinessSpec
) -> None:
    """A `business_connection` update: store the rights and whether the connection is on, then tell the
    owner. A new connection is stored only with the feature on and the owner linked; a change to a
    stored one is always recorded, so a revocation is never lost. Never raises."""
    owner = update.telegram_user_id
    try:
        linked = store.account(owner) is not None
        if store.get_business(update.business_connection_id) is None and not (cfg.enabled and linked):
            log.info(
                "business connection %s ignored: feature off or owner not linked",
                update.business_connection_id,
            )
            return
        store.save_business(
            update.business_connection_id,
            owner,
            rights=update.business_rights,
            is_enabled=update.business_enabled,
        )
        if not linked:
            return
        if not update.business_enabled:
            text = f"Business connection {update.business_connection_id} is off; nothing will be answered."
        else:
            granted = ", ".join(f"`{name}`" for name, ok in sorted(update.business_rights.items()) if ok)
            text = f"Business connection {update.business_connection_id} saved."
            text += f" Rights: {granted}." if granted else " No rights granted."
        await bot.send_message(owner, text)
    except Exception:
        log.exception("business connection %s could not be handled", update.business_connection_id)


async def handle_message(
    update: Update,
    bot: TelegramBot,
    airlie: AirlieClient,
    store: TelegramStore,
    cfg: TelegramBusinessSpec,
) -> None:
    """A `business_message`: one plain turn as the connection's owner, then act on the account's
    behalf — but only within the stored rights.

    The actor is the owner, never the customer: a business message arrives from the customer, who has
    no airlie account and no business here — answering "for the business" means the owner's person
    and the owner's credential. The gates (business enabled, the connection known, the owner linked,
    text to answer) log and return; anything that fails along the way is logged and sends nothing,
    so a business chat never hears an error it did not cause."""
    try:
        if not cfg.enabled:
            log.info("business message ignored: telegram.business.enabled is false")
            return
        business = store.get_business(update.business_connection_id)
        if business is None:
            log.info("business message ignored: connection %s is not stored", update.business_connection_id)
            return
        if not business.is_enabled:
            log.info("business message ignored: connection %s is off", business.connection_id)
            return
        if update.telegram_user_id == business.telegram_user_id:
            return  # the owner writing to a customer; answering would speak over them
        account = store.account(business.telegram_user_id)
        if account is None:
            log.info("business message ignored: owner %s has no linked account", business.telegram_user_id)
            return
        if not update.text:
            log.info("business message %s carries no text; there is nothing to answer", update.message_id)
            return
        await _turn_and_act(update, bot, airlie, store, account, business, cfg)
    except Exception:
        log.exception("business message %s failed", update.message_id)


async def _turn_and_act(
    update: Update,
    bot: TelegramBot,
    airlie: AirlieClient,
    store: TelegramStore,
    account: Account,
    business: BusinessConnection,
    cfg: TelegramBusinessSpec,
) -> None:
    """One throwaway thread per business message: messages arrive from many clients at once, and a
    business chat is not the owner's own DM thread, so nothing of it may persist between turns."""
    thread_id = f"biz-{uuid.uuid4().hex}"
    message = {
        "id": f"t-{uuid.uuid4().hex}",
        "role": "user",
        "parts": [{"type": "text", "text": update.text}],
    }
    # A business conversation is a room the customer is in: recall (the owner's private memory)
    # stays out of it.
    body = {"id": thread_id, "kind": "plain", "messages": [message], "private": False}
    reply_parts: list[str] = []
    async for event in airlie.stream("/v1/airlie/chat/turn", account.airlie_token, body):
        if event.get("type") == "text-delta":
            reply_parts.append(str(event.get("delta", "")))
        elif event.get("type") == "error":
            log.warning("business turn failed, nothing sent: %s", event.get("errorText", ""))
            return
    reply = "".join(reply_parts).strip()
    can_reply = bool(business.rights.get("can_reply") and reply)
    if can_reply and not cfg.auto_reply:
        await _offer_draft(update, bot, store, business, reply)
        return
    if can_reply:
        await bot.send_message(update.chat_id, reply, business_connection_id=update.business_connection_id)
    if business.rights.get("can_read_messages"):
        await bot.read_business_message(update.business_connection_id, int(update.chat_id), update.message_id)


async def _offer_draft(
    update: Update, bot: TelegramBot, store: TelegramStore, business: BusinessConnection, reply: str
) -> None:
    """Show the owner the reply before the customer sees it: Send or Discard."""
    token = uuid.uuid4().hex
    draft = {
        "connection": business.connection_id,
        "chat": update.chat_id,
        "message": update.message_id,
        "text": reply[:4096],
    }
    store.save_confirmation(token, business.telegram_user_id, SEND_DRAFT, json.dumps(draft))
    buttons = [
        {"text": "Send", "callback_data": f"confirm:{token}"},
        {"text": "Discard", "callback_data": f"cancel:{token}"},
    ]
    await bot.send_message(
        business.telegram_user_id,
        f"Customer wrote:\n{update.text[:1000]}\n\nDraft reply:\n{reply[:2500]}",
        {"inline_keyboard": [buttons]},
    )


async def send_draft(target: str, bot: TelegramBot, store: TelegramStore, cfg: TelegramBusinessSpec) -> None:
    """The owner approved a draft: send it, if the connection still allows that."""
    draft = json.loads(target)
    business = store.get_business(draft["connection"])
    if business is None:
        return
    if not (cfg.enabled and business.is_enabled and business.rights.get("can_reply")):
        await bot.send_message(
            business.telegram_user_id, "Not sent: the connection no longer allows replies."
        )
        return
    await bot.send_message(draft["chat"], draft["text"], business_connection_id=business.connection_id)
    if business.rights.get("can_read_messages"):
        await bot.read_business_message(business.connection_id, int(draft["chat"]), draft["message"])
    await bot.send_message(business.telegram_user_id, "Sent.")


async def handle_deleted(update: Update) -> None:
    """`deleted_business_messages`: the owner removed messages themselves. The log line is the whole
    response — no outbound call, because there is nothing to answer and nothing to undo."""
    log.info(
        "business messages deleted on connection %s in chat %s",
        update.business_connection_id,
        update.chat_id,
    )


async def command(
    update: Update,
    account: Account | None,
    args: list[str],
    bot: TelegramBot,
    store: TelegramStore,
    cfg: TelegramBusinessSpec,
) -> bool:
    """The `/business` command family: `rights` shows the stored rights as granted/not, `delete`
    removes messages on the account's behalf behind its gates. True when this module handled the
    call (a refusal counts — it said why); False for anything else, so the caller's own command list
    carries on."""
    if not args:
        return False
    sub = args[0].lower()
    if sub == "rights":
        await _show_rights(update, account, bot, store)
        return True
    if sub == "delete":
        await _delete(update, args[1:], bot, store, cfg)
        return True
    return False


async def _show_rights(
    update: Update, account: Account | None, bot: TelegramBot, store: TelegramStore
) -> None:
    if account is None:
        await bot.send_message(update.chat_id, "This account is not linked.")
        return
    connections = _connections(store, account.telegram_user_id)
    if not connections:
        await bot.send_message(update.chat_id, "No business connections stored.")
        return
    lines = []
    for conn in connections:
        rights = ", ".join(f"`{name}`={'yes' if ok else 'no'}" for name, ok in sorted(conn.rights.items()))
        suffix = "" if conn.is_enabled else " (disabled)"
        lines.append(f"{conn.connection_id}{suffix}: {rights or 'no rights'}")
    await bot.send_message(update.chat_id, "Business connections:\n" + "\n".join(lines))


def _connections(store: TelegramStore, telegram_user_id: str) -> list[BusinessConnection]:
    """One owner's stored connections, oldest first. The store has no list-by-owner method and its
    file belongs to the foundation, so the read goes straight to the store's own table — read-only,
    and the row shape is the store's own."""
    rows = store.conn.execute(
        "select connection_id, telegram_user_id, rights, is_enabled from business_connections "
        "where telegram_user_id = ? order by updated",
        (telegram_user_id,),
    ).fetchall()
    return [BusinessConnection(row[0], row[1], json.loads(row[2]), bool(row[3])) for row in rows]


async def _delete(
    update: Update, rest: list[str], bot: TelegramBot, store: TelegramStore, cfg: TelegramBusinessSpec
) -> None:
    """Deleting messages on the account's behalf, behind five gates: business enabled, the connection
    is the caller's own, the stored rights grant a delete, `delete` is an allowed mutation action, and
    the person typed the literal `yes` as the last word. Any gate that refuses says why and deletes
    nothing."""
    if len(rest) < 3:
        await bot.send_message(update.chat_id, DELETE_USAGE)
        return
    connection_id = rest[0]
    message_args = rest[1:-1]
    if not cfg.enabled:
        await bot.send_message(update.chat_id, "Business is off on this adapter (telegram.business.enabled).")
        return
    business = store.get_business(connection_id)
    if business is None:
        await bot.send_message(update.chat_id, f"No business connection {connection_id} stored.")
        return
    if business.telegram_user_id != update.telegram_user_id:
        # The connection acts for its owner's business: another account deleting on it would be
        # removing messages from a business the caller does not run.
        await bot.send_message(
            update.chat_id,
            f"Connection {connection_id} belongs to another account; only its owner may delete.",
        )
        return
    if not (
        business.rights.get("can_delete_sent_messages") or business.rights.get("can_delete_all_messages")
    ):
        await bot.send_message(update.chat_id, f"Connection {connection_id} grants no delete rights.")
        return
    if "delete" not in cfg.mutation_actions:
        await bot.send_message(
            update.chat_id,
            "Deleting is not an allowed mutation action (telegram.business.mutation_actions).",
        )
        return
    if rest[-1] != "yes":
        await bot.send_message(
            update.chat_id, f"Deleting needs the literal yes as the last word.\n{DELETE_USAGE}"
        )
        return
    try:
        message_ids = [int(value) for value in message_args]
    except ValueError:
        await bot.send_message(update.chat_id, DELETE_USAGE)
        return
    try:
        await bot.delete_business_messages(connection_id, message_ids)
    except TelegramAPI as e:
        log.warning("business delete failed for %s: %s", connection_id, e)
        return
    await bot.send_message(update.chat_id, f"Deleted {len(message_ids)} messages from {connection_id}.")
