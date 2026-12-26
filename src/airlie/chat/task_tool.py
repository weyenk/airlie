"""The `task` tool: a subagent with a fresh context on the role (or agent) the model chooses, in the
session's VM on a repository chat and answer-only on a plain chat. It gets the role's own prompt and the
one prompt it was given, never the chat's history. Its tools are the chat's VM tools (the same `ctx`, so
the same VM and `box_env`) minus the ones that reach past the VM or the person: it has no `task`
(depth 1), no `push_branch` or `open_pr`, no `skill` or `todo`, and no tool the kind asks the person
about first, so no confirmation can be reached from it. A `model` argument runs the task on any model the
server allows. Its model calls go through `engine_for(role, model)`: in serve a managed engine, so each
call holds the role's engine (a reviewer starts Muse on demand, and waits for memory with the reason
shown)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, cast

from airlie.chat.hooks import build_system_prompt
from airlie.chat.kinds import ChatKind, needs_yes
from airlie.chat.studio_stack import SkillLibrary
from airlie.config.schema import AirlieConfig
from airlie.engine.protocol import Engine
from airlie.engine.types import EngineError, GenRequest, Message, ToolCall
from airlie.models.resolve import resolve_model
from airlie.skills.library import Skill, prompt_text
from airlie.tools.loop import generate_with_tools
from airlie.tools.protocol import ToolContext, ToolResult
from airlie.tools.registry import BOXED, ToolRegistry

NOT_FOR_SUBAGENTS = frozenset({"task", "push_branch", "open_pr", "skill", "todo"})
NO_ANSWER = "(the subagent gave no answer)"


@dataclass(frozen=True)
class AgentDef:
    """One of a person's stored agents, as the `task` tool sees it: a name to address, the role it starts
    from (its prompt, model and sampling), and the instructions layered on top."""

    name: str
    description: str
    instructions: str
    role: str
    model: str = ""


@dataclass(frozen=True)
class TaskObserver:
    """What the chat turn wants to hear from a running task: each tool call the subagent made (for the audit
    log). The turn sets it in `OBSERVER` around the `task` call."""

    after_call: Callable[[ToolCall, ToolResult], Awaitable[None]]


OBSERVER: ContextVar[TaskObserver | None] = ContextVar("task_observer", default=None)


class _Observed(ToolRegistry):
    """A registry that reports each call it ran to `observer`."""

    observer: TaskObserver | None = None

    async def call(self, call: ToolCall) -> ToolResult:
        result = await super().call(call)
        if self.observer is not None:
            await self.observer.after_call(call, result)
        return result


def subagent_tools(cfg: AirlieConfig, kind: ChatKind = "repository") -> list[str]:
    """The tools a subagent may use on `kind`: not the ones it must not reach, and not any the kind needs a
    person's yes for (a `Confirmed` tool cannot be answered from inside a subagent). A plain chat's subagent
    has no VM, so it gets none of the boxed file tools: it only answers."""
    asked = needs_yes(kind, cfg)
    names = cfg.chat.kinds.repository.tools if kind == "repository" else cfg.chat.kinds.plain.tools
    return [n for n in names if n in BOXED and n not in NOT_FOR_SUBAGENTS and n not in asked]


class Task:
    name = "task"

    def __init__(
        self,
        cfg: AirlieConfig,
        engine_for: Callable[..., Engine],
        *,
        library: SkillLibrary | None = None,
        chat_skills: Mapping[str, Skill] | None = None,
        kind: ChatKind = "repository",
        models_for: Callable[[], Awaitable[Sequence[str]]] | None = None,
        agents: Sequence[AgentDef] = (),
    ) -> None:
        self._cfg = cfg
        self._engine_for = engine_for
        self._models_for = models_for
        self._library = library
        self._chat_skills: Mapping[str, Skill] = chat_skills or {}
        self._kind = kind
        self._agents = {a.name: a for a in agents}
        spec = cfg.chat.task
        self.roles = [r for r in spec.roles if r in cfg.roles]
        self.default_role = spec.default_role
        self.engines = sorted({cfg.engine_for_role(r) for r in self.roles})
        """The engines its roles run on: the turn relays their manager status while a task runs."""
        listed = [*self.roles, *self._agents]
        held = subagent_tools(cfg, self._kind)
        tools = f"has these tools: {', '.join(held)}" if held else "has no tools and only answers"
        vm = "in this VM, " if self._kind == "repository" else ""
        self.description = (
            f"Run a subagent with a fresh context on a role, {vm}and get its final answer back. It "
            "sees only the prompt you give it (write it so it stands alone: what to do, which files, what to "
            f"return), {tools}, and cannot push, open a pull request or start "
            f"another task. Roles: {', '.join(self.roles)}; none means {self.default_role}."
            + (
                f" Agents: {', '.join(self._agents)}; each answers on its own instructions."
                if self._agents
                else ""
            )
            + (
                " `model` runs the task on a model of your choosing instead of the role's or agent's —"
                " any model the server allows — when the work wants a different one."
                if self._models_for is not None
                else ""
            )
        )
        self.parameters: dict[str, Any] = {
            "type": "object",
            "properties": {
                "role": {
                    "type": "string",
                    "enum": listed,
                    "description": "the role or agent to run the task as"
                    if self._agents
                    else "the role to run the task as",
                },
                "prompt": {"type": "string", "description": "the task, complete in itself"},
                "model": {
                    "type": "string",
                    "description": "run the task on this model instead of the role's or agent's, when the "
                    "work wants a different one",
                },
            },
            "required": ["prompt"],
        }

    @property
    def usable(self) -> bool:
        """A task needs a role to run on, and the default must be one of them."""
        return bool(self.roles) and self.default_role in self.roles

    def _system(self, role: str) -> str:
        agent = self._agents.get(role)
        if agent is not None:
            base = (
                build_system_prompt(self._cfg, self._kind, self._library, self._chat_skills, subagent=True)
                if agent.role == "chat" or not agent.role
                else prompt_text(self._cfg.roles[agent.role].prompt).rstrip() + "\n"
            )
            return base + (
                f"\n## Your instructions\n\n{agent.instructions.strip()}\n" if agent.instructions else ""
            )
        if role == "chat":
            return build_system_prompt(self._cfg, self._kind, self._library, self._chat_skills, subagent=True)
        return prompt_text(self._cfg.roles[role].prompt).rstrip() + "\n"

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        prompt = str(args.get("prompt") or "").strip()
        if not prompt:
            return ToolResult(False, "error: prompt is required")
        role = str(args.get("role") or self.default_role)
        agent = self._agents.get(role)
        if agent is None and role not in self.roles:
            return ToolResult(
                False,
                f"error: unknown role '{role}'; the roles for a task are {', '.join(self.roles)}"
                + (f"; the agents are {', '.join(self._agents)}" if self._agents else ""),
            )
        # An agent runs on its base role's spec (its model override picks the engine's model); a role runs on
        # its own.
        spec = self._cfg.roles[agent.role if agent is not None and agent.role else role]
        try:
            tools = subagent_tools(self._cfg, self._kind)
            if self._kind == "repository" and tools and ctx.box is None:
                return ToolResult(False, "error: need a box")
            build = _Observed.boxed if ctx.box is not None else ToolRegistry.builtin
            registry = cast(_Observed, build(tools, ctx))
            registry.observer = OBSERVER.get()
            req = GenRequest(
                role=role,
                messages=[
                    Message(role="system", content=self._system(role)),
                    Message(role="user", content=prompt),
                ],
                sampling=spec.sampling,
                max_tokens=spec.max_tokens,
                thinking=spec.thinking,
            )
            # The engine_for callable takes the role, and an optional model override for an agent that picks
            # its own. A caller that takes only the role (the tests' lambdas, a plain role run) is called
            # with one argument; the override is passed only when there is one.
            engine_role = agent.role if agent is not None and agent.role else role
            engine_model = agent.model if agent is not None else None
            model_arg = str(args.get("model") or "").strip()
            if model_arg:
                # a named model overrides the agent's own pick; the server's allowed list is the gate
                if self._models_for is None:
                    return ToolResult(False, "error: this server does not let a task name its own model")
                allowed = await self._models_for()
                resolved = resolve_model(model_arg, allowed)
                if resolved is None:
                    return ToolResult(
                        False,
                        f"error: model '{model_arg}' is not allowed for a task; the models are "
                        f"{', '.join(allowed)}",
                    )
                engine_model = resolved
            engine = (
                self._engine_for(engine_role, engine_model) if engine_model else self._engine_for(engine_role)
            )
            try:
                res = await generate_with_tools(engine, req, registry, self._cfg.chat.task.max_steps)
            except asyncio.CancelledError:  # Stop: end the generation as the chat's own turn does
                with contextlib.suppress(Exception):
                    await engine.cancel(req.request_id)
                raise
        except (EngineError, ValueError) as e:  # a failed generation, or a ctx with no VM
            return ToolResult(False, f"error: the {role} subagent failed: {e}")
        answer = res.text.strip() or NO_ANSWER
        cap = ctx.output_cap_chars
        if len(answer) > cap:
            answer = answer[:cap] + "\n[the answer was cut]"
        return ToolResult(True, answer)
