"""The chat's four hooks (session_start, before_turn, after_tool, on_finish) and the session system prompt.
A hook that raises is logged and never stops the turn; only a `before_turn` guardrail may, with
`TurnRefused`. Persistence is the runner's own step, not a hook, so a failing hook cannot lose a turn."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, cast

from airlie.auth.principal import Principal
from airlie.chat.kinds import ChatKind
from airlie.chat.studio_stack import SkillLibrary
from airlie.config.schema import AirlieConfig
from airlie.engine.types import ToolCall
from airlie.skills.library import Skill, prompt_text

if TYPE_CHECKING:
    from airlie.notify.notifier import Notifier

log = logging.getLogger("airlie.chat.hooks")
audit_log = logging.getLogger("airlie.chat.audit")

HookName = Literal["session_start", "before_turn", "before_tool", "after_tool", "on_finish"]
REPLY_BODY_CHARS = 120
PLAIN_NOTE = (
    "This is a plain chat on the host: there is no repository, file or shell; "
    "skills that need files: do the work inline. "
    "Use the readonly tools this chat offers, including `web_search` and `web_fetch`. "
    "For repository work, call `offer_repository` and wait for them to convert this chat."
)
READ_TOOLS = ("read_file", "list_dir", "grep")
CHANGE_TOOLS = ("write_file", "edit_file", "shell", "run_tests", "git", "push_branch", "open_pr")


def repository_note(tools: Sequence[str]) -> str:
    """What a repository chat may do with its checkout: the read tools it was given, and whether any tool
    that changes the checkout is offered. Built from the kind's tool list so the prompt matches the tools."""
    reads = [name for name in READ_TOOLS if name in tools]
    changes = [name for name in CHANGE_TOOLS if name in tools]
    parts = ["This is a repository chat."]
    if reads:
        named = ", ".join(f"`{name}`" for name in reads)
        parts.append(f"Read this checkout with {named} before answering questions about the code.")
    else:
        parts.append("This chat offers no tool that reads the repository.")
    if changes:
        named = ", ".join(f"`{name}`" for name in changes)
        parts.append(f"This chat may also change the checkout with {named}.")
    else:
        parts.append("Do not change files, run commands, or start work from here.")
    return " ".join(parts)


class TurnRefused(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class UnknownSkill(KeyError):
    def __init__(self, skill: str, known: str) -> None:
        super().__init__(skill)
        self.skill = skill
        self.known = known

    def __str__(self) -> str:
        return f"unknown skill '{self.skill}'; skills: {self.known}"


@dataclass
class TurnContext:
    thread_id: str
    owner: str
    kind: ChatKind
    session: Principal
    system_prompt: str = ""
    prompt_error: str | None = None  # why session_start could not build the system prompt
    attachments: int = 0
    skill: str | None = None
    addressed: tuple[str, ...] = ()  # the agents the message @named: the roster the chat model may route to
    stored: tuple[str, ...] = ()  # the person's own stored agent names, which @name may also address


@dataclass(frozen=True)
class Verdict:
    """A `before_tool` hook's refusal: the call does not run and `message` is its result. `approval_id` is set
    when a person's yes would let it through (the stream then carries a request for it)."""

    kind: Literal["pending", "denied"]
    message: str
    approval_id: str | None = None
    arguments: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ToolEvent:
    call_id: str
    name: str
    arguments: str
    output: str
    ok: bool
    via: str = ""
    """Set for a call a subagent made: `task:<the task call's id>`."""


@dataclass(frozen=True)
class TurnSummary:
    thread_id: str
    owner: str
    kind: ChatKind
    title: str
    text: str
    usage: Mapping[str, Any]
    interrupted: bool
    failed: bool
    disconnected: bool = False  # the client was gone before the turn finished (set by the runner)


Hook = Callable[..., Awaitable[None]]


@dataclass
class Hooks:
    session_start: list[Hook] = field(default_factory=list)
    before_turn: list[Hook] = field(default_factory=list)
    before_tool: list[Hook] = field(default_factory=list)
    after_tool: list[Hook] = field(default_factory=list)
    on_finish: list[Hook] = field(default_factory=list)

    def on(self, name: HookName, fn: Hook) -> None:
        getattr(self, name).append(fn)

    async def run(self, name: HookName, *args: Any) -> None:
        for fn in list(getattr(self, name)):
            try:
                await fn(*args)
            except TurnRefused:
                if name == "before_turn":
                    raise
                log.exception("chat hook %s raised TurnRefused outside before_turn", name)
            except Exception:
                log.exception("chat hook %s failed", name)

    async def gate(self, ctx: TurnContext, call: ToolCall) -> Verdict | None:
        """The first refusal a `before_tool` hook gives `call`, or None to let it run. A hook that raises
        refuses it: a gate that fails must not let the call through."""
        for fn in list(self.before_tool):
            try:
                verdict: Verdict | None = await cast(Any, fn)(ctx, call)
            except Exception:
                log.exception("chat hook before_tool failed: refusing the call %s", call.name)
                return Verdict(
                    "denied", f"error: {call.name} was refused because its permission check failed"
                )
            if verdict is not None:
                return verdict
        return None


def slash_section(chat_skills: Mapping[str, Skill], skill: str | None) -> str:
    """The slash-command list, then the body of the one run for this request; empty when there is neither.
    Raises UnknownSkill for a `skill` that is not one of `chat_skills`."""
    out = ""
    if chat_skills:
        listing = "\n".join(f"- /{s.name}: {s.summary}" for s in chat_skills.values())
        out = f"## Slash commands\n\n{listing}\n"
    if skill is None:
        return out
    found = chat_skills.get(str(skill))
    if found is None:
        raise UnknownSkill(str(skill), ", ".join(chat_skills) or "none")
    return f"{out.rstrip()}\n\n## Skill: /{found.name}\n\n{found.text.strip()}\n".lstrip()


def agent_section(cfg: AirlieConfig, addressed: Sequence[str], stored: Sequence[str] = ()) -> str:
    """The agents a person may address with `@name` — configured roles and their own stored agents — and how
    to reach one: the roster the chat model routes a question through. Empty when nothing is addressed, so an
    ordinary turn's prompt is unchanged."""
    known = {*cfg.chat.agents, *stored}
    named = [a for a in addressed if a in known]
    if not named:
        return ""
    return (
        "## Agents\n\n"
        f"This message addresses {', '.join(f'@{a}' for a in named)}. Each is a specialist you may route the "
        "question to with the `task` tool: name the role and give it the question, complete in itself. Its "
        "answer comes back to you; ask it again, or another agent, as often as the question needs."
    )


def build_system_prompt(
    cfg: AirlieConfig,
    kind: ChatKind,
    library: SkillLibrary | None,
    chat_skills: Mapping[str, Skill],
    *,
    addressed: Sequence[str] = (),
    stored: Sequence[str] = (),
    subagent: bool = False,
    skill: str | None = None,
) -> str:
    """The superpowers bootstrap and skills listing (platform), the kind's note, the chat role's prompt, the
    addressed agents, then the slash commands and the slash skill being run: what changes least comes first,
    so a prefix cache keeps the most across turns and skills. Rebuilt every turn and never stored; the same
    inputs give the same bytes."""
    parts: list[str] = []
    skills_on = cfg.chat.superpowers.enabled or cfg.chat.studio_stack.enabled
    if library is not None and skills_on and not subagent:
        # a pack with loadable skills discloses its bootstrap even when the catalog hides them all: a
        # hidden skill is still addressable by name. The catalog section appears only when something is
        # model-invocable.
        if library.skills():
            parts.append(library.bootstrap().rstrip())
            disclosed = library.listing()
            if disclosed:
                parts.append(f"## Skills\n\n{disclosed}")
    if kind == "plain":
        parts.append(PLAIN_NOTE)
    else:
        parts.append(repository_note(cfg.chat.kinds.repository.tools))
    parts.append(prompt_text(cfg.roles["chat"].prompt).rstrip())
    if agents := agent_section(cfg, addressed, stored):
        parts.append(agents)
    known = skill if skill in chat_skills else None
    slash = slash_section(chat_skills, known)
    if slash:
        parts.append(slash.rstrip())
    return "\n\n".join(parts) + "\n"


def default_hooks(
    cfg: AirlieConfig,
    library: SkillLibrary | None,
    *,
    chat_skills: Mapping[str, Skill],
    uploads_limit: int,
    notifier: Notifier | None = None,
) -> Hooks:
    hooks = Hooks()

    async def session_start(ctx: TurnContext) -> None:
        try:
            ctx.system_prompt = build_system_prompt(
                cfg,
                ctx.kind,
                library,
                chat_skills,
                addressed=ctx.addressed,
                stored=ctx.stored,
                skill=ctx.skill,
            )
        except Exception as e:
            ctx.prompt_error = f"{type(e).__name__}: {e}"
            raise  # the hook runner logs it; the route refuses a turn that has no prompt

    async def guard(ctx: TurnContext) -> None:
        if ctx.attachments > uploads_limit:
            raise TurnRefused(400, f"a message may carry up to {uploads_limit} attachments")
        if ctx.skill is not None and ctx.skill not in chat_skills:
            known = ", ".join(chat_skills) or "none"
            raise TurnRefused(404, f"unknown skill '{ctx.skill}'; skills: {known}")

    async def audit(ctx: TurnContext, ev: ToolEvent) -> None:
        audit_log.info(
            "thread=%s call=%s tool=%s ok=%s via=%s args_bytes=%d output_bytes=%d",
            ctx.thread_id,
            ev.call_id,
            ev.name,
            ev.ok,
            ev.via or "-",
            len(ev.arguments.encode()),
            len(ev.output.encode()),
        )

    hooks.on("session_start", session_start)
    hooks.on("before_turn", guard)
    hooks.on("after_tool", audit)
    if notifier is not None:
        hooks.on("on_finish", notify_reply(notifier))
    return hooks


def notify_reply(notifier: Notifier) -> Callable[[TurnSummary], Awaitable[None]]:
    """A push when the reply finished with nobody watching: a short body, never more of the chat."""

    async def hook(summary: TurnSummary) -> None:
        if not summary.disconnected or summary.failed or summary.interrupted:
            return
        await notifier.notify(
            summary.owner, "chat_reply", "airlie replied", "/", summary.text[:REPLY_BODY_CHARS]
        )

    return hook
