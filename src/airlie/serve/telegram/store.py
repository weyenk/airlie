"""The adapter's own state: one row per provisioned Telegram account, per chat, per pending approval,
per pending confirmation, per in-flight turn. The auth database owns identity; this file owns what the
adapter itself needs between webhook calls, and it is the only place the raw per-user credential is kept
(auth keeps its digest). The file is created 0600: a copy of it signs in as every linked person.
"""

from __future__ import annotations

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
"""

CONFIRM_TTL_S = 600.0
"""A confirmation token stays valid this long: a person taps Confirm while reading the prompt."""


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


class TelegramStore:
    def __init__(self, path: Path, *, now: Callable[[], float] = time.time) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._now = now
        fresh = not path.exists()
        self.conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.conn.execute("pragma journal_mode=wal")
        self.conn.executescript(SCHEMA)
        # Migration for databases created before the chats.model column: `create table if not exists`
        # keeps the old shape, so add the column when a table without it survives an upgrade.
        columns = {row[1] for row in self.conn.execute("pragma table_info(chats)")}
        if "model" not in columns:
            self.conn.execute("alter table chats add column model text not null default ''")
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

    def set_selection(self, row: ChatRow, selection: str) -> None:
        """What the chat acts on next: '' for plain chat, 'agent:<name>' or 'squad:<name>'."""
        self.save_chat(
            ChatRow(row.thread_id, row.telegram_user_id, row.chat_id, row.kind, selection, row.model)
        )

    def set_model(self, row: ChatRow, model: str) -> None:
        """The model this chat's turns run on; '' is the chat role's own default."""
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
            "insert into confirmations (token, telegram_user_id, action, target, created) "
            "values (?, ?, ?, ?, ?)",
            (token, telegram_user_id, action, target, self._now()),
        )

    def confirmation(self, token: str) -> Pending | None:
        row = self.conn.execute(
            "select token, telegram_user_id, action, target, created from confirmations where token = ?",
            (token,),
        ).fetchone()
        if row is None or row[4] + CONFIRM_TTL_S <= self._now():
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
