# mypy: ignore-errors
"""`task serve`: the client-agnostic front door. Any OpenAI-compatible client (Claude Code, Qwen Code, curl)
can talk to a role by name; `/v1/airlie/run` launches a parallel team run. The jobs API starts a studio plan
(`/v1/airlie/plans`), a studio run (`/v1/airlie/runs`) or a story (`/v1/airlie/stories`) in the background; a
client follows the job by long polls on `GET /v1/airlie/jobs/{id}?since=N&wait=S` and cancels it with
`DELETE`."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AsyncExitStack, ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from airlie import __version__
from airlie.agents.store import AgentStore
from airlie.auth.api import PUBLIC_PATHS, auth_router, set_session_cookie
from airlie.auth.oidc_wiring import build_oidc_flow
from airlie.auth.principal import SESSION_COOKIE, NotInvited, Principal, Resolver
from airlie.auth.store import AuthStore
from airlie.board import BoardStore
from airlie.board.api import board_router
from airlie.board.model import WorkflowDraft
from airlie.chat.confirm import Confirmations
from airlie.chat.engine_probe import EngineProber
from airlie.chat.hooks import UnknownSkill, default_hooks, slash_section
from airlie.chat.sources_api import sources_router
from airlie.chat.studio_stack import open_chat_library
from airlie.chat.threads import ThreadStore
from airlie.companion.api import companion_router
from airlie.companion.store import CompanionStore, open_companion
from airlie.config import AirlieConfig
from airlie.engine.anthropic import (
    anthropic_headers,
    from_anthropic_message_response,
    messages_url,
    openai_sse_from_anthropic,
    to_anthropic_messages_body,
    tune_anthropic_request,
)
from airlie.engine.dialect import Dialect, dialect_for, thinking_fields
from airlie.engine.types import EngineError
from airlie.metrics import series as metrics_series
from airlie.metrics import summary as metrics_summary
from airlie.models.allowed import allowed_ids
from airlie.models.allowlist import ModelAllowlist
from airlie.models.api import models_router
from airlie.models.live import LiveModelsError, fetch_live_model_ids
from airlie.notify.api import notifications_router
from airlie.notify.notifier import Notifier
from airlie.notify.push import PushSender
from airlie.notify.stories import StoryNotes
from airlie.notify.vapid import application_server_key, load_or_create_vapid
from airlie.prompts import text as hub_text
from airlie.report import RunReport
from airlie.rev import build_commit
from airlie.serve.board_runs import build_dispatcher
from airlie.serve.bridge.clock import RealClock
from airlie.serve.feed import Feed, event_stream
from airlie.serve.flow import epic_flow, initiative_flow, job_detail, story_flow
from airlie.serve.flow_parts import StoryNotFound
from airlie.serve.jobs import Job, Jobs
from airlie.serve.line_rows import line_events_tail, line_row
from airlie.serve.listing import epics, initiatives, recent_runs, repo_names, repos, stories, story_page
from airlie.serve.run_flow import run_flow, run_job_detail
from airlie.serve.running import running as in_progress
from airlie.serve.tree import RunNotFound, run_tree
from airlie.serve.uploads import (
    MEDIA,
    TooManyAttachments,
    Upload,
    UploadStore,
    UploadTooLarge,
    attach_uploads,
    has_uploads,
)
from airlie.serve.watch import Watcher
from airlie.serve.workflows_api import workflows_router
from airlie.skills import Skill, load_chat_skills, prompt_text
from airlie.sources.access import RepoAccess
from airlie.sources.github import GitHubSource
from airlie.sources.protocol import RepoSource
from airlie.sources.vault import TokenVault
from airlie.squads.store import SquadStore
from airlie.story.board import BoardError
from airlie.story.diagnosis import diagnosis_json, latest, read_diagnosis
from airlie.story.epic import REPOSITORY
from airlie.story.fixes import home_checkout
from airlie.story.jobs import publish_workflow
from airlie.story.mockups import OPTION_FILE, mockup_dir, record_pick
from airlie.story.model import StoryBusy, StoryError, StoryRunning, StorySetupError
from airlie.story.publish import Publisher, PublishError
from airlie.story.restart import FRESH, RestartError, RestartIncomplete
from airlie.story.state import STAGES
from airlie.story.stats import line_stats, parse_since
from airlie.story.workflows import WorkflowError, board_problems
from airlie.teams.worktree import rev_parse
from airlie.tools.web import SearXNGProvider, UrllibClient, WebFetch, WebSearch
from airlie.topology.studio import PlanOutcome, StudioOrchestrator, check_plan
from airlie.topology.studio_plan import Plan, PlanError, pin, plan_from_dict, plan_to_dict
from airlie.update.identity import running_release
from airlie.update.store import UpdateStore

_STORY_DIR = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
"""A story key as a directory name under stories/: a route that serves a path under the state directory
matches it by name, so a key never walks out of it."""

NEXT_DIR = Path(__file__).parent / "web_next"
"""The Vue app's build (`task web:build`, a Vite build with base `/`): `GET /` and every path that is not the
API serves it. Not in git; without it the app's paths answer 503 and say how to build it."""

log = logging.getLogger(__name__)

_COMPANION_UNSET: Any = object()
"""Sentinel for `create_app(companion=...)`: unset opens from cfg, an explicit None disables."""

NEXT_NOT_BUILT = "the web app is not built: run task web:build"
IMMUTABLE = "public, max-age=31536000, immutable"
"""The cache header of a built file under assets/: Vite hashes their names, so a changed file is a new URL."""

if TYPE_CHECKING:
    from airlie.chat.repo_session import RepoSessions
    from airlie.manager.core import Manager


def _openai_error_frame(value: Any) -> dict[str, Any] | None:
    """@ai-sdk/openai-compatible accepts only `error: {message: …}`; mlx-vlm sometimes sends a string."""
    if isinstance(value, str) and value:
        return {"message": value, "type": "server_error"}
    if isinstance(value, dict) and value.get("message") is not None:
        return value
    if value is not None:
        return {"message": str(value), "type": "server_error"}
    return None


def _coerce_openai_delta_content(content: Any) -> tuple[Any, str | None, bool]:
    """Coerce typed content parts to the string / reasoning fields OpenAI-compatible clients expect."""
    if content is None or isinstance(content, str):
        return content, None, False
    if not isinstance(content, list):
        return str(content), None, True
    texts: list[str] = []
    reasoning_parts: list[str] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        kind = part.get("type")
        if kind == "text" and isinstance(part.get("text"), str):
            texts.append(part["text"])
        elif kind == "thinking":
            thinking = part.get("thinking")
            if isinstance(thinking, list):
                for chunk in thinking:
                    if isinstance(chunk, dict) and isinstance(chunk.get("text"), str):
                        reasoning_parts.append(chunk["text"])
            elif isinstance(thinking, str):
                reasoning_parts.append(thinking)
        elif isinstance(part.get("text"), str):
            texts.append(part["text"])
    text = "".join(texts) if texts else None
    reasoning = "".join(reasoning_parts) if reasoning_parts else None
    return text, reasoning, True


class ToolCallStreamRepair:
    """Normalize mlx-vlm SSE for OpenAI-compatible clients (OpenCode, Cursor on `task serve`).

    Give every streamed tool-call delta an `id` and `type` (2026-10-14 Qwen3-Coder). Coerce engine errors,
    reasoning fields, and typed `delta.content` arrays so `@ai-sdk/openai-compatible` accepts every frame."""

    def __init__(self) -> None:
        self.ids: dict[tuple[int, int], str] = {}
        self.named: set[int] = set()  # the choices that sent a tool call with a name (every call has an id)

    def frame(self, frame: bytes) -> bytes:
        text = frame.decode("utf-8", "replace")
        if not text.startswith("data: {"):
            return frame
        try:
            obj = json.loads(text[6:])
        except ValueError:
            return frame
        changed = False
        err = _openai_error_frame(obj.get("error"))
        if err is not None and obj.get("error") is not err:
            obj["error"] = err
            changed = True
        if "choices" not in obj and "error" not in obj:
            obj["choices"] = []
            changed = True
        for choice in obj.get("choices") or []:
            n = int(choice.get("index", 0))
            delta = choice.get("delta")
            if isinstance(delta, dict):
                content, extra_reasoning, coerced = _coerce_openai_delta_content(delta.get("content"))
                if coerced:
                    delta["content"] = content
                    changed = True
                if extra_reasoning:
                    base = delta.get("reasoning_content") or delta.get("reasoning") or ""
                    if not isinstance(base, str):
                        base = ""
                    merged = base + extra_reasoning
                    delta["reasoning_content"] = merged
                    if "reasoning" in delta:
                        delta["reasoning"] = merged
                    changed = True
                for field in ("reasoning", "reasoning_content"):
                    val = delta.get(field)
                    if val is not None and not isinstance(val, str):
                        delta[field] = str(val)
                        changed = True
                for tc in delta.get("tool_calls") or []:
                    tc_key = (n, int(tc.get("index", 0)))
                    if tc.get("id"):
                        self.ids.setdefault(tc_key, str(tc["id"]))
                    else:
                        tc["id"] = self.ids.setdefault(tc_key, f"call_{uuid.uuid4().hex[:24]}")
                        changed = True
                    if not tc.get("type"):
                        tc["type"] = "function"
                        changed = True
                    if (tc.get("function") or {}).get("name"):
                        self.named.add(n)
            if choice.get("finish_reason") == "tool_calls" and n not in self.named:
                choice["finish_reason"] = "stop"
                changed = True
        return f"data: {json.dumps(obj)}".encode() if changed else frame


CHAT_SKILL_TOOL_ROLES: dict[str, str] = {"lhr-publish": "lhr"}
"""Chat slash commands that run the tool loop on another role's tools (model stays chat for the client)."""


def _wire_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        lines = [str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "text"]
        return "\n".join(lines)
    return str(content or "")


def _messages_from_wire(raw: list[dict[str, Any]]) -> list[Any]:
    from airlie.engine.types import Message, ToolCall

    out: list[Message] = []
    for m in raw:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role not in ("system", "user", "assistant", "tool"):
            continue
        tcs = m.get("tool_calls")
        tool_calls = None
        if tcs:
            tool_calls = tuple(
                ToolCall(
                    str(c.get("id") or ""),
                    str((c.get("function") or {}).get("name") or ""),
                    str((c.get("function") or {}).get("arguments") or ""),
                )
                for c in tcs
                if isinstance(c, dict)
            )
        out.append(
            Message(
                role=role,
                content=_wire_content(m.get("content")),
                name=m.get("name"),
                tool_call_id=m.get("tool_call_id"),
                tool_calls=tool_calls or None,
            )
        )
    return out


def _gen_to_chat_completion(res: Any, model: str) -> dict[str, Any]:
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:24]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": res.text},
                "finish_reason": res.finish_reason,
            }
        ],
        "usage": {
            "prompt_tokens": res.prompt_tokens,
            "completion_tokens": res.completion_tokens,
            "total_tokens": res.prompt_tokens + res.completion_tokens,
        },
    }


def _no_call_stops(reply: Any) -> Any:
    """A whole (not streamed) reply, repaired as ToolCallStreamRepair repairs a stream: a call without an id
    or a type gets one, and the finish_reason "tool_calls" of a choice that holds no call with a name becomes
    "stop"."""
    choices = reply.get("choices") if isinstance(reply, dict) else None
    for choice in choices or []:
        calls = (choice.get("message") or {}).get("tool_calls") or []
        for call in calls:
            if not call.get("id"):
                call["id"] = f"call_{uuid.uuid4().hex[:24]}"
            if not call.get("type"):
                call["type"] = "function"
        named = [c for c in calls if (c.get("function") or {}).get("name")]
        if choice.get("finish_reason") == "tool_calls" and not named:
            choice["finish_reason"] = "stop"
    return reply


async def release(holding: AsyncExitStack) -> None:
    """Close the hold even when this task is cancelled (a client that went away): the release runs on."""
    await asyncio.shield(holding.aclose())


@dataclass
class ChatStreamEnd:
    """One proxied streamed `/v1/chat/completions` reply (logged once when the hold is released)."""

    engine: str
    model: str
    holder: str
    reason: str = "in_progress"
    detail: str = ""
    saw_done: bool = False
    frames: int = 0
    logged: bool = field(default=False, repr=False)


def _finish_chat_stream_end(note: ChatStreamEnd) -> None:
    if note.logged:
        return
    note.logged = True
    clean = note.reason == "clean" and note.saw_done
    msg = "chat_completions_stream_end engine=%s model=%s holder=%s end_reason=%s saw_done=%s frames=%s%s"
    args: tuple[Any, ...] = (
        note.engine,
        note.model,
        note.holder,
        note.reason,
        note.saw_done,
        note.frames,
        f" detail={note.detail}" if note.detail else "",
    )
    if clean:
        log.debug(msg, *args)
        return
    log.info(msg, *args)


class HeldStream(StreamingResponse):
    """A streamed reply that owns the engine hold behind it and releases it however the response ends, also
    when the body generator never started (a client that dropped as the headers went out)."""

    def __init__(
        self,
        content: AsyncIterator[bytes],
        holding: AsyncExitStack,
        *,
        stream_end: ChatStreamEnd | None = None,
        **kw: Any,
    ) -> None:
        super().__init__(content, **kw)
        self.holding = holding
        self.stream_end = stream_end

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        note = self.stream_end
        try:
            await super().__call__(scope, receive, send)
            if note is not None and note.reason == "in_progress":
                note.reason = "clean" if note.saw_done else "client_eof"
        except asyncio.CancelledError:
            if note is not None:
                note.reason = "client_disconnect"
            raise
        except Exception as exc:
            if note is not None:
                note.reason = "response_error"
                note.detail = type(exc).__name__
            raise
        finally:
            if note is not None:
                _finish_chat_stream_end(note)
            await release(self.holding)


class LeaseRequest(BaseModel):
    owner: str = Field(min_length=1)


class RunRequest(BaseModel):
    goal: str
    repo: str
    k: int | None = None
    test_cmd: str | None = None
    topology: str | None = None
    images: list[str] = []


class PlanRequest(BaseModel):
    goal: str
    repo: str
    test_cmd: str | None = None
    images: list[str] = []


class StartRun(PlanRequest):
    plan: dict[str, Any] | None = None
    base: str | None = None
    synthesise: bool = True


class WorkflowRunRequest(BaseModel):
    inputs: dict[str, Any] = Field(default_factory=dict)


ISSUE_REPO = (
    "repo is for a written request (text) only: an issue's repository is its repo:<owner>/<name> label, and "
    "only a person's `task story --repo` builds an issue elsewhere"
)
"""Why a story request with both a card and a repo is refused."""

ISSUE_WORKFLOW = (
    "workflow is for a written request (text) only: an issue's workflow is its workflow:<name> label"
)
"""Why a story request with both a card and a workflow is refused."""


class StoryRequest(BaseModel):
    """A story: an issue (`card`) or a written request (`text`), and `repo`, a written request's repository
    (a blank one is none: story.repo): an issue's is its repo: label, and a request cannot move it (422,
    ISSUE_REPO). Its test gate is the repository's AGENTS.md, never the request's: a request that names one
    (test_cmd), or anything else, is refused (422) rather than quietly ignored."""

    model_config = ConfigDict(extra="forbid")

    card: str | None = None
    text: str | None = None
    repo: str | None = None
    workflow: str | None = None


class InitiativeRequest(BaseModel):
    """A new initiative (D1 of the specs phase): the person's paragraph, the repositories it concerns
    (owner/name), and an optional budget in hours. The card is made, approved and its first turn started."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    text: str
    repos: list[str]
    budget_hours: float | None = Field(default=None, gt=0)

    @field_validator("text")
    @classmethod
    def _text(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("the initiative needs some text")
        return v

    @field_validator("repos")
    @classmethod
    def _repos(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("name at least one repository (owner/name)")
        for r in v:
            if not REPOSITORY.fullmatch(r) or ".." in r.split("/"):
                raise ValueError(f"{r!r} is not owner/name")
        return list(dict.fromkeys(v))


class RestartRequest(BaseModel):
    """Where to start a story over from (`from`): `refine` (from scratch, the default), a later step
    (`layers`, `amigos`, `packages`) or `layer-NN` (airlie.story.restart)."""

    model_config = ConfigDict(extra="forbid")

    point: str = Field(default=FRESH, alias="from")


class PickRequest(BaseModel):
    """A person's pick among an epic's mockup pages (D4): the option's number, 1 to 9."""

    model_config = ConfigDict(extra="forbid")

    option: int = Field(ge=1, le=9)


MOCKUP_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:",
    "X-Content-Type-Options": "nosniff",
}
"""What a mockup page is served with (D13): a model wrote it and the app shows it in a sandboxed frame, so the
browser is told to run and fetch nothing, as the page check already holds the page to."""
_EPIC_ID = re.compile(r"E[0-9]+", re.ASCII)


def _initiative_job_factory() -> Callable[..., Any]:
    from airlie.story.jobs import initiative_job

    return initiative_job


def _story_restart_factory() -> Callable[..., Any]:
    from airlie.story.jobs import restart_one

    return restart_one


async def _no_sweep() -> None:
    """Tests that give their own repo_sessions (over FakeBox) have no Tart VMs to sweep."""


def _leftover_sweep(cfg: AirlieConfig, threads: Any) -> Callable[[], Any]:
    """At serve's start: delete the image-build disks a crash left and the chat boxes whose chat is gone."""
    from airlie.boxes.sweep import docker_vms, serve_sweep
    from airlie.boxes.tart import TartBox

    log_dir = cfg.observability.state_dir.expanduser() / "boxes" / "logs"
    portainer = cfg.boxes.portainer
    if cfg.boxes.backend == "docker" and portainer is not None:
        from airlie.boxes.docker import PortainerAPI, docker_box

        api = PortainerAPI(portainer.url, portainer.endpoint_id, api_key_env=portainer.api_key_env)

        def docker_for(name: str, backend: str | None = None) -> Any:
            return docker_box(name, portainer.url, portainer.endpoint_id, portainer.api_key_env)

        async def list_containers() -> list[Any] | None:
            import json

            filters = json.dumps({"label": ["airlie.box=1"]})
            try:
                status, body = await api.request(
                    "GET", "/containers/json", params={"all": "1", "filters": filters}
                )
            except Exception:
                return None
            return docker_vms(body) if status == 200 else None

        return serve_sweep(threads, docker_for, list_vms=list_containers)

    def box_for(name: str, backend: str | None = None) -> Any:
        log_dir.mkdir(parents=True, exist_ok=True)
        return TartBox(name, log_dir=log_dir)

    return serve_sweep(threads, box_for)


def _story_adopt_factory() -> Callable[..., Any]:
    from airlie.story.jobs import adopt_one

    return adopt_one


def _story_job_factory() -> Callable[..., Any]:
    from airlie.story.jobs import story_job

    return story_job


def _run_result(report: RunReport) -> dict[str, Any]:
    return {
        "run_id": report.run_id,
        "ok": report.any_ok,
        "branch": report.winning_branch,
        "tests": report.tests,
        "final_answer": report.final_answer,
        "report": str(report.run_dir.path / "report.md"),
    }


async def _finish_run(work: Awaitable[RunReport]) -> dict[str, Any]:
    return _run_result(await work)


async def _finish_plan(run_id: str, work: Awaitable[PlanOutcome]) -> dict[str, Any]:
    out = await work
    body: dict[str, Any] = {"run_id": run_id, "failed": out.failed}
    if out.plan is not None:
        return {**body, "type": "plan", "plan": plan_to_dict(out.plan)}
    return {**body, "type": "answer", "answer": out.answer}


def _plan_of(job: Job | None) -> dict[str, Any] | None:
    """The plan `job` returned when it is a finished plan job whose chief planned (_finish_plan): the studio's
    own `plan` event names only the subtasks and their roles, so this is where the whole plan is. None for
    any other job, a plan job still running, or a chief that answered instead."""
    if job is None or job.kind != "plan" or job.state != "done":
        return None
    result = job.task.result()
    plan = result.get("plan") if result.get("type") == "plan" else None
    return plan if isinstance(plan, dict) else None


def _ended(job: Job | None) -> bool:
    """Whether this server's job for a run failed or was cancelled: the run is over though its log has no
    run_done."""
    return job is not None and job.state in ("failed", "cancelled")


def _default_factory(cfg: AirlieConfig, k: int | None, topology: str | None = None) -> Any:
    from airlie.cli import _orchestrator, apply_k, select_topology
    from airlie.config import TOPOLOGY_KINDS

    if topology is not None and topology not in TOPOLOGY_KINDS:
        raise HTTPException(400, f"unknown topology '{topology}'; use one of {', '.join(TOPOLOGY_KINDS)}")
    cfg = select_topology(cfg, topology)
    cfg = apply_k(cfg if cfg.source_path is not None else cfg.model_copy(deep=True), k)
    return _orchestrator(cfg)


def _live_model_ids(cfg: AirlieConfig, http: httpx.AsyncClient) -> Callable[[], Awaitable[list[str]]]:
    """Ask the `workflow` engine (else the first engine with a base url) which models it serves now."""

    async def live_ids() -> list[str]:
        engine = cfg.engines.get("workflow") or next((e for e in cfg.engines.values() if e.base_url), None)
        if engine is None or not engine.base_url:
            raise LiveModelsError("no engine has a base_url")
        return await fetch_live_model_ids(engine.base_url, engine.api_key, http=http)

    return live_ids


def _workflow_publisher(cfg: AirlieConfig) -> Callable[[WorkflowDraft], Awaitable[tuple[int, str]]]:
    """What publishes a draft as a PR: publish_workflow from airlie's own checkout (found when a publish
    starts), through the story's Publisher as one PR on one branch (the bot when story.github_app is set)."""
    from airlie.story.jobs import github_app

    publisher = Publisher(remote=cfg.story.remote, app=github_app(cfg), publish="single")
    locks: dict[
        str, asyncio.Lock
    ] = {}  # one publish per workflow at a time: they share a worktree and branch

    async def publish(draft: WorkflowDraft) -> tuple[int, str]:
        home = home_checkout()
        if home is None:
            raise HTTPException(503, "airlie's own checkout was not found: serve runs from no git checkout")
        async with locks.setdefault(draft.name, asyncio.Lock()):
            return await publish_workflow(cfg, publisher, draft, home=home)

    return publish


CHAT_COMPLETIONS_READ_TIMEOUT_S = 900.0
"""How long `/v1/chat/completions` waits on the engine (stream and non-stream). Non-streamed sends no bytes
until the reply is whole, so a long thinking reply outlasts the shared client's 600 s default; streamed
replies used the same default before this constant was applied on the streaming upstream request. The
bridge's llm jobs
(`bridge.llm.timeout_s`) wait as long as this. Every other upstream call keeps 600 s."""


def create_app(
    cfg: AirlieConfig,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    orchestrator_factory: Callable[..., Any] | None = None,
    api_key: str | None = None,
    accepted_api_keys: tuple[str, ...] | None = None,
    allow_bootstrap: bool = True,
    story_job: Callable[..., Any] | None = None,
    initiative_job: Callable[..., Any] | None = None,
    story_restart: Callable[..., Any] | None = None,
    story_adopt: Callable[..., Any] | None = None,
    auth_store: AuthStore | None = None,
    update_store: UpdateStore | None = None,
    squads: SquadStore | None = None,
    agents: AgentStore | None = None,
    now: Callable[[], float] = time.time,
    next_dir: Path | None = None,
    manager: Manager | None = None,
    repo_sessions: Callable[..., RepoSessions] | None = None,
    pinnable: Callable[[], Awaitable[list[str]]] | None = None,
    repo_sources: Mapping[str, RepoSource] | None = None,
    model_live_ids: Callable[[], Awaitable[list[str]]] | None = None,
    chat_engine_probe: Callable[[str], Awaitable[None]] | None = None,
    run_start: Callable[..., Awaitable[Any]] | None = None,
    run_engine: Callable[[], Any] | None = None,
    companion: CompanionStore | None = _COMPANION_UNSET,
) -> FastAPI:
    """`api_key`: when set, `Authorization: Bearer <key>` is the admin; every /v1 route needs a principal
    (the key, a Tailscale identity or a passkey session: airlie.auth.principal).
    `allow_bootstrap`: when false (a routable `--host`), the fresh-install loopback admin is off — see
    `airlie.auth.principal.bind_allows_bootstrap`.
    `story_job` builds the job `POST /v1/airlie/stories` starts (default: airlie.story.factory.story_job);
    `initiative_job` the one the initiative routes start (default: airlie.story.factory.initiative_job);
    `story_restart` what `POST /v1/airlie/stories/{key}/restart` runs (default:
    airlie.story.factory.restart_one); `story_adopt` what `POST /v1/airlie/stories/{key}/adopt-workflow` runs
    (default: airlie.story.factory.adopt_one).
    `auth_store` (default: observability.state_dir/auth.sqlite), `now` and `next_dir` (the Vue app's build,
    default NEXT_DIR) are for tests.
    `manager` starts, holds and stops the repository chats' VMs (default: one with no resources at first,
    inside the memory budget `memory.wired_limit_mb` less the OS reserve and `manager.margin_gb`).
    `repo_sessions` builds what runs repository chats in VMs, given `(cfg, manager, threads, confirmations,
    access)`
    (default: Tart boxes, chat.repo_session.default_repo_sessions; tests give one over FakeBox).
    `pinnable` lists the local checkouts airlie has (default: what `GET /v1/airlie/repos/names` answers,
    read from the checkouts and the board's labels): with no source linked they are the repositories a person
    may use, else the ones no source reaches may be pinned as extras.
    `repo_sources` are the accounts a person may link to list their repositories from (default: GitHub, for
    each of `chat.sources` the config gives a client id; tests give one over a mock transport).
    `model_live_ids` asks the engine for its model ids for the Admin models list (default: GET
    `/models` of the `workflow` engine, else the first engine with a base url; tests give a fake).
    `run_start` replaces what the board run dispatcher calls to run an approved card's workflow (default:
    airlie.workflow.trigger.start_workflow, in the card's checkout, over `run_engine`'s engine: default an
    HTTP engine; tests give a fake). The dispatcher is `app.state.dispatcher`.
    `companion` is the health/memory store (default: opened from `cfg.companion`; None disables it, and
    its routes answer 503)."""
    app = FastAPI(title="airlie", version=__version__)
    started_commit = (
        build_commit()
    )  # the code this process runs: a pull after it changes the checkout, not this
    started_release = running_release(started_commit)  # read once: an image does not change under us
    chat_prober: Any = chat_engine_probe or EngineProber(transport)
    client = httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(600.0, connect=10.0))
    factory = orchestrator_factory or _default_factory
    feed = Feed()
    app.state.feed = feed
    jobs = Jobs(feed.publish)
    watcher = Watcher(cfg.observability.state_dir.expanduser(), feed)
    app.state.watcher = watcher
    make_story = story_job or _story_job_factory()
    make_initiative = initiative_job or _initiative_job_factory()
    restart_story = story_restart or _story_restart_factory()
    adopt_story = story_adopt or _story_adopt_factory()
    board = BoardStore(cfg.observability.state_dir.expanduser() / "board.sqlite", prefix=cfg.board.prefix)
    # The per-person stores: built here so a serve that was never handed one still answers its routes. A test
    # may stand its own in by passing squads or agents.
    state = cfg.observability.state_dir.expanduser()
    squads = squads or SquadStore(state / "squads.sqlite")
    agents = agents or AgentStore(state / "agents.sqlite")
    dispatcher = build_dispatcher(
        cfg,
        board,
        feed.publish,
        now,
        start=run_start,
        engine_factory=run_engine,
        transport=transport,
    )
    app.state.dispatcher = dispatcher
    # The updater is optional: a store + panel only exist when the section is on, and a test can
    # stand its own store in by passing update_store.
    from airlie.update import api as update_api
    from airlie.update.store import update_store_path

    update_store = update_store or (
        UpdateStore(update_store_path(cfg.observability.state_dir)) if cfg.update.enabled else None
    )
    app.state.update_ticker = None
    if update_store is not None and cfg.update.enabled:
        app.include_router(update_api.updates_router(cfg, update_store, started_release))
    # imported here: the manager's clock lives under airlie.serve, whose package imports this module (and the
    # chat routes import the manager)
    from airlie.chat.api import Busy, chat_router
    from airlie.chat.pins import pins_router
    from airlie.chat.repo_session import default_repo_sessions
    from airlie.manager.api import Leases, UnknownLease
    from airlie.manager.core import Manager as ManagerImpl

    if manager is None:
        manager = ManagerImpl(
            [],  # airlie starts no inference server: the manager holds only the repository chats' VMs
            budget_gb=cfg.memory.wired_limit_mb / 1024 - cfg.memory.os_reserve_gb - cfg.manager.margin_gb,
            clock=RealClock(),
            wait_timeout_s=cfg.manager.wait_timeout_s,
        )
    manager.watch(lambda s: feed.publish("engines", s.name))
    leases = Leases(manager, ttl_s=cfg.manager.lease_ttl_s)
    managed = {s.name for s in manager.status()}
    app.state.manager = manager
    engine_tasks: list[asyncio.Task[Any]] = []
    serving_cm = ExitStack()

    def workflow_check(name: str) -> str | None:
        """What stops workflow `name` resolving over the board's drafts as they are now, or None."""
        problems = board_problems(cfg, board.drafts(), name)
        return "; ".join(problems) or None

    local = cfg.story.board == "local"  # drafts live in the local board's store; a Jira card is not checked

    def started(key: str) -> bool:
        """The card has a saved state: it started on the workflow it snapshotted."""
        from airlie.story.jobs import _saved

        return _saved(cfg, key) is not None

    app.include_router(
        board_router(
            board,
            feed.publish,
            workflow_check=workflow_check if local else None,
            started=started if local else None,
            notify=dispatcher.notify_status,
        )
    )
    if local:
        app.include_router(workflows_router(cfg, board, feed.publish, _workflow_publisher(cfg)))

    def repo_path(raw: str) -> Path:
        repo = Path(raw).expanduser().resolve()
        if not (repo / ".git").exists():
            raise HTTPException(400, f"{repo} is not a git repository")
        return repo

    def image_paths(raw: list[str]) -> list[Path]:
        images = [Path(p).expanduser().resolve() for p in raw]
        for p in images:
            if not p.is_file():
                raise HTTPException(400, f"image not found: {p}")
        return images

    if companion is _COMPANION_UNSET:
        companion = open_companion(cfg.companion)
    app.state.companion = companion
    app.include_router(companion_router(companion))
    store = auth_store or AuthStore(cfg.observability.state_dir.expanduser() / "auth.sqlite")
    resolver = Resolver(
        store,
        cfg.auth,
        api_key,
        accepted_api_keys=accepted_api_keys,
        allow_bootstrap=allow_bootstrap,
    )
    app.state.allow_bootstrap = allow_bootstrap

    @app.middleware("http")
    async def _require_principal(request: Request, call_next: Callable[..., Any]) -> Any:
        principal: Principal | None = None
        if (
            request.url.path.startswith("/v1")
            and request.url.path not in PUBLIC_PATHS
            and request.url.path != "/v1/airlie/devices/claim"
        ):
            try:
                principal = await resolver.resolve(request)
            except NotInvited:
                return JSONResponse({"error": "not invited"}, status_code=401)
            if principal is None:
                # the metrics tab's own phrase (AC6); every other /v1 route keeps 'not signed in'
                error = (
                    "missing or invalid API key"
                    if request.url.path.startswith("/v1/metrics")
                    else "not signed in"
                )
                return JSONResponse({"error": error}, status_code=401)
            request.state.principal = principal
        response = await call_next(request)
        if principal is not None and principal.via == "session":
            _renew_session(request, response)
        return response

    def _renew_session(request: Request, response: Response) -> None:
        """A sign-in with under half its life left is extended on use (same token, so a request in flight with
        the old cookie keeps working); an idle one runs out.

        How far it may be extended is the store's answer rather than this function's: `session_renewal`
        pairs the expiry with a ceiling, and a session minted through an IdP carries one
        (`auth.oidc.session_hours`, fixed when the callback minted it). Renewing such a session to
        `session_days` would be exactly the drift the spec names — a person the IdP has already deactivated
        holding a self-renewing airlie cookie — and this is the only place it can be prevented, because the
        route that minted the session is not the one renewing it.
        So the extension is clamped to the ceiling, and a session already at it is left alone entirely: no
        Set-Cookie, so the browser's own expiry is not pushed out from under it either.
        """
        token = request.cookies.get(SESSION_COOKIE)
        if token is None:
            return
        left, ceiling = store.session_renewal(token)
        if left is None:
            return
        horizon = cfg.auth.session_days * 86400
        if left - now() >= horizon / 2:
            return  # still young: nothing to do, and no Set-Cookie to write
        limit = horizon if ceiling is None else min(horizon, ceiling - now())
        if limit <= 0:
            return  # at or past its ceiling: it ends on its own, and signing in again is the way back
        store.extend_session(token, limit / 86400)
        set_session_cookie(response, request, cfg.auth, token, limit)

    app.include_router(
        auth_router(
            store,
            resolver,
            cfg.auth,
            now=now,
            update_panel=cfg.update.enabled and cfg.update.panel,
            oidc=build_oidc_flow(cfg, store=store, transport=transport, now=now),
        )
    )

    sender: PushSender | None = None
    public_key: str | None = None
    if cfg.notifications.contact:
        key_path = cfg.notifications.vapid_key or cfg.observability.state_dir / "vapid.pem"
        vapid = load_or_create_vapid(key_path.expanduser())
        sender = PushSender(vapid, cfg.notifications.contact, client)
        public_key = application_server_key(vapid)
    notifier = Notifier(store, sender, cfg.notifications.default_kinds)
    app.state.notifier = notifier
    story_notes: StoryNotes | None = None
    if sender is not None:  # the watcher polls with no page open only when push can send
        story_notes = StoryNotes(cfg.observability.state_dir.expanduser(), notifier)
        watcher.on_log = story_notes.on_log_change
    app.include_router(notifications_router(store, notifier, public_key, cfg.notifications.push_hosts))

    uploads = UploadStore(cfg.observability.state_dir.expanduser() / "uploads", cfg.chat.attachments, now=now)

    def owner_of(request: Request) -> Principal | None:
        return getattr(request.state, "principal", None)

    def may_see(principal: Principal | None, upload: Upload) -> bool:
        return principal is not None and (principal.role == "admin" or principal.user_id == upload.owner)

    @app.post("/v1/airlie/uploads", status_code=201)
    async def upload_file(
        request: Request, name: str = Query(min_length=1, max_length=1024)
    ) -> dict[str, Any]:
        """A Chat attachment: the raw bytes as the body. The kind is read from them; a body past its kind's
        limit is 413 and leaves nothing behind."""
        principal = owner_of(request)
        owner = principal.user_id if principal is not None else "nobody"
        try:
            saved = await uploads.save(name, request.stream(), owner)
        except UploadTooLarge as e:
            raise HTTPException(413, str(e)) from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return saved.public()

    @app.get("/v1/airlie/uploads/{upload_id}")
    async def get_upload(upload_id: str, request: Request) -> Response:
        """An attachment's bytes, to the person who uploaded it (or an admin); anyone else gets the 404 an
        unknown id gets. Only a picture or a video is shown inline: anything else downloads, so an uploaded
        page never runs as this site."""
        found = uploads.get(upload_id)
        if found is None or not may_see(owner_of(request), found):
            raise HTTPException(404, "no such upload")
        inline = found.kind in MEDIA
        return FileResponse(
            uploads.path(found),
            media_type=found.mime if inline else "application/octet-stream",
            filename=found.name,
            content_disposition_type="inline" if inline else "attachment",
            headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"},
        )

    chat_skills: dict[str, Skill] = {}
    if "chat" in cfg.roles and cfg.roles["chat"].skills is not None:  # a bad skill file stops the server here
        chat_skills = {s.name: s for s in load_chat_skills(cfg.roles["chat"].skills)}

    model_allowlist = ModelAllowlist(cfg.observability.state_dir.expanduser() / "models.sqlite")

    def served_name(model: str) -> str:
        return cfg.engines[cfg.engine_for_model(model)].passthru_name(model)

    def catalog_allowed(model: str) -> bool:
        """A catalog model is allowed unless it, or the name the engine knows it by, is switched off."""
        names = list(dict.fromkeys([model, served_name(model)]))
        return allowed_ids(model_allowlist, names) == names

    def upstream(name: str) -> tuple[str, str, dict[str, str], str | None]:
        """(engine base url, served model name, headers, prompt-or-None) for a role or a raw catalog model."""
        if name in cfg.roles:
            model, prompt = cfg.roles[name].model, prompt_text(cfg.roles[name].prompt)
        elif name in cfg.models:
            model, prompt = name, None
        else:
            known = ", ".join([*cfg.roles, *cfg.models])
            raise HTTPException(404, f"unknown model '{name}'; roles and catalog models: {known}")
        if not catalog_allowed(model):
            raise HTTPException(400, f"model '{model}' is not allowed in airlie")
        e = cfg.engines[cfg.engine_for_model(model)]
        if e.format == "anthropic":
            headers = anthropic_headers(e.api_key)
        else:
            headers = {"Authorization": f"Bearer {e.api_key}"} if e.api_key else {}
        return (e.base_url or "").rstrip("/"), e.passthru_name(model), headers, prompt

    next_root = (next_dir or NEXT_DIR).resolve()

    @app.get("/health")
    async def health() -> dict[str, Any]:
        # `line` kept for clients that still read it; the timer ticker is gone, and with the beat the lanes
        # that filled it — no last_tick / lanes to report.
        return {
            "status": "ok",
            "roles": list(cfg.roles),
            "commit": started_commit,
            "version": started_release.version,
            "image_digest": started_release.image_digest,
            "schema_epoch": started_release.schema_epoch,
            "line": {
                "last_tick": None,
                "line": None,
            },
        }

    def engine_row(s: Any) -> dict[str, Any]:
        p = s.progress
        return {
            "name": s.name,
            "kind": s.kind,
            "state": s.state,
            "detail": s.detail,
            "progress": None
            if p is None
            else {
                "done_bytes": p.done_bytes,
                "total_bytes": p.total_bytes,
                "rate_bps": p.rate_bps,
                "eta_s": p.eta_s,
            },
            "holders": list(s.holders),
            "lifecycle": s.lifecycle,
            # the roles this engine serves, so a page can find its chat role's engine without naming it
            "roles": [r for r in cfg.roles if cfg.engine_for_role(r) == s.name],
        }

    def engine_failed(name: str, e: EngineError) -> JSONResponse:
        return JSONResponse({"error": f"{name} failed: {e}", "engine": name}, status_code=503)

    def known_engine(name: str) -> None:
        if name not in managed:
            raise HTTPException(404, f"unknown engine '{name}'; engines: {', '.join(sorted(managed))}")

    @app.get("/v1/airlie/engines")
    async def engines_status() -> list[dict[str, Any]]:
        return [engine_row(s) for s in manager.status()]

    @app.post("/v1/airlie/engines/{name}/leases")
    async def lease_engine(name: str, body: LeaseRequest) -> Any:
        """Hold the engine (starting it if need be) until the lease is deleted or goes `ttl_s` unrenewed."""
        known_engine(name)
        try:
            lease = await leases.acquire(name)
        except EngineError as e:
            return engine_failed(name, e)
        return {"lease": lease, "ttl_s": leases.ttl_s}

    @app.put("/v1/airlie/engines/{name}/leases/{lease}", status_code=204)
    async def renew_lease(name: str, lease: str) -> Response:
        known_engine(name)
        try:
            leases.renew(name, lease)
        except UnknownLease:
            raise HTTPException(404, f"unknown lease '{lease}' on engine '{name}'") from None
        return Response(status_code=204)

    @app.delete("/v1/airlie/engines/{name}/leases/{lease}", status_code=204)
    async def release_lease(name: str, lease: str) -> Response:
        known_engine(name)
        try:
            await leases.release(name, lease)
        except UnknownLease:
            raise HTTPException(404, f"unknown lease '{lease}' on engine '{name}'") from None
        return Response(status_code=204)

    @app.get("/v1/events")
    async def events() -> StreamingResponse:
        """What changed, live: server-sent hints (`board` / `AIR-17`, `runs`, `jobs`) that a page answers by
        refetching. No history is kept; a reconnecting page refetches what it shows. Other processes' writes
        are noticed by the watcher, which this starts (and takes its baseline) before `: connected`."""
        return StreamingResponse(
            event_stream(feed, on_subscribed=watcher.ensure_running),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/v1/models")
    async def models() -> dict[str, Any]:
        served = [m for m in cfg.models if m not in cfg.roles and catalog_allowed(m)]
        return {
            "object": "list",
            "data": [{"id": r, "object": "model", "owned_by": "airlie"} for r in [*cfg.roles, *served]],
        }

    def chat_prompt(prompt: str, skill: Any) -> str:
        """The chat role's prompt with the list of skills it can suggest, and the one run for this request."""
        try:
            section = slash_section(chat_skills, None if skill is None else str(skill))
        except UnknownSkill as e:
            raise HTTPException(404, str(e)) from None
        return f"{prompt.rstrip()}\n\n{section}" if section else prompt

    @app.get("/v1/airlie/chat/attachments")
    async def attachment_limits() -> dict[str, Any]:
        """What the + may attach, so the composer refuses a too-large file before uploading it."""
        a = cfg.chat.attachments
        return {
            "max_per_message": a.max_per_message,
            "max_image_mb": a.max_image_mb,
            "max_video_mb": a.max_video_mb,
            "max_file_mb": a.max_file_mb,
        }

    @app.put("/v1/airlie/lhr/session")
    async def lhr_set_session(body: dict[str, Any]) -> dict[str, str]:
        """Store the Supabase access token for LHR authoring tools (state_dir/lhr/supabase_token)."""
        token = body.get("access_token")
        if not isinstance(token, str) or not token.strip():
            raise HTTPException(400, "access_token is required")
        from airlie.tools.lhr_session import LhrSessionStore

        LhrSessionStore(cfg.observability.state_dir).set_token(token)
        return {"status": "ok"}

    @app.get("/v1/airlie/chat/skills")
    async def chat_skill_list() -> dict[str, Any]:
        return {
            "skills": [
                {"name": s.name, "summary": s.summary, "action": s.action} for s in chat_skills.values()
            ]
        }

    async def attach(body: dict[str, Any], request: Request) -> dict[str, Any]:
        """The chat body with every `airlie_upload` part turned into what the chat model can take."""
        principal = owner_of(request)
        try:
            msgs = await attach_uploads(
                list(body.get("messages") or []),
                uploads,
                can_see=lambda u: may_see(principal, u),
                vision=cfg.roles["chat"].vision,
            )
        except TooManyAttachments as e:
            raise HTTPException(400, str(e)) from e
        return {**body, "messages": msgs}

    async def attach_for(
        principal: Principal, msgs: list[dict[str, Any]], vision: bool
    ) -> list[dict[str, Any]]:
        """`vision` is the chat role's: whether its model takes pictures."""
        return await attach_uploads(msgs, uploads, can_see=lambda u: may_see(principal, u), vision=vision)

    chat_threads = ThreadStore(
        cfg.observability.state_dir.expanduser() / "chat" / "threads.sqlite",
        default_model=cfg.roles["chat"].model if "chat" in cfg.roles else "",
    )
    superpowers, library_error = open_chat_library(cfg)
    if library_error is not None:
        log.error("chat is misconfigured, its turns answer 503: %s", library_error)
    chat_hooks = default_hooks(
        cfg,
        superpowers,
        chat_skills=chat_skills,
        uploads_limit=cfg.chat.attachments.max_per_message,
        notifier=notifier,
    )
    app.state.chat_threads = chat_threads
    app.state.chat_hooks = chat_hooks
    confirmations = Confirmations(cfg, cfg.observability.state_dir.expanduser() / "chat" / "approvals.sqlite")

    async def repo_names_known() -> list[str]:
        labels = [label for item in board.list() for label in item.labels]
        return await asyncio.to_thread(repo_names, cfg, labels)

    known_repos = pinnable or repo_names_known
    sources: dict[str, RepoSource] = (
        {
            name: GitHubSource(cfg.story.github_app, cfg.story.remote)
            for name in cfg.chat.sources
            if name == "github_app" and cfg.story.github_app.client_id is not None
        }
        if repo_sources is None
        else dict(repo_sources)
    )
    repo_access = RepoAccess(
        store,
        TokenVault(
            cfg.story.github_app.token_key_file,
            keep_out=tuple(
                p
                for p in (
                    cfg.observability.state_dir.expanduser(),
                    cfg.story.repos_root.expanduser(),
                    home_checkout(),
                    None if cfg.story.repo is None else cfg.story.repo.expanduser(),
                )
                if p is not None
            ),
        ),
        sources,
        known_repos,
        cache_s=cfg.chat.repo_list_cache_s,
        clock=now,
    )
    app.state.repo_access = repo_access
    repo_chats = (repo_sessions or default_repo_sessions)(
        cfg, manager, chat_threads, confirmations, repo_access
    )
    app.state.repo_sessions = repo_chats
    sweep_leftovers = _leftover_sweep(cfg, chat_threads) if repo_sessions is None else _no_sweep
    chat_threads.on_delete(repo_chats.delete)  # a chat's VM goes with it
    chat_busy = Busy()

    from airlie.devices.hub import DeviceHub

    device_hub = DeviceHub()
    app.state.device_hub = device_hub
    repo_chats._hub = device_hub
    repo_chats._device_owner = store.device_owner
    repo_chats._auth_store = store
    confirmations.device_probe = repo_chats.probe_device

    chat_prewarms: set[asyncio.Task[None]] = set()
    app.state.chat_prewarms = chat_prewarms  # the VMs new repository chats start in the background
    app.state.chat_busy = chat_busy  # `Server.shutdown` stops its turns before uvicorn waits for them
    app.include_router(
        chat_router(
            cfg,
            threads=chat_threads,
            library=superpowers,
            hooks=chat_hooks,
            web={
                "web_search": WebSearch(SearXNGProvider(cfg.web.search.url, UrllibClient())),
                "web_fetch": WebFetch(timeout_s=cfg.web.fetch_timeout_s),
            },
            chat_skills=chat_skills,
            library_error=library_error,
            manager=manager,
            attach=attach_for,
            uploads=uploads,
            transport=transport,
            busy=chat_busy,
            repo_sessions=repo_chats,
            confirmations=confirmations,
            publish=lambda topic, key: feed.publish(topic, key),
            access=repo_access,
            background=chat_prewarms,
            start_story=lambda text, repo, workflow: begin_story(None, text, repo, workflow),
            allowlist=model_allowlist,
            live_ids=model_live_ids or _live_model_ids(cfg, client),
            chat_slot=dispatcher.request_chat_slot,
            engine_probe=chat_prober,
            agents=agents,
            devices=store.devices,
            device_online=lambda device_id: device_hub.online(device_id),
            device_repos=lambda device_id: list(device_hub.repos.get(device_id, [])),
            companion=companion,
        )
    )
    app.include_router(
        models_router(
            model_allowlist,
            model_live_ids or _live_model_ids(cfg, client),
            {name: spec.label for name, spec in cfg.models.items()},
        )
    )
    app.include_router(
        pins_router(store, lambda topic, key: feed.publish(topic, key), repo_access, known_repos)
    )
    from airlie.devices.api import devices_router

    app.include_router(devices_router(store, device_hub, cfg.auth))
    if squads is not None:
        from airlie.cli import _http_engine
        from airlie.engine.protocol import Engine
        from airlie.squads.api import squads_router

        def squad_engine(role: str) -> Engine:
            """The engine a squad member runs on: its role's own, as a tool's run is."""
            return _http_engine(cfg, cfg.engine_for_role(role), transport=transport)

        app.include_router(squads_router(cfg, squads, squad_engine))
    from airlie.agents.api import agents_router

    app.include_router(agents_router(cfg, agents))
    app.include_router(
        sources_router(
            repo_access,
            sources,
            lambda topic, key: feed.publish(topic, key),
            configured=cfg.chat.sources,
            clock=now,
        )
    )

    @app.post("/v1/chat/completions")
    async def chat(body: dict[str, Any], request: Request) -> Any:
        name = str(body.get("model", ""))
        skill = body.get("skill")  # the Chat screen's slash command: ours, never the engine's
        if skill is not None:
            body = {k: v for k, v in body.items() if k != "skill"}
        base, served, headers, prompt = upstream(name)
        if name == "chat":
            prompt = chat_prompt(prompt or "", skill)
        elif skill is not None:
            raise HTTPException(400, "skills are for the chat role")
        if has_uploads(list(body.get("messages") or [])):
            if name != "chat":
                raise HTTPException(400, "attachments are for the chat role")
            body = await attach(body, request)
        msgs = list(body.get("messages") or [])
        if prompt is not None:
            if msgs and msgs[0].get("role") == "system":  # a client with its own harness (OpenCode, VS Code)
                # the rule is one sentence; the blank line that sets it off from the role prompt is ours
                bridge = "\n\n" + hub_text("client-bridge")
                msgs = [{"role": "system", "content": prompt.rstrip() + bridge}, *msgs]
            else:
                msgs = [{"role": "system", "content": prompt}, *msgs]
        out = {**body, "model": served, "messages": msgs}
        proxy_model = cfg.roles[name].model if name in cfg.roles else name
        dialect = dialect_for(cfg.engines[cfg.engine_for_model(proxy_model)].format)
        thinking = False
        if name in cfg.roles:
            spec = cfg.roles[name]
            out.setdefault("max_tokens", spec.max_tokens)
            thinking = bool(spec.thinking)
            sent = out.get("chat_template_kwargs")
            if isinstance(sent, dict) and "enable_thinking" in sent:
                thinking = bool(sent["enable_thinking"])  # what the client sent wins over the role's default
            if dialect == "openai":  # the role's thinking default, under what the client sent
                fields = thinking_fields(
                    dialect=dialect,
                    thinking=bool(spec.thinking),
                    budget=spec.thinking_budget,
                    chat_template_kwargs=spec.chat_template_kwargs,
                )
                out["chat_template_kwargs"] = {**fields["chat_template_kwargs"], **(sent or {})}
        tool_role = CHAT_SKILL_TOOL_ROLES.get(str(skill)) if skill is not None and name == "chat" else None
        if tool_role is not None:
            if out.get("stream"):
                raise HTTPException(400, "streaming is not supported for this skill")
            if tool_role not in cfg.roles:
                raise HTTPException(500, f"skill role {tool_role!r} is not configured")
            from airlie.cli import _http_engine
            from airlie.engine.types import GenRequest
            from airlie.tools.lhr import lhr_registry
            from airlie.tools.loop import DEFAULT_STEPS, generate_with_tools
            from airlie.tools.protocol import ToolContext

            role = cfg.roles[tool_role]
            engine = _http_engine(cfg, cfg.engine_for_role(tool_role), transport=transport)
            await engine.start()
            try:
                ctx = ToolContext(
                    cfg.observability.state_dir.expanduser(),
                    cfg.tools.shell_timeout_s,
                    cfg.tools.output_cap_chars,
                    role=tool_role,
                )
                principal = owner_of(request)

                def can_see_upload(upload: Upload) -> bool:
                    return may_see(principal, upload)

                tools = lhr_registry(cfg, ctx, uploads, can_see_upload, transport=transport)
                gen_req = GenRequest(
                    role=tool_role,
                    messages=_messages_from_wire(msgs),
                    sampling=role.sampling,
                    max_tokens=role.max_tokens,
                    thinking=role.thinking,
                )
                res = await generate_with_tools(engine, gen_req, tools, role.max_steps or DEFAULT_STEPS)
            finally:
                await engine.stop()
            return _no_call_stops(_gen_to_chat_completion(res, name))
        holding = AsyncExitStack()  # the role's engine, held (and started if need be) for the upstream call
        engine_name = cfg.engine_for_model(proxy_model)
        holder = f"chat:{uuid.uuid4().hex}"
        reply: Any = None
        try:
            if engine_name in managed:
                await holding.enter_async_context(manager.hold(engine_name, holder))
            if dialect == "anthropic":
                budget = cfg.roles[name].thinking_budget if name in cfg.roles else None
                out = tune_anthropic_request(
                    to_anthropic_messages_body(out), thinking=thinking, budget=budget
                )
            reply = await upstream_chat(
                out,
                base,
                headers,
                holding,
                engine=engine_name,
                proxy_model=proxy_model,
                holder=holder,
                dialect=dialect,
            )
            return reply
        except EngineError as e:
            return engine_failed(engine_name, e)
        finally:
            if not isinstance(reply, HeldStream):  # a streamed reply releases the hold when it ends
                await release(holding)

    async def upstream_chat(
        out: dict[str, Any],
        base: str,
        headers: dict[str, str],
        holding: AsyncExitStack,
        *,
        engine: str = "",
        proxy_model: str = "",
        holder: str = "",
        dialect: Dialect = "openai",
    ) -> Any:
        url = messages_url(base) if dialect == "anthropic" else f"{base}/chat/completions"
        if out.get("stream"):
            req = client.build_request(
                "POST",
                url,
                json=out,
                headers=headers,
                timeout=httpx.Timeout(600.0, connect=10.0, read=CHAT_COMPLETIONS_READ_TIMEOUT_S),
            )
            resp = await client.send(req, stream=True)
            stream_end = ChatStreamEnd(engine=engine, model=proxy_model, holder=holder)

            wire = resp.aiter_bytes()
            if dialect == "anthropic" and resp.status_code == 200:
                wire = openai_sse_from_anthropic(wire)  # the client keeps reading Chat Completions

            async def gen() -> AsyncIterator[bytes]:
                repair = ToolCallStreamRepair()
                buf = b""
                try:
                    async for chunk in wire:
                        buf += chunk
                        while b"\n\n" in buf:
                            frame, buf = buf.split(b"\n\n", 1)
                            stream_end.frames += 1
                            if b"data: [DONE]" in frame or frame.strip() == b"data: [DONE]":
                                stream_end.saw_done = True
                            yield repair.frame(frame) + b"\n\n"
                    if buf:
                        stream_end.frames += 1
                        if b"data: [DONE]" in buf:
                            stream_end.saw_done = True
                        yield repair.frame(buf)
                    if stream_end.reason == "in_progress":
                        stream_end.reason = "clean" if stream_end.saw_done else "upstream_eof"
                except httpx.HTTPError as exc:
                    stream_end.reason = "upstream_error"
                    stream_end.detail = type(exc).__name__
                    raise
                finally:
                    try:
                        await resp.aclose()
                    finally:
                        await release(holding)

            return HeldStream(
                gen(),
                holding,
                stream_end=stream_end,
                status_code=resp.status_code,
                media_type="text/event-stream",
            )
        r = await client.post(
            url,
            json=out,
            headers=headers,
            timeout=httpx.Timeout(600.0, connect=10.0, read=CHAT_COMPLETIONS_READ_TIMEOUT_S),
        )
        if r.status_code != 200:
            raise HTTPException(r.status_code, r.text[:500])
        reply = r.json()
        if dialect == "anthropic":
            reply = from_anthropic_message_response(reply)
        return _no_call_stops(reply)

    @app.post("/v1/airlie/run")
    async def run(req: RunRequest) -> dict[str, Any]:
        repo, images = repo_path(req.repo), image_paths(req.images)
        orch = factory(cfg, req.k, topology=req.topology) if req.topology else factory(cfg, req.k)
        if images:
            report = await orch.execute_task(req.goal, repo=repo, test_cmd=req.test_cmd, images=images)
        else:
            report = await orch.execute_task(req.goal, repo=repo, test_cmd=req.test_cmd)
        return {
            "run_id": report.run_id,
            "winner": report.winner,
            "final_answer": report.final_answer,
            "scores": report.scores,
            "wall_ms": report.wall_ms,
            "run_dir": str(report.run_dir.path),
            "teams": [
                {
                    "team_id": t.team_id,
                    "ok": t.ok,
                    "stop_reason": t.stop_reason,
                    "steps": t.steps,
                    "final_text": t.final_text,
                }
                for t in report.teams
            ],
        }

    @app.post("/v1/airlie/plans", status_code=202)
    async def start_plan(req: PlanRequest) -> dict[str, Any]:
        repo, images = repo_path(req.repo), image_paths(req.images)
        orch: StudioOrchestrator = factory(cfg, None, topology="studio")
        work = orch.plan(req.goal, repo=repo, test_cmd=req.test_cmd, images=images)
        rid = orch.run_dir.run_id
        job = jobs.start("plan", rid, orch.run_dir.events_path, _finish_plan(rid, work))
        return {"job_id": job.id, "kind": job.kind}

    @app.post("/v1/airlie/runs", status_code=202)
    async def start_run(req: StartRun) -> dict[str, Any]:
        repo, images = repo_path(req.repo), image_paths(req.images)
        if req.base is not None and (req.base.startswith("-") or rev_parse(repo, req.base) is None):
            raise HTTPException(400, f"base {req.base!r} is not a branch, tag or commit in {repo}")
        given: Plan | None = None
        if req.plan is not None:
            try:
                given = plan_from_dict(req.plan)
                check_plan(cfg, pin(given))
            except PlanError as e:
                raise HTTPException(400, f"plan rejected: {e}") from e
        # last: the orchestrator makes its run directory when it is built, so a rejected request leaves none
        orch: StudioOrchestrator = factory(cfg, None, topology="studio")
        work = orch.execute_task(
            req.goal,
            repo=repo,
            test_cmd=req.test_cmd,
            images=images,
            plan=given,
            base=req.base,
            synthesise=req.synthesise,
        )
        job = jobs.start("run", orch.run_dir.run_id, orch.run_dir.events_path, _finish_run(work))
        return {"job_id": job.id, "kind": job.kind}

    @app.post("/v1/workflows/{name}/run")
    async def run_workflow_route(name: str, body: WorkflowRunRequest, req: Request) -> dict[str, Any]:
        """Run a workflow from `config/workflows/` with `inputs` and return its outputs — the execution
        surface the workflow screen (and anything else) calls. The run's tool nodes (`generate_image`) get
        the caller's own uploads and ownership; a model node runs over the chat role's engine, started as
        the board starts it (starting holds no connection, so a tool-only workflow never touches the network
        through it)."""
        principal = getattr(req.state, "principal", None)
        if principal is None:
            raise HTTPException(401, "not authenticated")
        if name not in cfg.workflows:
            raise HTTPException(404, f"no workflow {name!r}")
        from airlie.cli import _http_engine
        from airlie.tools.image_gen import GenerateImage
        from airlie.tools.protocol import ToolContext
        from airlie.tools.registry import ToolRegistry
        from airlie.workflow.trigger import start_workflow

        engine_name = cfg.engine_for_role("chat") if "chat" in cfg.roles else next(iter(cfg.engines))
        engine = _http_engine(cfg, engine_name, transport=transport)
        workdir = state / "runs" / f"workflow-{name}-{uuid.uuid4().hex}"
        workdir.mkdir(parents=True, exist_ok=True)
        registry = ToolRegistry(
            [GenerateImage(cfg, uploads, str(principal.user_id), transport=transport)],
            ToolContext(worktree=workdir, role="workflow"),
        )
        await engine.start()
        try:
            result = await start_workflow(
                name,
                cfg=cfg,
                engine=engine,
                workdir=workdir,
                card=body.inputs,
                tools=registry,
                owner=str(principal.user_id),
            )
        finally:
            await engine.stop()
        return {"outputs": result.outputs, "ended": result.ended}

    @app.post("/v1/airlie/stories", status_code=202)
    async def start_story(req: StoryRequest) -> dict[str, Any]:
        return await begin_story(req.card, req.text, req.repo, req.workflow)

    async def begin_story(
        card: str | None, text: str | None, repo_in: str | None, workflow_in: str | None = None
    ) -> dict[str, Any]:
        """Start a story job from a board card or a written request (also the chat's Start story): its
        `job_id` and `kind`, or an HTTPException saying why not. A written request's `workflow` (blank is
        none) goes to the job, which makes the card with a `workflow:<name>` label for it; none, no label."""
        if (card is None) == (text is None):
            raise HTTPException(400, "pass exactly one of card or text")
        repo = (repo_in or "").strip() or None  # a blank repo is none, all the way to the story
        if card is not None and repo is not None:
            raise HTTPException(422, ISSUE_REPO)
        workflow = (workflow_in or "").strip() or None
        if card is not None and workflow is not None:
            raise HTTPException(422, ISSUE_WORKFLOW)

        def running(job_id: str) -> bool:
            job = jobs.get(job_id)
            return job is not None and job.state == "running"

        try:
            job_id, events, work = await make_story(
                cfg, card=card, text=text, repo=repo, workflow=workflow, running=running
            )
        except StoryRunning as e:  # decided before the story is placed: its issue is read, not told or moved
            raise HTTPException(409, str(e)) from e
        except (StorySetupError, BoardError) as e:
            raise HTTPException(400, str(e)) from e
        try:
            job = jobs.start("story", job_id, events, work)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        return {"job_id": job.id, "kind": job.kind}

    def job_running(job_id: str) -> bool:
        job = jobs.get(job_id)
        return job is not None and job.state == "running"

    async def start_turn(key: str) -> Response:
        """Start the specs phase's next piece for the initiative `key` (D15, N6): 202 with the job, 409 with
        the busy line while a story holds the lock (the comment stays on the card; the tick runs the turn)."""
        try:
            job_id, events, work = await make_initiative(cfg, key=key, running=job_running)
        except StoryBusy as e:
            return JSONResponse({"error": str(e)}, status_code=409)
        except StoryRunning as e:
            raise HTTPException(409, str(e)) from e
        except BoardError as e:
            raise HTTPException(404, str(e)) from e
        except StorySetupError as e:
            raise HTTPException(400, str(e)) from e
        try:
            job = jobs.start("initiative", job_id, events, work)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
        return JSONResponse({"job_id": job.id, "kind": job.kind}, status_code=202)

    @app.post("/v1/airlie/stories/{key}/restart")
    async def story_restart_post(
        key: str, request: Request, req: RestartRequest | None = None
    ) -> dict[str, Any]:
        """Start the story `key` over from a step (airlie.story.restart), as the person signed in: its open
        PRs closed, the branches and worktrees of what goes removed, its record archived, the rest moved onto
        the trunk fetched now, the card back in approved. 409 while it runs; 422 for an item that is not a
        story, a merged PR, a step it has not reached or kept layers that do not replay on the trunk, each
        refused before anything changed. 502 when gh cannot read the PRs (nothing changed), and for any
        failure once the first PR was closed (RestartIncomplete, whatever raised it: the card waits out of the
        line, and the same request again finishes it)."""
        principal = owner_of(request)
        by = principal.name if principal is not None else "person"
        try:
            point = (req or RestartRequest()).point  # no body: from scratch
            done = await restart_story(cfg, key, point, by=by, running=job_running)
        except RestartIncomplete as e:
            feed.publish("board", key)  # the card moved out of the line
            raise HTTPException(502, str(e)) from e
        except StoryRunning as e:
            raise HTTPException(409, str(e)) from e
        except (RestartError, BoardError) as e:
            raise HTTPException(422, str(e)) from e
        except StorySetupError as e:
            raise HTTPException(400, str(e)) from e
        except PublishError as e:
            raise HTTPException(502, f"{e}; nothing was changed: send it again") from e
        feed.publish("board", key)
        return dict(done.to_dict())

    @app.post("/v1/airlie/stories/{key}/adopt-workflow")
    async def story_adopt_post(key: str, request: Request) -> dict[str, Any]:
        """The story `key` takes the current workflow in place of the snapshot it started on (D24), as the
        person signed in asked: its next run goes on by the artifacts it has. 409 while it runs; 422 for a
        story that has not started or keeps no snapshot, a workflow that does not resolve now, or an item
        that is not a story; nothing changes on a refusal."""
        principal = owner_of(request)
        by = principal.name if principal is not None else "person"
        try:
            done = await adopt_story(cfg, key, by=by, running=job_running)
        except StoryRunning as e:
            raise HTTPException(409, str(e)) from e
        except (WorkflowError, BoardError) as e:
            raise HTTPException(422, str(e)) from e
        except StorySetupError as e:
            raise HTTPException(400, str(e)) from e
        feed.publish("board", key)
        return dict(done.to_dict())

    @app.post("/v1/airlie/initiatives", status_code=202)
    async def start_initiative(req: InitiativeRequest, request: Request) -> Response:
        """An initiative from a person's paragraph: the card is made and approved, and its first turn (the
        first question) starts at once. The card stands whatever the turn does: when a story holds the lock,
        or the turn cannot start, the answer says so beside the key and the tick takes over."""
        principal = owner_of(request)
        labels = [f"repo:{r}" for r in req.repos]
        if req.budget_hours is not None:
            labels.append(f"budget:{req.budget_hours:g}h")
        title = (req.title or req.text.strip().splitlines()[0]).strip()[:200]
        item = board.create(
            level="initiative",
            title=title,
            description=req.text,
            labels=labels,
            created_by=principal.name if principal is not None else "noah",
        )
        board.update(item.key, status="approved", by=principal.name if principal is not None else "person")
        feed.publish("board", item.key)
        answer = await start_turn(item.key)
        if answer.status_code == 202:
            return JSONResponse({"key": item.key, **json.loads(bytes(answer.body))}, status_code=202)
        if answer.status_code == 409 and isinstance(answer, JSONResponse):
            waiting = json.loads(bytes(answer.body))["error"]
            return JSONResponse({"key": item.key, "job_id": None, "waiting": waiting}, status_code=202)
        return answer

    @app.post("/v1/airlie/initiatives/{key}/turn", status_code=202)
    async def turn_initiative(key: str) -> Response:
        return await start_turn(key)

    @app.get("/v1/airlie/jobs")
    async def job_list() -> dict[str, Any]:
        return {"jobs": jobs.list()}

    @app.get("/v1/airlie/running")
    async def running_list() -> dict[str, Any]:
        """Every story and run in progress, whoever started it, newest activity first: the state directory
        says what the tick or a `task` command is doing; this server's running jobs stay listed however
        quiet (airlie.serve.running)."""
        live = frozenset(j["id"] for j in jobs.list() if j["state"] == "running")
        return {"running": in_progress(cfg.observability.state_dir.expanduser(), live=live, now=now())}

    @app.get("/v1/airlie/runs")
    async def run_list(limit: int = Query(50, ge=1, le=500)) -> dict[str, Any]:
        return {"runs": recent_runs(cfg.observability.state_dir, limit)}

    @app.get("/v1/airlie/runs/{run_id}/tree")
    async def run_tree_get(run_id: str, since: int = Query(0, ge=0), wait: float = 0.0) -> dict[str, Any]:
        """The topology page's tree of a run, followed by long polls as a job is: with `wait` the reply is
        held until the run's log grows past `since` lines, the run ends, or `wait` seconds pass."""
        models = {name: role.model for name, role in cfg.roles.items()}
        deadline = time.monotonic() + max(0.0, min(wait, 300.0))
        while True:
            try:
                tree = run_tree(cfg.observability.state_dir.expanduser(), run_id, models=models)
            except RunNotFound as e:
                raise HTTPException(404, str(e)) from None
            job = jobs.get(run_id)
            tree["job"] = job.state if job is not None else None
            if job is not None and job.state in ("failed", "cancelled"):
                tree["state"] = job.state  # it ended without its run_done
            ended = tree["state"] != "running" or tree["job"] not in (None, "running")
            if tree["next"] > since or ended or time.monotonic() >= deadline:
                return tree
            await asyncio.sleep(0.25)

    @app.get("/v1/airlie/runs/{run_id}/flow")
    async def run_flow_get(run_id: str) -> dict[str, Any]:
        """A run of any topology as the workflow view draws it (airlie.serve.run_flow), with `job`: this
        server's job state for it, or None; and `plan`: the plan its finished plan job returned, for a person
        to approve before anything is built, or None."""
        models = {name: role.model for name, role in cfg.roles.items()}
        state, job = cfg.observability.state_dir.expanduser(), jobs.get(run_id)
        try:
            flow = run_flow(state, run_id, models=models, ended=_ended(job))
        except RunNotFound as e:
            raise HTTPException(404, str(e)) from None
        flow["job"] = job.state if job is not None else None
        flow["plan"] = _plan_of(job)
        return flow

    @app.get("/v1/airlie/runs/{run_id}/flow/{node_id}/{job_id}")
    async def run_job_get(run_id: str, node_id: str, job_id: str) -> dict[str, Any]:
        state = cfg.observability.state_dir.expanduser()
        try:
            return run_job_detail(state, run_id, node_id, job_id, ended=_ended(jobs.get(run_id)))
        except RunNotFound as e:
            raise HTTPException(404, str(e)) from None

    @app.get("/v1/airlie/stories")
    async def story_list(
        page: int = Query(1, ge=1),
        size: int | None = Query(None, ge=1, le=100),
        stage: str | None = None,
        repo: str | None = None,
        blocked: bool | None = None,
        q: str | None = None,
        sort: Literal["activity", "key", "stage"] = "activity",
        active_from: float | None = None,
        active_to: float | None = None,
    ) -> dict[str, Any]:
        if stage is not None and stage not in STAGES:
            raise HTTPException(422, f"unknown stage {stage!r}; use one of {', '.join(STAGES)}")
        rows = stories(cfg.observability.state_dir)
        return story_page(
            rows,
            page=page,
            size=size,
            stage=stage,
            repo=repo,
            blocked=blocked,
            q=q,
            sort=sort,
            active_from=active_from,
            active_to=active_to,
        )

    @app.get("/v1/airlie/stories/{key}/flow")
    async def story_flow_get(key: str) -> dict[str, Any]:
        try:
            return story_flow(cfg.observability.state_dir.expanduser(), key, held=job_running(f"story-{key}"))
        except StoryNotFound as e:
            raise HTTPException(404, str(e)) from None

    @app.get("/v1/airlie/stories/{key}/flow/{node_id}/{job_id}")
    async def story_job_get(key: str, node_id: str, job_id: str) -> dict[str, Any]:
        try:
            return job_detail(
                cfg.observability.state_dir.expanduser(),
                key,
                node_id,
                job_id,
                held=job_running(f"story-{key}"),
            )
        except StoryNotFound as e:
            raise HTTPException(404, str(e)) from None

    @app.get("/v1/airlie/line")
    async def line_get() -> dict[str, Any]:
        """The line as one row (planning-line P5b, D11): the gates, the hours queued, the blocked stories with
        their diagnosis and fix card."""
        return await asyncio.to_thread(line_row, cfg, board, last_tick=None, now=now())

    @app.get("/v1/airlie/line/events")
    async def line_events_get(limit: int = Query(100, ge=1, le=1000)) -> dict[str, Any]:
        """The tail of the line's own log (`line/events.jsonl`): ticks, gates, pauses, fixes."""
        return {"events": line_events_tail(cfg.observability.state_dir.expanduser(), limit)}

    @app.get("/v1/airlie/line/stats")
    async def line_stats_get(since: str | None = Query(None)) -> dict[str, Any]:
        """The numbers that judge the line (planning-line P5b, D9): the unattended rate, blocks by class and
        kind, hours against estimates, the amigos' objections, the budgets' overruns. `since` is a date or
        epoch seconds."""
        try:
            floor = parse_since(since) if since else None
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return await asyncio.to_thread(
            line_stats,
            cfg.observability.state_dir.expanduser(),
            board,
            since=floor,
            roles=frozenset(cfg.roles),
        )

    @app.get("/v1/airlie/epics")
    async def epic_list() -> dict[str, Any]:
        """The epics the line has planned (or tried to), from their records: key, title, stage, stories."""
        return {"epics": epics(cfg.observability.state_dir.expanduser())}

    @app.get("/v1/airlie/epics/{key}/flow")
    async def epic_flow_get(key: str) -> dict[str, Any]:
        """One epic: its plan, its stories with their board statuses and pipeline stages, its re-plans."""
        state = cfg.observability.state_dir.expanduser()
        statuses = {story.key: story.status for story in board.list(level="story")}
        try:
            return epic_flow(state, key, statuses)
        except StoryNotFound as e:
            raise HTTPException(404, str(e)) from None

    @app.get("/v1/airlie/initiatives")
    async def initiative_list() -> dict[str, Any]:
        """The initiatives the specs phase has a record for: stage, epics, hours, what each waits on."""
        return {"initiatives": initiatives(cfg.observability.state_dir.expanduser(), board)}

    @app.get("/v1/airlie/initiatives/{key}/flow")
    async def initiative_flow_get(key: str) -> dict[str, Any]:
        """One initiative: the dialogue, the consultations, the epics with their prices, verdicts and mockup
        pages, the hours already queued, and what it waits on."""
        try:
            return initiative_flow(cfg.observability.state_dir.expanduser(), board, key)
        except StoryNotFound as e:
            raise HTTPException(404, str(e)) from None

    @app.get("/v1/airlie/initiatives/{key}/mockups/{epic}/{file}")
    async def mockup_page(key: str, epic: str, file: str) -> Response:
        """A mockup page, as a file, locked down: only `option-<1-9>.html` of an epic id under the
        initiative's own directory is ever served (anything else is a 404), with a policy that lets the page
        run and fetch nothing."""
        if not OPTION_FILE.fullmatch(file) or not _EPIC_ID.fullmatch(epic):
            raise HTTPException(404, "no such mockup")
        try:
            folder = mockup_dir(cfg.observability.state_dir.expanduser(), key, epic)
        except ValueError:
            raise HTTPException(404, "no such mockup") from None
        page = folder / file
        if page.is_symlink() or not page.is_file():
            raise HTTPException(404, "no such mockup")
        return FileResponse(page, media_type="text/html", headers=MOCKUP_HEADERS)

    @app.post("/v1/airlie/epics/{key}/mockup")
    async def pick_mockup(key: str, req: PickRequest) -> dict[str, Any]:
        """A person's pick (D4): written into the epic card's block and label and the initiative's log. 404
        for an item that is no epic, 400 for an option the epic has no page for."""
        try:
            item = board.get(key)
        except KeyError:
            raise HTTPException(404, f"no item {key} on the board") from None
        if item.level != "epic":
            raise HTTPException(404, f"{key} is not an epic")
        try:
            spec = record_pick(board, cfg.observability.state_dir.expanduser(), key, req.option)
        except StoryError as e:
            raise HTTPException(400, str(e)) from e
        feed.publish("board", key)
        return spec.to_dict()

    @app.get("/v1/airlie/stories/{key}/diagnosis")
    async def story_diagnosis_get(key: str, n: int | None = Query(None, ge=1)) -> dict[str, Any]:
        """The diagnosis a block wrote (planning-line P5a): the class by rules, Muse's reading, what happens
        next, its Markdown and the paths of the evidence. 404 when the story has no diagnosis. The key names a
        directory of the state directory by name and nothing else."""
        state = cfg.observability.state_dir.expanduser()
        if not _STORY_DIR.fullmatch(key) or ".." in key:
            raise HTTPException(404, f"no diagnosis for {key!r}")
        d = read_diagnosis(state, key, n) if n is not None else latest(state, key)
        if d is None:
            raise HTTPException(404, f"{key} has no diagnosis" + (f" for block {n}" if n else ""))
        return diagnosis_json(d)

    @app.get("/v1/airlie/repos")
    async def repo_list() -> dict[str, Any]:
        return {"repos": repos(cfg)}

    @app.get("/v1/airlie/repos/names")
    async def repo_name_list() -> dict[str, Any]:
        return {"repos": await known_repos()}

    @app.get("/v1/airlie/jobs/{job_id}")
    async def job_status(job_id: str, since: int = Query(0, ge=0), wait: float = 0.0) -> dict[str, Any]:
        out = await jobs.status(job_id, since=since, wait=min(wait, 300.0))
        if out is None:
            raise HTTPException(404, f"no job '{job_id}' in this server (jobs do not survive a restart)")
        return out

    @app.delete("/v1/airlie/jobs/{job_id}")
    async def job_cancel(job_id: str) -> dict[str, Any]:
        if jobs.get(job_id) is None:
            raise HTTPException(404, f"no job '{job_id}'")
        return {"job_id": job_id, "cancelled": jobs.cancel(job_id)}

    METRIC_SLICES = ("role", "model", "topology", "task", "agent")
    METRIC_NAMES = ("generation_tps", "prefill_tps")
    """The slice and metric names the metrics tab's API accepts; the web layer (layer 4) uses the same set."""

    def _metric_time(raw: str | None, name: str) -> float | None:
        """An ISO8601 timestamp or epoch seconds, or None when absent."""
        if raw is None:
            return None
        try:
            return float(raw)
        except ValueError:
            from datetime import datetime

            return datetime.fromisoformat(raw).timestamp()

    def _metric_bucket_s(span: float) -> float:
        """The bucket width a range implies: 4h->5min, 24h->1h, 7d->6h, 30d->1d, all else 1d."""
        if span <= 4 * 3600:
            return 300.0
        if span <= 24 * 3600:
            return 3600.0
        if span <= 7 * 86400:
            return 6 * 3600.0
        return 86400.0

    def _metrics_auth(request: Request) -> None:
        """The metrics routes' own 401: the global middleware says 'not signed in', which the other
        serve/auth tests assert, so the metrics tab gets its own phrase here."""
        if getattr(request.state, "principal", None) is None:
            raise HTTPException(401, "missing or invalid API key")

    @app.get("/v1/metrics/summary")
    async def metrics_summary_route(
        request: Request,
        from_: str | None = Query(None, alias="from"),
        to: str | None = None,
        slice_: str = Query("role", alias="slice"),
    ) -> dict[str, Any]:
        _metrics_auth(request)
        if slice_ not in METRIC_SLICES:
            raise HTTPException(422, f"unknown slice '{slice_}'; use one of {', '.join(METRIC_SLICES)}")
        f = _metric_time(from_, "from")
        t = _metric_time(to, "to")
        if f is None or t is None:
            raise HTTPException(422, "from and to are required")
        if t <= f:
            raise HTTPException(422, "to must be after from")
        return metrics_summary(cfg.observability.state_dir.expanduser(), f, t, slice_)

    @app.get("/v1/metrics/series")
    async def metrics_series_route(
        request: Request,
        from_: str | None = Query(None, alias="from"),
        to: str | None = None,
        slice_: str = Query("role", alias="slice"),
        metric: str = "generation_tps",
    ) -> list[dict[str, Any]]:
        _metrics_auth(request)
        if slice_ not in METRIC_SLICES:
            raise HTTPException(422, f"unknown slice '{slice_}'; use one of {', '.join(METRIC_SLICES)}")
        if metric not in METRIC_NAMES:
            raise HTTPException(422, f"unknown metric '{metric}'; use one of {', '.join(METRIC_NAMES)}")
        f = _metric_time(from_, "from")
        t = _metric_time(to, "to")
        if f is None or t is None:
            raise HTTPException(422, "from and to are required")
        if t <= f:
            raise HTTPException(422, "to must be after from")
        return metrics_series(
            cfg.observability.state_dir.expanduser(), metric, slice_, f, t, _metric_bucket_s(t - f)
        )

    @app.on_event("startup")
    async def startup() -> None:
        from airlie.manager.client import serving

        serving_cm.enter_context(serving(manager))  # engines built anywhere in this process hold through it
        if story_notes is not None:
            story_notes.prime()  # stories as they stand now are history; later events push
            watcher.ensure_running()  # story pushes need the poll with no page connected

        # the HTTP server is up at once; engines already running are adopted, the pinned ones start, idle
        # on-demand ones are reaped
        async def boot() -> None:
            for step in (
                repo_chats.adopt,
                sweep_leftovers,
                manager.adopt,
                manager.start_pinned,
            ):  # one failing must not stop the other
                try:
                    await step()
                except Exception:
                    log.exception("engine manager: %s failed", step.__name__)

        engine_tasks.append(asyncio.ensure_future(boot()))
        engine_tasks.append(asyncio.ensure_future(manager.run(cfg.manager.reap_every_s)))
        if update_store is not None and cfg.update.enabled:
            # the updater's own heartbeat: one check on boot, then on the configured cadence. A
            # failed check is a ledger row, never a crash of the process that is serving.
            from airlie.update.check import run_check
            from airlie.update.ticker import UpdateTicker

            app.state.update_ticker = UpdateTicker(
                lambda: run_check(cfg.update, update_store), cfg.update.check.interval_s
            )
            app.state.update_ticker.start()

    @app.on_event("shutdown")
    async def shutdown() -> None:
        await dispatcher.shutdown()  # in-flight board runs end (their cards Blocked) before the board closes
        for t in engine_tasks:
            t.cancel()
        await asyncio.gather(*engine_tasks, return_exceptions=True)
        engine_tasks.clear()
        try:  # a chat VM's `tart run` is a session of its own and would outlive serve: stopped, disk kept
            await repo_chats.stop_all()
        except Exception:
            log.exception("stopping the chat VMs at shutdown failed")
        await leases.close()  # engines stay running
        await chat_prober.aclose()
        serving_cm.close()
        watcher.stop()
        await client.aclose()
        board.close()
        model_allowlist.close()
        store.close()
        if app.state.update_ticker is not None:
            await app.state.update_ticker.stop()
        if update_store is not None:
            update_store.close()
        if companion is not None:
            companion.close()

    api_prefixes = ("v1", "health", "docs", "redoc", "openapi.json")

    @app.get("/next", include_in_schema=False)
    @app.get("/next/{path:path}", include_in_schema=False)
    async def next_redirect(request: Request, path: str = "") -> RedirectResponse:
        """The app's old home: the same path without the prefix, the query kept."""
        query = request.url.query
        # one leading slash, whatever came after /next ("//host" and "/\\host" would leave the site)
        tail = path.lstrip("/\\")
        return RedirectResponse("/" + tail + (f"?{query}" if query else ""), status_code=308)

    @app.exception_handler(StarletteHTTPException)
    async def web_app(request: Request, exc: StarletteHTTPException) -> Response:
        """The Vue app: a GET that matched no route is a file inside its build (a hashed one under assets/ is
        cached for good) or else index.html, which the app's router reads. It needs no sign-in: every call the
        app makes goes to /v1, which keeps the guard. An exception handler rather than a last route, so routes
        added after this one still win; an unknown API path stays a JSON 404 and `/app/...` (the retired
        app) is gone."""
        path = request.url.path.lstrip("/")
        first = path.split("/", 1)[0]
        no_page = exc.status_code != 404 or request.method not in ("GET", "HEAD") or exc.detail != "Not Found"
        if no_page or first in api_prefixes or first == "app":
            return await http_exception_handler(request, exc)
        index = next_root / "index.html"
        if not index.is_file():
            return JSONResponse({"error": NEXT_NOT_BUILT}, status_code=503)
        try:
            target = (next_root / path).resolve()
            served = target if target.is_relative_to(next_root) and target.is_file() else None
        except (OSError, ValueError):  # a NUL byte, or a name too long for the filesystem: no such file
            served = None
        if served is not None and served != index.resolve():
            cache = IMMUTABLE if served.is_relative_to(next_root / "assets") else "no-cache"
            return FileResponse(served, headers={"Cache-Control": cache})
        if first == "assets" or "." in path.rsplit("/", 1)[-1]:
            # a file that is not there (an old tab's chunk after a deploy, favicon.ico) is a 404, not the page
            return await http_exception_handler(request, exc)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app
