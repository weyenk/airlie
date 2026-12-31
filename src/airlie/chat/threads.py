"""Chat threads kept on the server: each person's conversations, their messages (as the AI SDK UI message
shape: id, role, parts) and the chat's todo list, in one SQLite file (WAL) under `<state_dir>/chat/`. A
separate file from the auth store: threads grow large and are written every turn. A thread is reachable only
by its owner; anyone else gets ThreadNotFound, the same as a thread that is not there."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

from airlie.chat.kinds import ChatKind
from airlie.chat.tools import TodoList

TITLE_CHARS = 60

SCHEMA = """
create table if not exists threads (
    id text primary key, owner text not null, kind text not null, title text not null,
    todos text not null, created real not null, updated real not null);
create index if not exists threads_owner on threads (owner, updated);
create table if not exists messages (
    seq integer primary key autoincrement,
    thread_id text not null references threads(id) on delete cascade,
    id text not null, role text not null, parts text not null, created real not null,
    usage text, interrupted integer not null);
create index if not exists messages_thread on messages (thread_id, seq);
"""


class ThreadNotFound(Exception):
    pass


@dataclass(frozen=True)
class StoredMessage:
    id: str
    role: Literal["user", "assistant"]
    parts: list[dict[str, Any]]
    created: float
    usage: dict[str, Any] | None = None
    interrupted: bool = False


@dataclass
class Thread:
    id: str
    owner: str
    kind: ChatKind
    title: str
    created: float
    updated: float
    messages: list[StoredMessage] = field(default_factory=list)
    todos: list[dict[str, Any]] = field(default_factory=list)
    repo: str | None = None
    """A repository chat's "owner/name"; None for a plain chat."""
    base_ref: str | None = None
    base_sha: str | None = None
    """The commit `base_ref` named when the session opened: the base of the session branch."""
    model: str = ""
    """The upstream model id the thread's turns run on."""
    backend: str | None = None
    """tart, local, or docker (Portainer). None: use the server default."""
    worktree_pinned: bool = False
    """A repository chat whose worktree is kept through automatic cleanup."""
    pinned: bool = False
    """The person pinned this chat in the side nav. Separate from a worktree pin."""
    working_mode: str | None = None
    """worktree or live, when this chat runs on a Mac."""
    private: bool = True
    """One person's private space — their DMs, their web chat. A room others share (a Telegram
    group, a business conversation, a bot-to-bot room) sets it false: recall must not read a
    person's memory into a room where other people hear the answer."""


@dataclass(frozen=True)
class ThreadSummary:
    id: str
    title: str
    kind: ChatKind
    updated: float
    created: float
    repo: str | None
    base_ref: str | None
    model: str = ""
    backend: str | None = None
    """tart, local, or docker (Portainer). None: the server default."""
    worktree_pinned: bool = False
    pinned: bool = False
    """The person pinned this chat in the side nav."""
    working_mode: str | None = None


def _title_of(message: StoredMessage) -> str:
    if message.role != "user":
        return ""
    for part in message.parts:
        if part.get("type") == "text" and str(part.get("text") or "").strip():
            return str(part["text"]).strip()[:TITLE_CHARS]
    return ""


def _valid_todos(raw: str) -> list[dict[str, Any]]:
    """The stored todos that pass the todo tool's own checks (a bad stored row is dropped, not raised)."""
    try:
        rows = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(rows, list):
        return []
    return [{"id": i.id, "text": i.text, "status": i.status} for i in TodoList.load(rows).items()]


def mark_answered(parts: list[dict[str, Any]], answers: Mapping[str, bool]) -> bool:
    """Mark the permission requests in `parts` named in `answers` (approval id: yes or no) as answered, in
    place: the tool part becomes `approval-responded` with `approval.approved`, the `data-approval` part gains
    `answer`. True when anything changed."""
    changed = False
    for part in parts:
        approval = part.get("approval")
        if isinstance(approval, dict) and approval.get("id") in answers:
            approval["approved"] = answers[approval["id"]]
            part["state"] = "approval-responded"
            changed = True
        elif part.get("type") == "data-approval" and part.get("id") in answers:
            part["data"]["answer"] = "approved" if answers[part["id"]] else "denied"
            changed = True
    return changed


class ThreadStore:
    def __init__(self, path: Path, *, now: Callable[[], float] = time.time, default_model: str = "") -> None:
        """`default_model` is what a thread made before models were chosen per chat reads as."""
        path.parent.mkdir(parents=True, exist_ok=True)
        self._now = now
        self._default_model = default_model
        self.conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.conn.execute("pragma journal_mode=wal")
        self.conn.execute("pragma foreign_keys=on")
        self.conn.executescript(SCHEMA)
        have = {r[1] for r in self.conn.execute("pragma table_info(threads)")}
        for column in (
            "repo",
            "base_ref",
            "base_sha",
            "model",
            "backend",
        ):  # a store made before repository chats
            if column not in have:
                self.conn.execute(f"alter table threads add column {column} text")
        if "worktree_pinned" not in have:
            self.conn.execute("alter table threads add column worktree_pinned integer not null default 0")
        if "pinned" not in have:
            self.conn.execute("alter table threads add column pinned integer not null default 0")
        if "working_mode" not in have:
            self.conn.execute("alter table threads add column working_mode text")
        if "private" not in have:
            # A thread is one person's private space by default; shared rooms (Telegram groups,
            # business conversations, bot-to-bot rooms) mark it false so recall stays out of them.
            self.conn.execute("alter table threads add column private integer not null default 1")
        self._on_delete: list[Callable[[Thread], Awaitable[None]]] = []

    def close(self) -> None:
        self.conn.close()

    def _load(self, thread_id: str, owner: str, kind: ChatKind | None = None) -> Thread:
        row = self.conn.execute(
            "select id, owner, kind, title, todos, created, updated, repo, base_ref, base_sha, "
            "model, backend, worktree_pinned, pinned, working_mode, private from threads where id = ?",
            (thread_id,),
        ).fetchone()
        if row is None or row[1] != owner or (kind is not None and row[2] != kind):
            raise ThreadNotFound(thread_id)
        rows = self.conn.execute(
            "select id, role, parts, created, usage, interrupted from messages where thread_id = ? "
            "order by seq",
            (thread_id,),
        ).fetchall()
        messages = [
            StoredMessage(
                r[0],
                cast(Literal["user", "assistant"], r[1]),
                json.loads(r[2]),
                r[3],
                None if r[4] is None else json.loads(r[4]),
                bool(r[5]),
            )
            for r in rows
        ]
        todos = _valid_todos(row[4])
        return Thread(
            row[0],
            row[1],
            cast(ChatKind, row[2]),
            row[3],
            row[5],
            row[6],
            messages,
            todos,
            row[7],
            row[8],
            row[9],
            row[10] or self._default_model,
            row[11],
            bool(row[12]),
            bool(row[13]),
            row[14],
            bool(row[15]),
        )

    def exists(self, thread_id: str) -> bool:
        return self.conn.execute("select 1 from threads where id = ?", (thread_id,)).fetchone() is not None

    def open(
        self,
        thread_id: str,
        owner: str,
        kind: ChatKind,
        *,
        repo: str | None = None,
        base_ref: str | None = None,
        model: str | None = None,
        backend: str | None = None,
        working_mode: str | None = None,
    ) -> Thread:
        """The thread, created on its first open; `repo` and `base_ref` (a repository chat's) and the `model`
        it starts with are kept from that first open and ignored after it."""
        if not self.exists(thread_id):
            t = self._now()
            self.conn.execute(
                "insert into threads (id, owner, kind, title, todos, created, updated, repo, base_ref, "
                "model, backend, working_mode) values (?, ?, ?, '', '[]', ?, ?, ?, ?, ?, ?, ?)",
                (thread_id, owner, kind, t, t, repo, base_ref, model, backend, working_mode),
            )
        return self._load(thread_id, owner, kind)

    def create(
        self,
        owner: str,
        kind: ChatKind,
        *,
        repo: str | None = None,
        base_ref: str | None = None,
        model: str | None = None,
        backend: str | None = None,
        working_mode: str | None = None,
    ) -> Thread:
        """A new empty thread with an id the server chose (the chat panel's "New")."""
        return self.open(
            f"chat-{uuid.uuid4().hex}",
            owner,
            kind,
            repo=repo,
            base_ref=base_ref,
            model=model,
            backend=backend,
            working_mode=working_mode,
        )

    def set_settings(self, thread_id: str, *, model: str | None = None) -> None:
        """Change the thread's model (None leaves it as it is)."""
        if model is not None:
            self.conn.execute("update threads set model = ? where id = ?", (model, thread_id))

    def set_private(self, thread_id: str, owner: str, private: bool) -> None:
        """Mark a thread one person's private space, or a room others share. Idempotent, and the
        adapter restates it every turn, so a thread created before the flag existed corrects
        itself on its next message."""
        self.conn.execute(
            "update threads set private = ? where id = ? and owner = ?",
            (1 if private else 0, thread_id, owner),
        )

    def set_worktree_pinned(self, thread_id: str, pinned: bool) -> None:
        """Keep this repository chat's worktree through automatic cleanup, or let cleanup take it."""
        self.conn.execute(
            "update threads set worktree_pinned = ? where id = ?", (1 if pinned else 0, thread_id)
        )

    def set_pinned(self, thread_id: str, pinned: bool) -> None:
        """Pin this chat in the side nav, or unpin it. Does not touch the worktree pin."""
        self.conn.execute("update threads set pinned = ? where id = ?", (1 if pinned else 0, thread_id))

    def set_base(self, thread_id: str, base_sha: str) -> None:
        self.conn.execute("update threads set base_sha = ? where id = ?", (base_sha, thread_id))

    def repository_threads(self) -> list[Thread]:
        """Every repository chat with its session opened (whoever owns it), without messages: serve's restart
        finds their VMs from these."""
        rows = self.conn.execute(
            "select id, owner from threads where kind = 'repository' and base_sha is not null"
        ).fetchall()
        out: list[Thread] = []
        for thread_id, owner in rows:
            t = self._load(thread_id, owner)
            t.messages = []
            out.append(t)
        return out

    def get(self, thread_id: str, owner: str) -> Thread:
        return self._load(thread_id, owner)

    def append(self, thread_id: str, message: StoredMessage) -> None:
        self.conn.execute("begin immediate")
        try:
            self.conn.execute(
                "insert into messages (thread_id, id, role, parts, created, usage, interrupted) "
                "values (?, ?, ?, ?, ?, ?, ?)",
                (
                    thread_id,
                    message.id,
                    message.role,
                    json.dumps(message.parts),
                    message.created,
                    None if message.usage is None else json.dumps(message.usage),
                    int(message.interrupted),
                ),
            )
            self.conn.execute(
                "update threads set updated = ?, title = case when title = '' then ? else title end "
                "where id = ?",
                (self._now(), _title_of(message), thread_id),
            )
            self.conn.execute("commit")
        except BaseException:
            self.conn.execute("rollback")
            raise

    def extend(
        self,
        thread_id: str,
        message_id: str,
        parts: list[dict[str, Any]],
        usage: dict[str, Any] | None,
        interrupted: bool,
    ) -> None:
        """Add `parts` to the end of a stored message (a turn that resumed it after a permission answer); its
        usage and interrupted mark become this turn's."""
        row = self.conn.execute(
            "select seq, parts from messages where thread_id = ? and id = ?", (thread_id, message_id)
        ).fetchone()
        if row is None:
            raise ThreadNotFound(f"{thread_id}: no message {message_id}")
        self.conn.execute(
            "update messages set parts = ?, usage = ?, interrupted = ? where seq = ?",
            (
                json.dumps([*json.loads(row[1]), *parts]),
                None if usage is None else json.dumps(usage),
                int(interrupted),
                row[0],
            ),
        )
        self.conn.execute("update threads set updated = ? where id = ?", (self._now(), thread_id))

    def add_part(self, thread_id: str, message_id: str, part: dict[str, Any]) -> None:
        """Add one part to the end of a stored message, keeping its usage (a story card's started job)."""
        row = self.conn.execute(
            "select seq, parts from messages where thread_id = ? and id = ?", (thread_id, message_id)
        ).fetchone()
        if row is None:
            raise ThreadNotFound(f"{thread_id}: no message {message_id}")
        parts = [*json.loads(row[1]), part]
        self.conn.execute("update messages set parts = ? where seq = ?", (json.dumps(parts), row[0]))

    def convert(self, thread_id: str, owner: str, repo: str, base_ref: str | None = None) -> Thread:
        """Turn a plain chat into a repository chat of `repo`, keeping its messages. The VM starts on the
        next repository turn, or when the caller pre-warms it. A chat that is already a repository chat
        stays as it is only when it is already that repository; otherwise this refuses."""
        thread = self.get(thread_id, owner)
        if thread.kind != "plain":
            raise ValueError("only a plain chat can be converted into a repository chat")
        self.conn.execute(
            "update threads set kind = 'repository', repo = ?, base_ref = ?, updated = ? where id = ?",
            (repo, base_ref, self._now(), thread_id),
        )
        return self.get(thread_id, owner)

    def answer_convert(self, thread_id: str, offer_id: str, answer: str, repo: str | None = None) -> bool:
        """Mark the stored conversion offer `offer_id` answered (`converted` or `declined`)."""
        rows = self.conn.execute(
            "select seq, parts from messages where thread_id = ? and role = 'assistant' "
            "and parts like '%data-convert%'",
            (thread_id,),
        ).fetchall()
        found = False
        for seq, raw in rows:
            parts = json.loads(raw)
            for part in parts:
                if part.get("type") == "data-convert" and part.get("id") == offer_id:
                    data = part.setdefault("data", {})
                    if "answer" in data:
                        return False
                    data["answer"] = answer
                    if repo:
                        data["repo"] = repo
                    found = True
            if found:
                self.conn.execute("update messages set parts = ? where seq = ?", (json.dumps(parts), seq))
                return True
        return False

    def pending_convert(self, thread_id: str, offer_id: str) -> dict[str, Any] | None:
        """The unanswered conversion offer `offer_id`, or None."""
        rows = self.conn.execute(
            "select parts from messages where thread_id = ? and role = 'assistant'",
            (thread_id,),
        ).fetchall()
        for (raw,) in rows:
            for part in json.loads(raw):
                if part.get("type") == "data-convert" and part.get("id") == offer_id:
                    data = part.get("data") or {}
                    return None if data.get("answer") else data
        return None

    def answer(self, thread_id: str, answers: Mapping[str, bool]) -> None:
        """Mark the stored permission requests named in `answers` (approval id: yes or no) as answered: the
        tool part becomes `approval-responded` with `approval.approved`, the `data-approval` part gains
        `answer`, so a reload or another device shows the prompt answered."""
        if not answers:
            return
        rows = self.conn.execute(
            "select seq, parts from messages where thread_id = ? and role = 'assistant' "
            "and parts like '%approval%'",
            (thread_id,),
        ).fetchall()
        for seq, raw in rows:
            parts = json.loads(raw)
            if mark_answered(parts, answers):
                self.conn.execute("update messages set parts = ? where seq = ?", (json.dumps(parts), seq))

    def drop_after(self, thread_id: str, message_id: str) -> None:
        """Delete every message saved after `message_id` (a retried turn's earlier reply goes)."""
        row = self.conn.execute(
            "select seq from messages where thread_id = ? and id = ?", (thread_id, message_id)
        ).fetchone()
        if row is not None:
            self.conn.execute("delete from messages where thread_id = ? and seq > ?", (thread_id, row[0]))

    def fail_answer(self, thread_id: str, approval_id: str, error: str) -> None:
        """The approved call of request `approval_id` ran and failed: its `data-approval` part reads
        `answer: "failed"` with the call's `error`, so the prompt does not read Approved."""
        rows = self.conn.execute(
            "select seq, parts from messages where thread_id = ? and role = 'assistant' "
            "and parts like '%approval%'",
            (thread_id,),
        ).fetchall()
        for seq, raw in rows:
            parts = json.loads(raw)
            hit = [p for p in parts if p.get("type") == "data-approval" and p.get("id") == approval_id]
            for part in hit:
                part["data"].update(answer="failed", error=error)
            if hit:
                self.conn.execute("update messages set parts = ? where seq = ?", (json.dumps(parts), seq))

    def set_todos(self, thread_id: str, todos: list[dict[str, Any]]) -> None:
        self.conn.execute(
            "update threads set todos = ?, updated = ? where id = ?",
            (json.dumps(todos), self._now(), thread_id),
        )

    def list(self, owner: str, kind: ChatKind | None = None) -> list[ThreadSummary]:
        where, args = ("owner = ?", (owner,)) if kind is None else ("owner = ? and kind = ?", (owner, kind))
        rows = self.conn.execute(
            "select id, title, kind, updated, created, repo, base_ref, model, backend, "
            f"worktree_pinned, pinned, working_mode from threads where {where} "
            "order by updated desc, rowid desc",
            args,
        ).fetchall()
        return [
            ThreadSummary(
                r[0],
                r[1],
                cast(ChatKind, r[2]),
                r[3],
                r[4],
                r[5],
                r[6],
                r[7] or self._default_model,
                r[8],
                bool(r[9]),
                bool(r[10]),
                r[11],
            )
            for r in rows
        ]

    def count_empty(self, owner: str) -> int:
        """How many of `owner`'s chats have no message yet."""
        row = self.conn.execute(
            "select count(*) from threads t where owner = ? "
            "and not exists (select 1 from messages m where m.thread_id = t.id)",
            (owner,),
        ).fetchone()
        return int(row[0])

    def on_delete(self, fn: Callable[[Thread], Awaitable[None]]) -> None:
        """`fn(thread)` runs before `remove` deletes a thread: a repository chat's VM goes first, and a
        callback that raises keeps the thread."""
        self._on_delete.append(fn)

    async def remove(self, thread_id: str, owner: str) -> bool:
        """`delete`, after the `on_delete` callbacks have run."""
        try:
            thread = self._load(thread_id, owner)
        except ThreadNotFound:
            return False
        thread.messages = []
        for fn in list(self._on_delete):
            await fn(thread)
        return self.delete(thread_id, owner)

    def delete(self, thread_id: str, owner: str) -> bool:
        cur = self.conn.execute("delete from threads where id = ? and owner = ?", (thread_id, owner))
        return cur.rowcount > 0
