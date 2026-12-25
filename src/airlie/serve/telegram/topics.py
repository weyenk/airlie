"""One airlie thread per forum topic.

A chat with topics runs several conversations at once, and each topic needs its own thread so two
topics never share a history. This module is the mapping: it resolves a topic message to its thread
row — creating the row the first time — keeps the rows' names in step with Telegram's service
messages, and answers the /topic command that lists, opens and renames them. The store's topic_chats
table is the truth; the module keeps no state of its own. The handler dispatches to these functions
with its own dependencies — nothing here decides on its own whether an update is a topic's.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from airlie.serve.telegram.clients import TelegramBot
from airlie.serve.telegram.store import Account, TelegramStore, TopicChatRow

if TYPE_CHECKING:
    # Imported only for annotations: the handler dispatches to this module, so a runtime import of
    # Update back into handler would close the circle.
    from airlie.serve.telegram.handler import Update


def thread_target(update: Update, *, enabled: bool = True) -> dict[str, Any]:
    """The send_message kwargs that land a reply in the update's topic; empty when the chat has none
    or the topics feature is off — with the feature off, a forum chat behaves as if it had no topics
    and every reply lands in General."""
    if not enabled or not update.message_thread_id:
        return {}
    return {"message_thread_id": update.message_thread_id}


async def resolve_thread(
    store: TelegramStore,
    telegram_user_id: str,
    chat_id: str,
    message_thread_id: int,
    kind: str = "plain",
    selection: str = "",
    name: str = "",
) -> TopicChatRow:
    """The thread this topic maps to: the row it already has, or one born now.

    Async because the handler awaits it as part of handling an update; the work itself is the store's.
    An existing row is returned as it stands — a later call's kind/selection/name describe the topic
    only when the row is new, because renaming and selections have their own store calls.
    """
    thread = str(message_thread_id)
    existing = store.topic_chat(telegram_user_id, chat_id, thread)
    if existing is not None:
        return existing
    row = TopicChatRow(store.new_thread_id(), telegram_user_id, chat_id, thread, kind, selection, name)
    store.save_topic_chat(row)
    return row


async def handle_service(update: Update, bot: TelegramBot, store: TelegramStore) -> bool:
    """True when this update was a forum topic service message the module handled.

    Service messages carry no words to answer; they only keep the store's names in step with
    Telegram's. A topic the adapter has not seen before is new here (forum_topic_created): its thread
    is born with the name. A topic it already knows (forum_topic_edited, or a replay of the create)
    only changes name. `bot` goes unused on purpose — nothing is sent: the person changed the topic
    in Telegram's own UI, not through the bot.
    """
    if update.kind != "message" or not (update.topic_name or update.topic_service):
        return False
    if not update.topic_name:
        return True  # an icon-only edit changes nothing the store keeps
    if store.topic_chat(update.telegram_user_id, update.chat_id, str(update.message_thread_id)) is None:
        await resolve_thread(
            store, update.telegram_user_id, update.chat_id, update.message_thread_id, name=update.topic_name
        )
    else:
        row = await resolve_thread(store, update.telegram_user_id, update.chat_id, update.message_thread_id)
        store.rename_topic(row, update.topic_name)
    return True


async def command(
    update: Update,
    account: Account | None,
    args: list[str],
    bot: TelegramBot,
    store: TelegramStore,
) -> bool:
    """True when /topic consumed the command: list the chat's topics, open one, or rename one.

    False for anything else, so the handler's "unknown command" answer stands. An unlinked account is
    told so politely and the command counts as consumed — there is nothing to list without an
    identity. Replies ride the topic the command was typed in, via `thread_target`.
    """
    if account is None:
        await bot.send_message(
            update.chat_id,
            "This account is not linked yet. Send /link <code> first.",
            **thread_target(update),
        )
        return True
    if not args:
        rows = _topic_rows(store, update.telegram_user_id, update.chat_id)
        if not rows:
            await bot.send_message(
                update.chat_id, "No topics yet. /topic new <name> opens one.", **thread_target(update)
            )
            return True
        listing = "\n".join(f"thread {row.message_thread_id} — {row.name}" for row in rows)
        await bot.send_message(update.chat_id, f"Topics:\n{listing}", **thread_target(update))
        return True
    sub = args[0].lower()
    if sub == "new":
        if len(args) < 2:
            await bot.send_message(update.chat_id, "Usage: /topic new <name>", **thread_target(update))
            return True
        name = " ".join(args[1:])
        created = await bot.create_forum_topic(update.chat_id, name)
        assert isinstance(created, dict)
        thread_id = int(created["message_thread_id"])
        row = await resolve_thread(store, update.telegram_user_id, update.chat_id, thread_id)
        store.rename_topic(row, name)
        await bot.send_message(
            update.chat_id, f"Topic {name} opened at thread {thread_id}.", **thread_target(update)
        )
        return True
    if sub == "rename":
        usage = "Usage: /topic rename <message_thread_id> <name>"
        if len(args) < 3:
            await bot.send_message(update.chat_id, usage, **thread_target(update))
            return True
        try:
            thread_id = int(args[1])
        except ValueError:
            await bot.send_message(update.chat_id, usage, **thread_target(update))
            return True
        name = " ".join(args[2:])
        # The lookup is keyed on this account and chat, so a row found here is the caller's own:
        # another account's topic for the same thread reads as missing and is refused.
        owned = store.topic_chat(update.telegram_user_id, update.chat_id, str(thread_id))
        if owned is None:
            await bot.send_message(
                update.chat_id,
                f"No topic thread {thread_id} in this chat — /topic lists the ones you own.",
                **thread_target(update),
            )
            return True
        await bot.edit_forum_topic(update.chat_id, thread_id, name=name)
        store.rename_topic(owned, name)
        await bot.send_message(
            update.chat_id, f"Topic {thread_id} renamed to {name}.", **thread_target(update)
        )
        return True
    return False


def _topic_rows(store: TelegramStore, telegram_user_id: str, chat_id: str) -> list[TopicChatRow]:
    """One chat's topic rows, oldest first.

    The store exposes no list call for topic_chats, so /topic reads the table through the store's
    own connection; the selected columns are the schema's in TopicChatRow's order.
    """
    rows = store.conn.execute(
        "select thread_id, telegram_user_id, chat_id, message_thread_id, kind, selection, name "
        "from topic_chats where telegram_user_id = ? and chat_id = ? order by updated",
        (telegram_user_id, chat_id),
    ).fetchall()
    return [TopicChatRow(*row) for row in rows]
