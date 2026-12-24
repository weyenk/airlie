"""Squads: a leader and the agents it hands work to. One sqlite store, per person, holding each squad beside
its task list — the same shape Qwen Code's agent teams persist (`~/.qwen/teams/<name>/config.json` with a
`members` array, and a task list of `{id, subject, description, activeForm, status, blocks, blockedBy}`),
kept where airlie keeps its other per-person state."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, cast

SCHEMA = """
create table if not exists squads (
    id text primary key, owner text not null, name text not null, leader text not null,
    description text not null, created real not null, updated real not null,
    unique (owner, name));
create index if not exists squads_owner on squads (owner, created);
create table if not exists squad_members (
    squad_id text not null references squads(id) on delete cascade,
    name text not null, primary key (squad_id, name));
create table if not exists tasks (
    id text primary key, squad_id text not null references squads(id) on delete cascade,
    subject text not null, description text not null, active_form text not null,
    status text not null, owner text, blocked_by text not null, seq integer not null);
create index if not exists tasks_squad on tasks (squad_id, seq);
create table if not exists squad_messages (
    squad_id text not null references squads(id) on delete cascade,
    member text not null, seq integer not null, body text not null, sender text not null,
    primary key (squad_id, member, seq));
"""


class TaskStatus(StrEnum):
    """A task's place in its life: claimed, worked, then finished. A status is one of these and never a pair
    of booleans, so a task cannot be both done and in progress."""

    pending = "pending"
    in_progress = "in_progress"
    done = "done"


class SquadNotFound(Exception):
    pass


class TaskNotFound(Exception):
    pass


@dataclass(frozen=True)
class Queued:
    """One message waiting in a member's own queue. The type lives here because its rows do."""

    text: str
    sender: str = ""


@dataclass(frozen=True)
class Task:
    id: str
    subject: str
    description: str = ""
    active_form: str = ""
    status: TaskStatus = TaskStatus("pending")
    owner: str | None = None
    blocked_by: tuple[str, ...] = ()
    seq: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "subject": self.subject,
            "description": self.description,
            "active_form": self.active_form,
            "status": self.status.value,
            "owner": self.owner,
            "blocked_by": list(self.blocked_by),
        }


@dataclass
class Squad:
    owner: str
    name: str
    leader: str
    description: str = ""
    created: float = 0.0
    updated: float = 0.0
    members: list[str] = field(default_factory=list)
    tasks: list[Task] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "leader": self.leader,
            "description": self.description,
            "created": self.created,
            "updated": self.updated,
            "members": self.members,
            "tasks": [t.to_dict() for t in self.tasks],
        }


class SquadStore:
    def __init__(self, path: Path, *, now: Callable[[], float] = time.time) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._now = now
        self.conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.conn.execute("pragma journal_mode=wal")
        self.conn.execute("pragma foreign_keys=on")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def _row(self, owner: str, name: str) -> Any:
        return self.conn.execute(
            "select id, owner, name, leader, description, created, updated from squads "
            "where owner = ? and name = ?",
            (owner, name),
        ).fetchone()

    def create(self, owner: str, name: str, *, leader: str, description: str = "") -> Squad:
        """A squad with its leader and nothing else. A person may not have two of one name."""
        t = self._now()
        try:
            self.conn.execute(
                "insert into squads (id, owner, name, leader, description, created, updated) "
                "values (?, ?, ?, ?, ?, ?, ?)",
                (f"sq_{uuid.uuid4().hex}", owner, name, leader, description, t, t),
            )
        except sqlite3.IntegrityError as e:
            raise ValueError(f"a squad named {name} already exists") from e
        return self.get(owner, name)

    def claim(self, owner: str, name: str, task_id: str, member: str) -> Task:
        """Give `task_id` to `member` and mark it in progress. Refused when it is not claimable: one that
        already has an owner, is not pending, or is blocked by a task that is not done. Qwen's own guard
        (`claimTask` with `checkAgentBusy`), without the process check airlie has no use for."""
        squad_id = self._squad_id(owner, name)
        found = next((t for t in self._tasks(squad_id) if t.id == task_id), None)
        if found is None:
            raise TaskNotFound(task_id)
        done = {t.id for t in self._tasks(squad_id) if t.status is TaskStatus.done}
        if found.status is not TaskStatus.pending or found.owner is not None:
            raise ValueError(f"task {task_id} is not claimable")
        if not set(found.blocked_by) <= done:
            raise ValueError(f"task {task_id} is blocked by tasks that are not done")
        self.conn.execute(
            "update tasks set owner = ?, status = 'in_progress' where id = ? and squad_id = ?",
            (member, task_id, squad_id),
        )
        self._touch(owner, name)
        return next(t for t in self._tasks(squad_id) if t.id == task_id)

    def enqueue(self, owner: str, name: str, member: str, message: Any) -> None:
        """Queue a message for `member`: their own backlog, so no two members contend for one queue."""
        squad_id = self._squad_id(owner, name)
        seq = self.conn.execute(
            "select coalesce(max(seq) + 1, 1) from squad_messages where squad_id = ? and member = ?",
            (squad_id, member),
        ).fetchone()[0]
        self.conn.execute(
            "insert into squad_messages (squad_id, member, seq, body, sender) values (?, ?, ?, ?, ?)",
            (squad_id, member, seq, message.text, message.sender),
        )
        self._touch(owner, name)

    def queued(self, owner: str, name: str, member: str) -> int:
        """How many messages wait for `member`, counted rather than read: a full queue is refused, not
        hydrated."""
        squad_id = self._squad_id(owner, name)
        return cast(
            int,
            self.conn.execute(
                "select count(*) from squad_messages where squad_id = ? and member = ?",
                (squad_id, member),
            ).fetchone()[0],
        )

    def pending(self, owner: str, name: str, member: str) -> list[Queued]:
        """What is waiting for `member`, oldest first."""
        squad_id = self._squad_id(owner, name)
        rows = self.conn.execute(
            "select body, sender from squad_messages where squad_id = ? and member = ? order by seq",
            (squad_id, member),
        ).fetchall()
        return [Queued(r[0], r[1]) for r in rows]

    def drain(self, owner: str, name: str, member: str) -> list[Queued]:
        """Take everything waiting for `member`, oldest first, and clear the queue: the member has been woken
        to work through it."""
        held = self.pending(owner, name, member)
        squad_id = self._squad_id(owner, name)
        self.conn.execute("delete from squad_messages where squad_id = ? and member = ?", (squad_id, member))
        return held

    def _tasks(self, squad_id: str) -> list[Task]:
        rows = self.conn.execute(
            "select id, subject, description, active_form, status, owner, blocked_by from tasks "
            "where squad_id = ? order by seq",
            (squad_id,),
        ).fetchall()
        return [
            Task(r[0], r[1], r[2], r[3], TaskStatus(r[4]), r[5], tuple(json.loads(r[6])), i)
            for i, r in enumerate(rows)
        ]

    def get(self, owner: str, name: str) -> Squad:
        row = self._row(owner, name)
        if row is None:
            raise SquadNotFound(name)
        members = [
            r[0]
            for r in self.conn.execute(
                "select name from squad_members where squad_id = ? order by name", (row[0],)
            )
        ]
        return Squad(owner, row[2], row[3], row[4], row[5], row[6], members, self._tasks(row[0]))

    def all(self, owner: str) -> list[Squad]:
        """The person's squads, oldest first."""
        return [
            self.get(owner, r[0])
            for r in self.conn.execute("select name from squads where owner = ? order by created", (owner,))
        ]

    def update(
        self, owner: str, name: str, *, leader: str | None = None, description: str | None = None
    ) -> Squad:
        row = self._row(owner, name)
        if row is None:
            raise SquadNotFound(name)
        self.conn.execute(
            "update squads set leader = ?, description = ?, updated = ? where owner = ? and name = ?",
            (
                row[3] if leader is None else leader,
                row[4] if description is None else description,
                self._now(),
                owner,
                name,
            ),
        )
        return self.get(owner, name)

    def delete(self, owner: str, name: str) -> None:
        self.conn.execute("delete from squads where owner = ? and name = ?", (owner, name))

    def _squad_id(self, owner: str, name: str) -> str:
        row = self._row(owner, name)
        if row is None:
            raise SquadNotFound(name)
        return cast(str, row[0])

    def add_member(self, owner: str, name: str, member: str) -> None:
        squad_id = self._squad_id(owner, name)
        self.conn.execute(
            "insert or ignore into squad_members (squad_id, name) values (?, ?)", (squad_id, member)
        )

    def remove_member(self, owner: str, name: str, member: str) -> None:
        squad_id = self._squad_id(owner, name)
        self.conn.execute("delete from squad_members where squad_id = ? and name = ?", (squad_id, member))
        self._touch(owner, name)

    def _touch(self, owner: str, name: str) -> None:
        self.conn.execute(
            "update squads set updated = ? where owner = ? and name = ?", (self._now(), owner, name)
        )

    def add_task(
        self, owner: str, name: str, subject: str, *, description: str = "", active_form: str = ""
    ) -> Task:
        squad_id = self._squad_id(owner, name)
        seq = self.conn.execute(
            "select coalesce(max(seq) + 1, 1) from tasks where squad_id = ?", (squad_id,)
        ).fetchone()[0]
        task_id = str(seq)
        self.conn.execute(
            "insert into tasks (id, squad_id, subject, description, active_form, status, owner, "
            "blocked_by, seq) values (?, ?, ?, ?, ?, 'pending', null, '[]', ?)",
            (task_id, squad_id, subject, description, active_form, seq),
        )
        self._touch(owner, name)
        return Task(task_id, subject, description, active_form, TaskStatus("pending"), None, (), seq)

    def delete_task(self, owner: str, name: str, task_id: str) -> None:
        squad_id = self._squad_id(owner, name)
        cur = self.conn.execute("delete from tasks where id = ? and squad_id = ?", (task_id, squad_id))
        if cur.rowcount == 0:
            raise TaskNotFound(task_id)
        self._touch(owner, name)

    def update_task(
        self,
        owner: str,
        name: str,
        task_id: str,
        *,
        subject: str | None = None,
        description: str | None = None,
        active_form: str | None = None,
        status: TaskStatus | None = None,
        assignee: str | None = None,
        blocked_by: list[str] | None = None,
    ) -> Task:
        squad_id = self._squad_id(owner, name)
        found = next((t for t in self._tasks(squad_id) if t.id == task_id), None)
        if found is None:
            raise TaskNotFound(task_id)
        self.conn.execute(
            "update tasks set subject = ?, description = ?, active_form = ?, status = ?, owner = ?, "
            "blocked_by = ? where id = ? and squad_id = ?",
            (
                subject if subject is not None else found.subject,
                description if description is not None else found.description,
                active_form if active_form is not None else found.active_form,
                status.value if status is not None else found.status.value,
                assignee if assignee is not None else found.owner,
                json.dumps(blocked_by) if blocked_by is not None else json.dumps(list(found.blocked_by)),
                task_id,
                squad_id,
            ),
        )
        self._touch(owner, name)
        return next(t for t in self._tasks(squad_id) if t.id == task_id)
