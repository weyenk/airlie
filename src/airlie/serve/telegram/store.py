"""The adapter's own state: one row per provisioned Telegram account, per chat, per pending approval,
per pending confirmation, per in-flight turn. The auth database owns identity; this file owns what the
adapter itself needs between webhook calls, and it is the only place the raw per-user credential is kept
(auth keeps its digest). The file is created 0600: a copy of it signs in as every linked person.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
create table if not exists accounts (
    telegram_user_id text primary key,
    airlie_user_id text not null,
    airlie_token text not null,
    linked_at real not null);
create table if not exists chats (
    thread_id text primary key,
    telegram_user_id text not null,
    chat_id text not null,
    kind text not null,
    selection text not null default '',
    model text not null default '',
    updated real not null,
    unique (telegram_user_id, chat_id));
create table if not exists approvals (
    approval_id text primary key,
    thread_id text not null,
    tool_name text not null default '',
    created real not null);
create table if not exists confirmations (
    token text primary key,
    telegram_user_id text not null,
    action text not null,
    target text not null default '',
    created real not null);
create table if not exists turns (
    thread_id text primary key,
    telegram_user_id text not null,
    started real not null);
create table if not exists topic_chats (
    thread_id text primary key,
    telegram_user_id text not null,
    chat_id text not null,
    message_thread_id text not null,
    kind text not null,
    selection text not null default '',
    name text not null default '',
    updated real not null,
    unique (telegram_user_id, chat_id, message_thread_id));
create table if not exists bot2bot_seen (
    chat_id text not null,
    message_id integer not null,
    seen_at real not null,
    primary key (chat_id, message_id));
create table if not exists bot2bot_rate (
    sender_key text primary key,
    count integer not null,
    window_start real not null);
create table if not exists bot2bot_depth (
    sender_key text primary key,
    depth integer not null,
    updated real not null default 0);
create table if not exists managed_bots (
    telegram_user_id text primary key,
    bot_username text not null default '',
    bot_id integer not null default 0,
    token text not null default '',
    created real not null);
create table if not exists business_connections (
    connection_id text primary key,
    telegram_user_id text not null,
    rights text not null,
    is_enabled integer not null,
    updated real not null);
"""

CONFIRM_TTL_S = 600.0
"""A confirmation token stays valid this long: a person taps Confirm while reading the prompt."""

LONG_TTL_ACTIONS = {"business_send": 86400.0}
"""Actions that wait longer: a drafted customer reply is read when the owner next looks."""


@dataclass(frozen=True)
class Account:
    telegram_user_id: str
    airlie_user_id: str
    airlie_token: str


@dataclass(frozen=True)
class ChatRow:
    thread_id: str
    telegram_user_id: str
    chat_id: str
    kind: str
    selection: str
    model: str = ""


@dataclass(frozen=True)
class Pending:
    token: str
    telegram_user_id: str
    action: str
    target: str


@dataclass(frozen=True)
class TopicChatRow:
    """One forum topic's own chat: its thread, its sender, and what the topic acts on next."""

    thread_id: str
    telegram_user_id: str
    chat_id: str
    message_thread_id: str
    kind: str
    selection: str
    name: str = ""
    """The topic's display name as Telegram last told us, so /topic list can show it."""


@dataclass(frozen=True)
class ManagedBot:
    """A bot a person placed under this bot's management. The token is a credential: it lives only in
    this table (inside the 0600 state file) and is never logged."""

    telegram_user_id: str
    bot_username: str
    token: str
    bot_id: int = 0
    """The managed bot's own user id: the token and access methods ask for it, never the owner's."""


@dataclass(frozen=True)
class BusinessConnection:
    """A connection to a business account, with the rights the bot holds on it."""

    connection_id: str
    telegram_user_id: str
    rights: dict[str, bool]
    is_enabled: bool


class TelegramStore:
    def __init__(self, path: Path, *, now: Callable[[], float] = time.time) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._now = now
        fresh = not path.exists()
        self.conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.conn.execute("pragma journal_mode=wal")
        seen_columns = {row[1] for row in self.conn.execute("pragma table_info(bot2bot_seen)")}
        if seen_columns and "chat_id" not in seen_columns:
            # The old replay cache has no chat in its rows, so it cannot be migrated faithfully.
            # Clear only that cache; the composite key below is what keeps cross-chat ids distinct.
            self.conn.execute("drop table bot2bot_seen")
        self.conn.executescript(SCHEMA)
        chat_columns = {row[1] for row in self.conn.execute("pragma table_info(chats)")}
        if "model" not in chat_columns:
            self.conn.execute("alter table chats add column model text not null default ''")
        depth_columns = {row[1] for row in self.conn.execute("pragma table_info(bot2bot_depth)")}
        if "updated" not in depth_columns:
            self.conn.execute("alter table bot2bot_depth add column updated real not null default 0")
        # A turn lives in the process that started it. One left here belongs to a process that was
        # killed mid-turn, and keeping it would answer "a turn is running" in that chat forever.
        self.conn.execute("delete from turns")
        if fresh:
            path.chmod(0o600)  # the file holds raw credentials from its first write

    def close(self) -> None:
        self.conn.close()

    # ---- accounts ----
    def save_account(self, telegram_user_id: str, airlie_user_id: str, airlie_token: str) -> None:
        """Link, replacing whatever credential this Telegram account held: a re-link is a fresh identity."""
        self.conn.execute(
            "insert into accounts (telegram_user_id, airlie_user_id, airlie_token, linked_at) "
            "values (?, ?, ?, ?) "
            "on conflict (telegram_user_id) do update set "
            "airlie_user_id = excluded.airlie_user_id, airlie_token = excluded.airlie_token, "
            "linked_at = excluded.linked_at",
            (telegram_user_id, airlie_user_id, airlie_token, self._now()),
        )

    def account(self, telegram_user_id: str) -> Account | None:
        row = self.conn.execute(
            "select telegram_user_id, airlie_user_id, airlie_token from accounts where telegram_user_id = ?",
            (telegram_user_id,),
        ).fetchone()
        return None if row is None else Account(row[0], row[1], row[2])

    def accounts(self) -> list[Account]:
        rows = self.conn.execute(
            "select telegram_user_id, airlie_user_id, airlie_token from accounts order by linked_at"
        ).fetchall()
        return [Account(r[0], r[1], r[2]) for r in rows]

    def drop_account(self, telegram_user_id: str) -> None:
        self.conn.execute("delete from accounts where telegram_user_id = ?", (telegram_user_id,))
        self.conn.execute("delete from chats where telegram_user_id = ?", (telegram_user_id,))
        self.conn.execute("delete from confirmations where telegram_user_id = ?", (telegram_user_id,))
        # Everything this person owned follows them out: topic threads, a managed bot's credential, and
        # their business connections. Leaving any behind would keep acting for a revoked account.
        self.conn.execute("delete from topic_chats where telegram_user_id = ?", (telegram_user_id,))
        self.conn.execute("delete from managed_bots where telegram_user_id = ?", (telegram_user_id,))
        self.conn.execute("delete from business_connections where telegram_user_id = ?", (telegram_user_id,))
        self.conn.execute("delete from bot2bot_rate where sender_key = ?", (f"bot:{telegram_user_id}",))

    # ---- chats ----
    def chat(self, telegram_user_id: str, chat_id: str) -> ChatRow | None:
        row = self.conn.execute(
            "select thread_id, telegram_user_id, chat_id, kind, selection, model from chats "
            "where telegram_user_id = ? and chat_id = ?",
            (telegram_user_id, chat_id),
        ).fetchone()
        return None if row is None else ChatRow(row[0], row[1], row[2], row[3], row[4], row[5])

    def save_chat(self, row: ChatRow) -> None:
        self.conn.execute(
            "insert into chats (thread_id, telegram_user_id, chat_id, kind, selection, model, updated) "
            "values (?, ?, ?, ?, ?, ?, ?) "
            "on conflict (thread_id) do update set telegram_user_id = excluded.telegram_user_id, "
            "chat_id = excluded.chat_id, kind = excluded.kind, selection = excluded.selection, "
            "model = excluded.model, updated = excluded.updated",
            (
                row.thread_id,
                row.telegram_user_id,
                row.chat_id,
                row.kind,
                row.selection,
                row.model,
                self._now(),
            ),
        )

    def replace_thread(self, row: ChatRow, thread_id: str, kind: str, selection: str) -> ChatRow:
        """Point this Telegram chat at a thread the server already made."""
        self.conn.execute(
            "delete from chats where telegram_user_id = ? and chat_id = ?",
            (row.telegram_user_id, row.chat_id),
        )
        fresh = ChatRow(thread_id, row.telegram_user_id, row.chat_id, kind, selection, row.model)
        self.save_chat(fresh)
        return fresh

    def set_selection(self, row: ChatRow, selection: str) -> None:
        """What the chat acts on next: '' for plain chat, 'agent:<name>' or 'squad:<name>'."""
        self.save_chat(
            ChatRow(row.thread_id, row.telegram_user_id, row.chat_id, row.kind, selection, row.model)
        )

    def set_model(self, row: ChatRow, model: str) -> None:
        self.save_chat(
            ChatRow(row.thread_id, row.telegram_user_id, row.chat_id, row.kind, row.selection, model)
        )

    def new_thread_id(self) -> str:
        return f"tg-{uuid.uuid4().hex}"

    # ---- approvals (one per pending tool call, so a second stream's request replaces the first) ----
    def save_approval(self, approval_id: str, thread_id: str, tool_name: str = "") -> None:
        self.conn.execute(
            "insert into approvals (approval_id, thread_id, tool_name, created) values (?, ?, ?, ?) "
            "on conflict (approval_id) do update set thread_id = excluded.thread_id, "
            "tool_name = excluded.tool_name, created = excluded.created",
            (approval_id, thread_id, tool_name, self._now()),
        )

    def approval(self, approval_id: str) -> tuple[str, str] | None:
        row = self.conn.execute(
            "select thread_id, tool_name from approvals where approval_id = ?", (approval_id,)
        ).fetchone()
        return None if row is None else (row[0], row[1])

    def drop_approvals(self, thread_id: str) -> None:
        self.conn.execute("delete from approvals where thread_id = ?", (thread_id,))

    # ---- confirmations (a destructive action waits for its second tap) ----
    def save_confirmation(self, token: str, telegram_user_id: str, action: str, target: str = "") -> None:
        self.conn.execute(
            "delete from confirmations where created <= ?",
            (self._now() - max(CONFIRM_TTL_S, *LONG_TTL_ACTIONS.values()),),
        )
        self.conn.execute(
            "insert into confirmations (token, telegram_user_id, action, target, created) "
            "values (?, ?, ?, ?, ?)",
            (token, telegram_user_id, action, target, self._now()),
        )

    def confirmation(self, token: str) -> Pending | None:
        row = self.conn.execute(
            "select token, telegram_user_id, action, target, created from confirmations where token = ?",
            (token,),
        ).fetchone()
        if row is None or row[4] + LONG_TTL_ACTIONS.get(row[2], CONFIRM_TTL_S) <= self._now():
            self.conn.execute("delete from confirmations where token = ?", (token,))
            return None
        return Pending(row[0], row[1], row[2], row[3])

    def drop_confirmation(self, token: str) -> None:
        self.conn.execute("delete from confirmations where token = ?", (token,))

    # ---- turns (one in flight per thread: a second message waits its reply) ----
    def turn_running(self, thread_id: str) -> bool:
        return (
            self.conn.execute("select 1 from turns where thread_id = ?", (thread_id,)).fetchone() is not None
        )

    def start_turn(self, thread_id: str, telegram_user_id: str) -> None:
        self.conn.execute(
            "insert or replace into turns (thread_id, telegram_user_id, started) values (?, ?, ?)",
            (thread_id, telegram_user_id, self._now()),
        )

    def end_turn(self, thread_id: str) -> None:
        self.conn.execute("delete from turns where thread_id = ?", (thread_id,))

    # ---- topic chats (a shared chat runs one thread per forum topic) ----
    def topic_chat(self, telegram_user_id: str, chat_id: str, message_thread_id: str) -> TopicChatRow | None:
        row = self.conn.execute(
            "select thread_id, telegram_user_id, chat_id, message_thread_id, kind, selection, name "
            "from topic_chats where telegram_user_id = ? and chat_id = ? and message_thread_id = ?",
            (telegram_user_id, chat_id, message_thread_id),
        ).fetchone()
        return None if row is None else TopicChatRow(row[0], row[1], row[2], row[3], row[4], row[5], row[6])

    def save_topic_chat(self, row: TopicChatRow) -> None:
        self.conn.execute(
            "insert into topic_chats (thread_id, telegram_user_id, chat_id, message_thread_id, kind, "
            "selection, name, updated) values (?, ?, ?, ?, ?, ?, ?, ?) "
            "on conflict (thread_id) do update set telegram_user_id = excluded.telegram_user_id, "
            "chat_id = excluded.chat_id, message_thread_id = excluded.message_thread_id, "
            "kind = excluded.kind, selection = excluded.selection, name = excluded.name, "
            "updated = excluded.updated",
            (
                row.thread_id,
                row.telegram_user_id,
                row.chat_id,
                row.message_thread_id,
                row.kind,
                row.selection,
                row.name,
                self._now(),
            ),
        )

    def rename_topic(self, row: TopicChatRow, name: str) -> None:
        self.save_topic_chat(
            TopicChatRow(
                row.thread_id,
                row.telegram_user_id,
                row.chat_id,
                row.message_thread_id,
                row.kind,
                row.selection,
                name,
            )
        )

    # ---- bot-to-bot (seen ids keep a replay out; the rate row caps replies per sender per window) ----
    def seen(self, chat_id: str, message_id: int) -> bool:
        """Whether this chat's message was already answered. The key is the pair, not the id: message
        ids are per-chat, so chat A's 500 and chat B's 500 are two different messages."""
        return (
            self.conn.execute(
                "select 1 from bot2bot_seen where chat_id = ? and message_id = ?", (chat_id, message_id)
            ).fetchone()
            is not None
        )

    def mark_seen(self, chat_id: str, message_id: int) -> None:
        self.conn.execute(
            "insert or replace into bot2bot_seen (chat_id, message_id, seen_at) values (?, ?, ?)",
            (chat_id, message_id, self._now()),
        )

    def rate_allow(self, sender_key: str, now: float, window_s: float, max_replies: int) -> bool:
        """True when this sender may reply now — and counts the reply. A window that has expired starts
        fresh; at the cap the reply is refused without counting, so the next window opens clean."""
        row = self.conn.execute(
            "select count, window_start from bot2bot_rate where sender_key = ?", (sender_key,)
        ).fetchone()
        if row is None or row[1] + window_s <= now:
            if max_replies <= 0:
                return False
            self.conn.execute(
                "insert or replace into bot2bot_rate (sender_key, count, window_start) values (?, ?, ?)",
                (sender_key, 1, now),
            )
            return True
        if row[0] >= max_replies:
            return False
        self.conn.execute("update bot2bot_rate set count = count + 1 where sender_key = ?", (sender_key,))
        return True

    def depth_of(self, sender_key: str, idle_s: float = 0.0) -> int:
        """The chain's length; a chain idle for `idle_s` or longer is over and counts as zero."""
        row = self.conn.execute(
            "select depth, updated from bot2bot_depth where sender_key = ?", (sender_key,)
        ).fetchone()
        if row is None or (idle_s > 0 and row[1] + idle_s <= self._now()):
            return 0
        return int(row[0])

    def bump_depth(self, sender_key: str, idle_s: float = 0.0) -> int:
        """Count one more bot-to-bot exchange with this sender; the cap lives in config, not here."""
        depth = self.depth_of(sender_key, idle_s) + 1
        self.conn.execute(
            "insert or replace into bot2bot_depth (sender_key, depth, updated) values (?, ?, ?)",
            (sender_key, depth, self._now()),
        )
        return depth

    def reset_depth(self, sender_key: str) -> None:
        """A human speaking in the same chat breaks the exchange chain, so the depth starts over."""
        self.conn.execute("delete from bot2bot_depth where sender_key = ?", (sender_key,))

    # ---- managed bots (the token lives only here, inside the 0600 state file) ----
    def save_managed(self, telegram_user_id: str, bot_username: str, token: str, bot_id: int = 0) -> None:
        self.conn.execute(
            "insert into managed_bots (telegram_user_id, bot_username, bot_id, token, created) "
            "values (?, ?, ?, ?, ?) "
            "on conflict (telegram_user_id) do update set bot_username = excluded.bot_username, "
            "bot_id = excluded.bot_id, token = excluded.token, created = excluded.created",
            (telegram_user_id, bot_username, bot_id, token, self._now()),
        )

    def get_managed(self, telegram_user_id: str) -> ManagedBot | None:
        row = self.conn.execute(
            "select telegram_user_id, bot_username, bot_id, token "
            "from managed_bots where telegram_user_id = ?",
            (telegram_user_id,),
        ).fetchone()
        return None if row is None else ManagedBot(row[0], row[1], row[3], row[2])

    def all_managed(self) -> list[ManagedBot]:
        rows = self.conn.execute(
            "select telegram_user_id, bot_username, bot_id, token from managed_bots"
        ).fetchall()
        return [ManagedBot(r[0], r[1], r[3], r[2]) for r in rows]

    # ---- business connections (rights travel as a JSON string) ----
    def save_business(
        self, connection_id: str, telegram_user_id: str, rights: dict[str, bool], is_enabled: bool
    ) -> None:
        self.conn.execute(
            "insert into business_connections (connection_id, telegram_user_id, rights, is_enabled, "
            "updated) values (?, ?, ?, ?, ?) "
            "on conflict (connection_id) do update set telegram_user_id = excluded.telegram_user_id, "
            "rights = excluded.rights, is_enabled = excluded.is_enabled, updated = excluded.updated",
            (connection_id, telegram_user_id, json.dumps(rights), int(is_enabled), self._now()),
        )

    def get_business(self, connection_id: str) -> BusinessConnection | None:
        row = self.conn.execute(
            "select connection_id, telegram_user_id, rights, is_enabled from business_connections "
            "where connection_id = ?",
            (connection_id,),
        ).fetchone()
        if row is None:
            return None
        return BusinessConnection(row[0], row[1], json.loads(row[2]), bool(row[3]))
