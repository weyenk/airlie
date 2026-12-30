"""What each chat kind may use: the per-kind tool registry. A plain chat has no repository, so it holds only
readonly tools: the web tools, `skill`, `todo`, `offer_repository` and `review`. A repository chat has the
full tool set of its VM (chat.repo_tools), including writes, the shell and publishing."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Literal

from airlie.chat.studio_stack import SkillLibrary
from airlie.chat.tools import OfferRepository, SkillTool, TodoList, TodoTool
from airlie.config.schema import ALWAYS_ASK, CHAT_TOOLS, PLAIN_CHAT_FORBIDDEN, AirlieConfig
from airlie.engine.protocol import Engine
from airlie.review.tool import ReviewTool
from airlie.skills.library import Skill
from airlie.tools.protocol import Tool, ToolContext
from airlie.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from airlie.chat.repo_tools import RepoChat
    from airlie.chat.task_tool import AgentDef

ChatKind = Literal["plain", "repository"]
PLAIN_TOOLS: frozenset[str] = CHAT_TOOLS - PLAIN_CHAT_FORBIDDEN
REPOSITORY_TOOLS: frozenset[str] = CHAT_TOOLS
KNOWN_CHAT_TOOLS: frozenset[str] = CHAT_TOOLS


class KindUnavailable(Exception):
    def __init__(self, kind: str) -> None:
        super().__init__(f"the {kind} chat kind needs a repository session to build its tools")
        self.kind = kind


def ask_first(kind: ChatKind, cfg: AirlieConfig) -> frozenset[str]:
    spec = cfg.chat.kinds.plain if kind == "plain" else cfg.chat.kinds.repository
    return frozenset(spec.ask_first)


def needs_yes(kind: ChatKind, cfg: AirlieConfig) -> frozenset[str]:
    """What `kind` never runs without a person's yes: its `ask_first`, and for a repository chat the
    always-asked tools whatever the config lists. The guard and the subagent's tool list both read this."""
    listed = ask_first(kind, cfg)
    return listed | ALWAYS_ASK if kind == "repository" else listed


def registry_for(
    kind: ChatKind,
    cfg: AirlieConfig,
    *,
    library: SkillLibrary | None,
    todos: TodoList,
    ctx: ToolContext,
    web: Mapping[str, Tool],
    skills_extra: Mapping[str, Skill] | None = None,
    repo: RepoChat | None = None,
    task_engine_for: Callable[..., Engine] | None = None,
    models_for: Callable[[], Awaitable[Sequence[str]]] | None = None,
    addressed: Sequence[str] = (),
    agents: Sequence[AgentDef] = (),
) -> ToolRegistry:
    """The tools of `kind`. A repository chat needs its opened session (`repo`): its file, shell and git tools
    run in that session's VM, and `ctx` is that VM's context. `models_for` is the server's allowed-model list
    the `task` tool validates a `model` pick against. `addressed` are the agents the message @named."""
    if kind == "repository":
        if repo is None:
            raise KindUnavailable(kind)
        from airlie.chat.repo_tools import build_repo_tools

        names = cfg.chat.kinds.repository.tools
        task = None
        if task_engine_for is not None and "task" in names:
            from airlie.chat.task_tool import Task

            candidate = Task(
                cfg,
                task_engine_for,
                library=library,
                chat_skills=skills_extra,
                models_for=models_for,
                agents=agents,
            )
            task = candidate if candidate.usable else None  # no role to run it on: no tool
        registry = build_repo_tools(repo, ctx, names, task=task)
    else:
        names = cfg.chat.kinds.plain.tools
        registry = ToolRegistry([], ctx)
        if task_engine_for is not None:
            # the task tool is the chat's way to reach other models: @named agents answer on their own
            # prompt and model, and a `model` pick runs a task on any model the server allows. A plain
            # chat's subagent has no VM, so it only answers.
            from airlie.chat.task_tool import Task

            candidate = Task(
                cfg,
                task_engine_for,
                library=library,
                chat_skills=skills_extra,
                kind="plain",
                models_for=models_for,
                agents=agents,
            )
            if candidate.usable:
                registry.add(candidate)
    tools: list[Tool] = []
    for name in names:
        if name in ("web_search", "web_fetch"):
            if name in web:
                tools.append(web[name])
        elif name == "skill":
            skills_on = cfg.chat.superpowers.enabled or cfg.chat.studio_stack.enabled
            # a tool with nothing loadable only invites a call that fails; a hidden skill stays out of
            # the catalog but is still loadable by name, so loadability — not visibility — is the gate
            if skills_on and library is not None and (library.skills() or skills_extra):
                tools.append(SkillTool(library, skills_extra))
        elif name == "todo":
            tools.append(TodoTool(todos))
        elif name == "offer_repository":
            tools.append(OfferRepository())
        elif name == "review":
            repo_slug = getattr(repo, "repo", None) if repo is not None else None
            tools.append(
                ReviewTool(
                    state_dir=cfg.observability.state_dir,
                    repo_slug=str(repo_slug) if repo_slug else None,
                    session_tree=repo is not None,
                    host_git=(
                        getattr(getattr(repo, "mirror", None), "path", None) if repo is not None else None
                    ),
                    serve_url=cfg.bridge.serve_url,
                )
            )
    for tool in tools:
        registry.add(tool)
    return registry
