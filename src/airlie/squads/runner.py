"""Running a squad for one turn.

A member is started for the work it has and returns — the way the `task` tool already does. There is no
resident agent to wake: airlie has no daemon, and this is per turn, as decided.

What it borrows from Qwen Code's `TeamManager` is the scheduling, not the process model. Each member takes
the next claimable task (unowned, unblocked, pending) until the squad has nothing left for it; what a member
reports goes into the others' queues, wrapped so the text is carried as that member's claim rather than as a
fact."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass

from airlie.config.schema import AirlieConfig
from airlie.engine.protocol import Engine
from airlie.engine.types import GenRequest, Message
from airlie.skills.library import prompt_text
from airlie.squads.queue import claimable, wrap_peer_message
from airlie.squads.store import Queued, SquadNotFound, SquadStore, Task, TaskStatus
from airlie.tools.loop import generate_with_tools
from airlie.tools.protocol import ToolContext
from airlie.tools.registry import ToolRegistry

MAX_TASKS_PER_MEMBER = 20
"""How many tasks one member works in a turn before the run stops. A ceiling on a loop, not a feature: a
squad whose tasks never finish should end the turn rather than run forever."""

NO_ANSWER = "(gave no answer)"


@dataclass(frozen=True)
class Report:
    """What a squad run produced: each member's work, in the order they did it."""

    ok: bool
    text: str


class SquadRunner:
    name = "squad"

    def __init__(
        self,
        cfg: AirlieConfig,
        engine_for: Callable[[str], Engine],
        store: SquadStore,
    ) -> None:
        self._cfg = cfg
        self._engine_for = engine_for
        self._store = store

    async def run(self, ctx: ToolContext, owner: str, name: str, brief: str) -> Report:
        """Work the squad through this turn. A member with nothing to claim and nothing waiting is done."""
        try:
            squad = self._store.get(owner, name)
        except SquadNotFound:
            return Report(False, f"error: no such squad '{name}'")
        workers = [squad.leader, *squad.members]
        lines = [f"squad {name} — {brief}"]
        for member in workers:
            if member not in self._cfg.roles:
                lines.append(f"{member}: not a role airlie knows, so it did no work")
                continue
            said = await self._work_squad_member(ctx, owner, name, member, workers, brief)
            if said:
                lines.append(said)
        return Report(True, "\n".join(lines))

    async def _work_squad_member(
        self, ctx: ToolContext, owner: str, name: str, member: str, others: list[str], brief: str
    ) -> str:
        """One member's whole turn: every task it claims, then the reports it leaves for the others."""
        said: list[str] = []
        for _ in range(MAX_TASKS_PER_MEMBER):
            task = claimable(self._store, owner, name, member)
            waiting = self._store.drain(owner, name, member)
            if task is None and not waiting:
                break
            answer = await self._one(ctx, member, brief, task, waiting)
            if task is not None:
                self._store.update_task(owner, name, task.id, status=TaskStatus("done"))
            said.append(f"{task.subject if task else 'the messages that were waiting'}: {answer}")
            for other in others:
                if other != member:
                    self._store.enqueue(owner, name, other, Queued(answer, member))
        return "\n".join(f"{member} — {line}" for line in said)

    async def _one(
        self, ctx: ToolContext, member: str, brief: str, task: Task | None, waiting: list[Queued]
    ) -> str:
        """One generation for `member`: its own role's prompt, the brief, the task it claimed, and whatever
        its peers left in its queue."""
        spec = self._cfg.roles[member]
        ask = [
            Message(role="system", content=prompt_text(spec.prompt).rstrip() + "\n"),
            Message(role="user", content=self._brief(brief, task, waiting)),
        ]
        req = GenRequest(
            role=member,
            messages=ask,
            sampling=spec.sampling,
            max_tokens=spec.max_tokens,
            thinking=spec.thinking,
        )
        registry = ToolRegistry([], ctx)  # a member answers; it has no tools of its own
        try:
            res = await generate_with_tools(self._engine_for(member), req, registry, self._cfg.chat.max_steps)
        except asyncio.CancelledError:  # Stop: end the generation as the chat's own turn does
            raise
        except Exception as e:
            return f"failed: {e}"
        return res.text.strip() or NO_ANSWER

    def _brief(self, brief: str, task: Task | None, waiting: list[Queued]) -> str:
        parts = [brief]
        if task is not None:
            parts.append(f"Your task: {task.subject}" + (f"\n{task.description}" if task.description else ""))
        parts.extend(wrap_peer_message(message) for message in waiting)
        return "\n\n".join(parts)
