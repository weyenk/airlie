"""Agents: a person's own specialists, each a name, instructions and the role it starts from. One sqlite
store, per person, beside the squads' — the same shape Qwen Code's agent definitions persist
(`~/.qwen/agents/<name>.md`: name, description, model, tools, then the instructions), kept where airlie
keeps its other per-person state.

An agent is a thin definition over a role: the role supplies the model, sampling and tools; the agent adds
its own working instructions on top, and its description tells the chat model (and other agents) when to
bring it in. A role the config knows may be named as the base; an agent with no base answers on the chat
role's prompt with its own instructions prepended."""

from __future__ import annotations

import sqlite3
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA = """
create table if not exists agents (
    id text primary key, owner text not null, name text not null, description text not null,
    instructions text not null, role text not null, model text not null,
    max_conversations integer not null, created real not null, updated real not null,
    unique (owner, name));
create index if not exists agents_owner on agents (owner, created);
"""


class AgentNotFound(Exception):
    pass


@dataclass(frozen=True)
class Agent:
    id: str
    owner: str
    name: str
    description: str = ""
    instructions: str = ""
    role: str = ""
    """The role this agent starts from: its model, sampling and tools. Empty = the chat role's."""
    model: str = ""
    """The model it runs on, when it overrides the role's. Empty = the role's (or the chat's)."""
    max_conversations: int = 1
    created: float = 0.0
    updated: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "instructions": self.instructions,
            "role": self.role,
            "model": self.model,
            "max_conversations": self.max_conversations,
            "created": self.created,
            "updated": self.updated,
        }


class AgentStore:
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
        """The agent under either case: a name is written `@CodeReviewer` and read back lower cased, so
        asking for `CodeReviewer` and `codereviewer` have to reach the same row."""
        return self.conn.execute(
            "select id, owner, name, description, instructions, role, model, max_conversations, "
            "created, updated from agents where owner = ? and name = ?",
            (owner, name.lower()),
        ).fetchone()

    @staticmethod
    def _agent(row: Any) -> Agent:
        return Agent(
            id=row[0],
            owner=row[1],
            name=row[2],
            description=row[3],
            instructions=row[4],
            role=row[5],
            model=row[6],
            max_conversations=row[7],
            created=row[8],
            updated=row[9],
        )

    def all(self, owner: str) -> list[Agent]:
        """A person's agents, oldest first."""
        rows = self.conn.execute(
            "select id, owner, name, description, instructions, role, model, max_conversations, "
            "created, updated from agents where owner = ? order by created",
            (owner,),
        ).fetchall()
        return [self._agent(r) for r in rows]

    def get(self, owner: str, name: str) -> Agent:
        row = self._row(owner, name)
        if row is None:
            raise AgentNotFound(name)
        return self._agent(row)

    def create(
        self,
        owner: str,
        name: str,
        *,
        description: str = "",
        instructions: str = "",
        role: str = "",
        model: str = "",
        max_conversations: int = 1,
    ) -> Agent:
        """An agent with its name and nothing else. A person may not have two of one name.

        The name is stored lower cased. A person may @name an agent in any case, so the composer reads it
        back lower cased (`chat.mentions`), and a name stored with a capital in it would then match nothing
        at all: unaddressable in both the menu and the prompt, however it was typed."""
        t = self._now()
        try:
            self.conn.execute(
                "insert into agents (id, owner, name, description, instructions, role, model, "
                "max_conversations, created, updated) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    f"ag_{uuid.uuid4().hex}",
                    owner,
                    name.lower(),
                    description,
                    instructions,
                    role,
                    model,
                    max_conversations,
                    t,
                    t,
                ),
            )
        except sqlite3.IntegrityError as e:
            raise ValueError(f"an agent named {name} already exists") from e
        return self.get(owner, name)

    def update(
        self,
        owner: str,
        name: str,
        *,
        description: str | None = None,
        instructions: str | None = None,
        role: str | None = None,
        model: str | None = None,
        max_conversations: int | None = None,
    ) -> Agent:
        """Change what is given; the rest stays. A rename is not offered: the name is the address."""
        current = self.get(owner, name)
        self.conn.execute(
            "update agents set description = ?, instructions = ?, role = ?, model = ?, "
            "max_conversations = ?, updated = ? where owner = ? and name = ?",
            (
                current.description if description is None else description,
                current.instructions if instructions is None else instructions,
                current.role if role is None else role,
                current.model if model is None else model,
                current.max_conversations if max_conversations is None else max_conversations,
                self._now(),
                owner,
                name,
            ),
        )
        return self.get(owner, name)

    def delete(self, owner: str, name: str) -> None:
        self.get(owner, name)  # a delete of one that is not there is a 404, not a silent pass
        # Lower cased as the row is: this statement is its own, so it cannot lean on get's lookup to find
        # the same row under a different case.
        self.conn.execute("delete from agents where owner = ? and name = ?", (owner, name.lower()))

    def names(self, owner: str) -> list[str]:
        """The agent names a person may address with `@name`, for the composer's menu."""
        rows = self.conn.execute(
            "select name from agents where owner = ? order by created", (owner,)
        ).fetchall()
        return [str(r[0]) for r in rows]
