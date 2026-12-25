"""The managed-bot lifecycle: a bot a person places under this adapter's management.

Telegram lets a person connect a bot to theirs; the adapter asks for one with a request button,
stores the token the API hands back, and afterwards acts for that bot on the owner's command. The
token is a credential: it lives only in the store's 0600 state file, is never logged, and is never
echoed in a message — `/managedbot send` is the only thing that puts it to work, behind the
config's enabled flag and a literal "yes". The bot's username rides the managed_bot update; a row
stored before the parse read one lists as "@(unknown)" until it is rotated.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from airlie.config.schema import TelegramManagedSpec
from airlie.serve.telegram.clients import TelegramBot
from airlie.serve.telegram.store import Account, TelegramStore

if TYPE_CHECKING:
    from airlie.serve.telegram.handler import Update

NOT_ENABLED = "Managed bots are not enabled on this adapter."
"""The polite refusal every entry point gives while telegram.managed.enabled is false."""

NO_STORED = "No managed bot stored yet."
"""What the owner hears when there is no row to act on."""


async def request(update: Update, bot: TelegramBot, cfg: TelegramManagedSpec) -> bool:
    """Offer the person the button that connects a managed bot. True when the button went out;
    False, with a polite message, while the feature is off."""
    if not cfg.enabled:
        await bot.send_message(update.chat_id, NOT_ENABLED)
        return False
    # The request_managed_bot button makes Telegram ask the person which bot to connect, then
    # deliver a managed_bot update — handle_created's input. One request flow at a time, so the
    # request id is a fixed 1.
    # request_managed_bot is a KeyboardButton field: a reply keyboard, not an inline one. An inline
    # button carrying it is refused whole ("Text buttons are not allowed in the inline keyboard").
    button = {
        "text": "Create managed bot",
        "request_managed_bot": {"request_id": 1, "suggested_name": "airlie-agent"},
    }
    await bot.send_message(
        update.chat_id,
        "Press the button to place a bot under this adapter's management.",
        reply_markup={
            "keyboard": [[button]],
            "one_time_keyboard": True,
            "resize_keyboard": True,
        },
    )
    return True


async def handle_created(update: Update, bot: TelegramBot, store: TelegramStore) -> None:
    """Store the token of the managed bot a managed_bot update named, and tell the owner.

    The username comes from the update's bot object; a row without one still lists, as "@(unknown)".
    The confirmation never names the token.

    Idempotent per bot: Telegram can deliver one creation as both the `managed_bot` update and the
    `managed_bot_created` receipt message, and the second arrival of the same bot must store nothing
    and say nothing — a second "already stored" receipt reads as an error for a creation that is
    fine. A row for a *different* bot is the one case worth telling the owner about."""
    owner = update.telegram_user_id
    existing = store.get_managed(owner)
    if existing is not None:
        if existing.bot_id and existing.bot_id == update.managed_bot_id:
            return  # the same creation arriving twice: already stored, stay silent
        await bot.send_message(
            str(owner), "You already have a managed bot stored; /managedbot rotate replaces its token."
        )
        return
    if not update.managed_bot_id:
        # The update carried no bot object: there is no id the token methods would accept, and the
        # owner's id would be refused with "user is not a bot".
        await bot.send_message(str(owner), "Managed bot update carried no bot id; nothing stored.")
        return
    token = await bot.get_managed_bot_token(update.managed_bot_id)
    store.save_managed(owner, update.bot_username, str(token), update.managed_bot_id)
    await bot.send_message(str(owner), "Managed bot stored; /managedbot lists it.")


async def command(
    update: Update,
    account: Account | None,
    args: list[str],
    bot: TelegramBot,
    store: TelegramStore,
    cfg: TelegramManagedSpec,
) -> bool:
    """/managedbot and its subcommands. True when this answered the message; False for anything
    else, so the caller's unknown-command path still gets its turn.

    `account` rides the signature for the dispatch's symmetry: these commands act as the owner's
    Telegram identity, not as an airlie person, so nothing reads it. The token is never printed —
    only used. The store keeps one row per owner: the bare command lists the caller's own, and with
    nothing stored it offers the create button instead, because a dead end is the one answer that
    leaves the person with nowhere to go."""
    owner = update.telegram_user_id
    if not args:
        managed = store.get_managed(owner)
        if managed is None:
            await request(update, bot, cfg)
            return True
        await bot.send_message(
            update.chat_id,
            f"owner {managed.telegram_user_id} bot @{managed.bot_username or '(unknown)'}",
        )
        return True
    sub = args[0].lower()
    if sub == "rotate":
        return await _rotate(update, bot, store, cfg, owner)
    if sub == "access":
        return await _access(update, bot, store, owner, args)
    if sub == "send":
        return await _send(update, bot, store, cfg, owner, args)
    return False


async def _rotate(
    update: Update, bot: TelegramBot, store: TelegramStore, cfg: TelegramManagedSpec, owner: str
) -> bool:
    """Replace the stored token with a fresh one from Telegram: the old token stops working."""
    if not cfg.enabled:
        await bot.send_message(update.chat_id, NOT_ENABLED)
        return True
    managed = store.get_managed(owner)
    if managed is None:
        await bot.send_message(update.chat_id, NO_STORED)
        return True
    if not managed.bot_id:
        await bot.send_message(update.chat_id, "Stored row has no bot id; rotate cannot run.")
        return True
    token = await bot.replace_managed_bot_token(managed.bot_id)
    store.save_managed(owner, managed.bot_username, str(token), managed.bot_id)
    await bot.send_message(update.chat_id, "Managed bot token rotated; the old token no longer works.")
    return True


async def _access(
    update: Update, bot: TelegramBot, store: TelegramStore, owner: str, args: list[str]
) -> bool:
    """Set who may use the managed bot: the subcommand's word is the setting itself, so
    `access on` is is_access_restricted True and `access off` False."""
    managed = store.get_managed(owner)
    if managed is None:
        await bot.send_message(update.chat_id, NO_STORED)
        return True
    if len(args) != 2 or args[1].lower() not in ("on", "off"):
        await bot.send_message(update.chat_id, "Usage: /managedbot access on|off")
        return True
    if not managed.bot_id:
        await bot.send_message(update.chat_id, "Stored row has no bot id; access cannot be set.")
        return True
    restricted = args[1].lower() == "on"
    await bot.set_managed_bot_access_settings(managed.bot_id, is_access_restricted=restricted)
    await bot.send_message(
        update.chat_id,
        "Managed bot access restricted." if restricted else "Managed bot access opened.",
    )
    return True


async def _send(
    update: Update,
    bot: TelegramBot,
    store: TelegramStore,
    cfg: TelegramManagedSpec,
    owner: str,
    args: list[str],
) -> bool:
    """Send one message as the managed bot: the stored token runs a temporary Bot client that is
    closed right after, and the confirmation never names the token."""
    if not cfg.enabled:
        await bot.send_message(update.chat_id, NOT_ENABLED)
        return True
    managed = store.get_managed(owner)
    if managed is None or not managed.token:
        await bot.send_message(update.chat_id, NO_STORED)
        return True
    # The trailing literal "yes" is the confirmation: a send speaks as the managed bot, so it only
    # happens when the person typed it.
    rest = args[1:]
    confirmed = bool(rest) and rest[-1] == "yes"
    if confirmed:
        rest = rest[:-1]
    target = ""
    text = ""
    i = 0
    while i < len(rest):
        if rest[i] == "--chat-id" and i + 1 < len(rest):
            target = rest[i + 1]
            i += 2
        elif rest[i] == "--text" and i + 1 < len(rest):
            # Everything up to the next flag is the message: a send is typed by a person, and cutting
            # it at the first space would halve every sentence longer than two words.
            words: list[str] = []
            i += 1
            while i < len(rest) and not rest[i].startswith("--"):
                words.append(rest[i])
                i += 1
            text = " ".join(words)
        else:
            i += 1
    if not confirmed or not target or not text:
        await bot.send_message(update.chat_id, "Usage: /managedbot send --chat-id <id> --text <text> yes")
        return True
    sender = TelegramBot(managed.token, timeout=15.0)  # the token rides the client's URL, not a log
    try:
        await sender.send_message(target, text)
    finally:
        await sender.close()
    await bot.send_message(update.chat_id, "Sent as the managed bot.")
    return True
