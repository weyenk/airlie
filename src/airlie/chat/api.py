"""The chat routes: `POST /v1/airlie/chat/turn` (one turn as an AI SDK UI message stream) and the thread
routes. The server keeps the conversation (chat.threads), so a turn carries only the new user message: the
client's own message list is read for its last user message and the rest of it is ignored, as is any tool
list it sends. `app.py` builds what a turn needs and wires the router."""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping
from contextlib import aclosing, asynccontextmanager, suppress
from dataclasses import asdict, dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Annotated, Any, Literal

import anyio
import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from airlie.agents.store import AgentStore
from airlie.auth.principal import Principal
from airlie.boxes.protocol import BoxUnavailable
from airlie.chat.confirm import Answered, Approval, Confirmations, answered_note, before_tool, guard
from airlie.chat.engine_probe import EngineOffline
from airlie.chat.hooks import Hooks, TurnContext, TurnRefused
from airlie.chat.kinds import ChatKind, KindUnavailable, registry_for
from airlie.chat.replay import Replay
from airlie.chat.repo_session import NoAccess, RepoSessions, session_branch, valid_repo
from airlie.chat.repo_tools import RepoChat
from airlie.chat.stream import DONE, STREAM_HEADERS, sse
from airlie.chat.studio_stack import SkillLibrary
from airlie.chat.threads import (
    StoredMessage,
    Thread,
    ThreadNotFound,
    ThreadStore,
    ThreadSummary,
    mark_answered,
)
from airlie.chat.tools import TodoList
from airlie.chat.turn import TurnHandle, TurnRequest, answered_calls, run_turn
from airlie.companion.digest import Distiller
from airlie.companion.store import Actor, CompanionStore
from airlie.config import AirlieConfig
from airlie.engine.protocol import Engine
from airlie.engine.types import ContentPart, EngineError
from airlie.manager.client import InProcessHolder
from airlie.manager.core import Manager
from airlie.models.allowed import allowed_ids
from airlie.models.allowlist import ModelAllowlist
from airlie.models.live import LiveModelsError
from airlie.models.resolve import resolve_model
from airlie.serve.bridge.clock import Clock, RealClock
from airlie.serve.uploads import TooManyAttachments, UploadStore
from airlie.skills.library import Skill
from airlie.sources.access import RepoAccess
from airlie.story.publish import PublishError
from airlie.tools.image_gen import GenerateImage, reference_uploads
from airlie.tools.protocol import Tool, ToolContext

if TYPE_CHECKING:
    from airlie.serve.dispatcher import ChatLease

log = logging.getLogger("airlie.chat.api")
MISCONFIGURED = "chat is misconfigured; see the server log or run airlie doctor"
"""What a client is told when chat cannot serve: the reason names server paths, so it goes to the log only."""

STOP_WAIT_S = 30.0
"""The most a Stop waits for the cancelled turn to finish saving."""
EMPTY_CHATS_MAX = 20
"""The most chats with no message yet one person may have: New makes a row (and may start a VM) each time."""
NO_ENGINE = "the chat role has no engine; see the server log or run airlie doctor"
STORED_PART_TYPES = ("text", "airlie_upload")
"""The parts of a user message the server keeps and the model can take; any other part is dropped."""
ChatSlot = Callable[[str], "Awaitable[ChatLease]"]
"""Claims a run slot for a chat turn (the dispatcher's `request_chat_slot`)."""
Attach = Callable[[Principal, list[dict[str, Any]], bool], Awaitable[list[dict[str, Any]]]]
"""Wire messages (`content` lists with `airlie_upload` parts) resolved for the chat model, in order."""


class UIMessage(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str | None = None
    role: str
    parts: list[dict[str, Any]] = Field(default_factory=list)


UPLOAD_URL = re.compile(r"^(?:/v1/airlie/uploads/|https?://[^/?#]+/v1/airlie/uploads/)([0-9a-f]{32})$")
"""The url of an upload as a client gives it back: the AI SDK's `file` part carries the url it was handed."""


def file_part_upload(part: dict[str, Any]) -> dict[str, Any] | None:
    """An AI SDK `file` part naming one of airlie's uploads as the `airlie_upload` part it stands for; None
    for any other url (a remote address or a data URL is not something the server will fetch or trust)."""
    found = UPLOAD_URL.match(str(part.get("url") or ""))
    if found is None:
        return None
    out: dict[str, Any] = {"type": "airlie_upload", "upload": found.group(1)}
    if part.get("filename"):
        out["name"] = str(part["filename"])
    return out


def kept_parts(message: UIMessage) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for p in message.parts:
        if p.get("type") == "file":
            converted = file_part_upload(p)
            if converted is not None:
                out.append(converted)
        elif p.get("type") in STORED_PART_TYPES:
            out.append(p)
    return out


def last_user(messages: list[UIMessage]) -> UIMessage | None:
    """The newest user message, when it has text or an attachment to say."""
    for m in reversed(messages):
        if m.role == "user":
            says = any(p.get("type") == "airlie_upload" or p.get("text") for p in kept_parts(m))
            return m if says else None
    return None


def _owner_name(repo: str) -> str:
    if not valid_repo(repo):
        raise ValueError("repo must be owner/name")
    return repo


def _text_of(parts: list[dict[str, Any]]) -> str:
    """The words of a user message, its text parts joined: what an `@name` is read out of."""
    return "\n".join(str(p.get("text") or "") for p in parts if p.get("type") == "text")


def _a_ref(ref: str) -> str:
    if not ref or ref.startswith("-"):
        raise ValueError("base_ref must be a branch name or a commit")
    return ref


RepoName = Annotated[str, Field(max_length=200), AfterValidator(_owner_name)]
BaseRef = Annotated[str, Field(max_length=200), AfterValidator(_a_ref)]


class TurnBody(BaseModel):
    """The AI SDK's request body plus `kind`, `skill` and, for a repository chat, `repo` (owner/name, named
    when the chat is first opened), `base_ref` (a branch or commit; default main) and `approvals` (the
    person's answers to the permission requests the stream carried); `model` changes the chat's pick before
    the turn runs, as PATCH does; unknown fields (a `tools` list among them) are ignored."""

    model_config = ConfigDict(extra="ignore")
    id: str = Field(min_length=1, max_length=128)
    kind: ChatKind
    messages: list[UIMessage]
    skill: str | None = None
    repo: RepoName | None = None
    base_ref: BaseRef | None = None
    approvals: list[Approval] = Field(default_factory=list, max_length=50)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    private: bool | None = None
    """Omitted: leave the thread's mark as it is. `false` marks a shared room — a Telegram group, a
    business conversation, a bot-to-bot room: recall does not read the person's memory into a room
    where other people hear the answer. `true`: one person's private space."""

    @property
    def resumes(self) -> bool:
        """The turn carries the person's answers and no new message of theirs (the AI SDK resends the
        thread's last message, the assistant's, or nothing): it resumes on the answers alone."""
        return bool(self.approvals) and (not self.messages or self.messages[-1].role != "user")

    @model_validator(mode="after")
    def _a_user_message(self) -> TurnBody:
        if self.resumes:
            return self
        newest = last_user(self.messages)
        if newest is None:
            raise ValueError("messages needs a user message with text or an attachment, or approvals")
        for p in newest.parts:
            if p.get("type") == "file" and file_part_upload(p) is None:
                raise ValueError("a file part must be one of airlie's uploads (/v1/airlie/uploads/<id>)")
        return self


class ConvertBody(BaseModel):
    """`POST .../convert`: the person's answer to an `offer_repository` prompt."""

    model_config = ConfigDict(extra="forbid")
    offer_id: str = Field(min_length=1, max_length=128)
    repo: RepoName | None = None
    base_ref: BaseRef | None = None
    decline: bool = False


class NewThread(BaseModel):
    """`POST /v1/airlie/chat/threads`: a chat made before its first message, so the panel lists it at once. A
    repository chat names its repository and, optionally, the branch or commit its session starts from."""

    model_config = ConfigDict(extra="forbid")
    kind: ChatKind
    repo: RepoName | None = None
    base_ref: BaseRef | None = None
    backend: str | None = Field(default=None, max_length=80)
    """Where a repository chat runs: tart, local, docker, or a Mac this person paired."""
    working_mode: Literal["worktree", "live"] | None = None
    """On a Mac, a separate worktree or the live checkout. Required when the location is a Mac."""

    @model_validator(mode="after")
    def _repo_for_its_kind(self) -> NewThread:
        if self.kind == "repository" and self.repo is None:
            raise ValueError("a repository chat names its repository: repo is owner/name")
        if self.kind == "plain" and (
            self.repo is not None
            or self.base_ref is not None
            or self.backend is not None
            or self.working_mode is not None
        ):
            raise ValueError("a plain chat has no repository")
        return self


def _said(text: str) -> str:
    if not text.strip():
        raise ValueError("the story request is empty")
    return text


def _workflow_name(value: str | None) -> str | None:
    """A workflow name as the card's `workflow:<name>` label holds it: blank is none (no label), and a name
    with whitespace in it could not be one."""
    name = (value or "").strip()
    if any(c.isspace() for c in name):
        raise ValueError("a workflow name has no spaces")
    return name or None


class StartStory(BaseModel):
    """`POST .../stories/{story}/start`: the story card's request as the person edited it, the repository it
    is for (owner/name, or the path of a checkout) and, when one was chosen, the workflow the card runs (its
    `workflow:<name>` label; blank or left out: no label)."""

    model_config = ConfigDict(extra="forbid")
    text: Annotated[str, Field(max_length=20_000), AfterValidator(_said)]
    repo: str = Field(min_length=1, max_length=500)
    workflow: Annotated[str | None, Field(max_length=200), AfterValidator(_workflow_name)] = None


class ChatSettings(BaseModel):
    """`PATCH /v1/airlie/chat/threads/{id}`: the model a chat runs with."""

    model_config = ConfigDict(extra="forbid")
    model: str | None = Field(default=None, min_length=1, max_length=200)
    worktree_pinned: bool | None = None
    pinned: bool | None = None

    @model_validator(mode="after")
    def _changes_something(self) -> ChatSettings:
        if self.model is None and self.worktree_pinned is None and self.pinned is None:
            raise ValueError("a settings change names a model, a worktree pin or a chat pin")
        return self


StartStoryJob = Callable[[str, str, str | None], Awaitable[dict[str, Any]]]
"""Start a story from a written request on a repository, with the workflow its card is to run (None: no
`workflow:` label): `{job_id, kind}`, or an HTTPException saying why not (serve's
`POST /v1/airlie/stories`)."""


def branch_of(thread_id: str, kind: ChatKind) -> str | None:
    return session_branch(thread_id) if kind == "repository" else None


def summary_json(t: ThreadSummary, running: bool) -> dict[str, Any]:
    """A thread in the list; `running` says a turn is in flight (a client that lost its stream waits for the
    chat hint at the turn's end, then reads the saved reply)."""
    return {**asdict(t), "branch": branch_of(t.id, t.kind), "running": running}


def content_parts(resolved: list[dict[str, Any]]) -> tuple[ContentPart, ...]:
    out: list[ContentPart] = []
    for p in resolved:
        if p.get("type") == "text":
            out.append(ContentPart("text", text=str(p.get("text") or "")))
        elif p.get("type") == "image_url":
            out.append(ContentPart("image_url", url=str((p.get("image_url") or {}).get("url") or "")))
    return tuple(out)


async def attachment_parts(
    attach: Attach, principal: Principal, thread: Thread, new: StoredMessage | None, vision: bool
) -> dict[str, tuple[ContentPart, ...]]:
    """What the model gets for each user message that carries attachments, the thread's and the new one,
    resolved together so the history caps (the newest pictures go as pixels) hold as in the old route."""
    added = (new,) if new is not None else ()
    users = [m for m in (*thread.messages, *added) if m.role == "user"]
    if not any(p.get("type") == "airlie_upload" for m in users for p in m.parts):
        return {}
    wire = [{"role": "user", "content": list(m.parts)} for m in users]
    resolved = await attach(principal, wire, vision)
    return {m.id: content_parts(r["content"]) for m, r in zip(users, resolved, strict=True)}


def error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


@dataclass
class Running:
    """One turn in flight: the handle that stops it, an event set once the turn's cleanup has run, and the
    chunks it has sent."""

    handle: TurnHandle = field(default_factory=TurnHandle)
    done: asyncio.Event = field(default_factory=asyncio.Event)
    replay: Replay = field(default_factory=Replay)
    """Every chunk of this turn, from its first, so a client that comes back (a reload, another tab) can read
    the reply where it left off; `Busy.release` closes it when the thread is free again."""


class Busy:
    """The threads with a turn in flight, in memory (a restart starts empty). The check and the add have no
    await between them, so on the event loop they are one step."""

    def __init__(self) -> None:
        self._turns: dict[str, Running] = {}
        self._closing = False

    def take(self, thread_id: str) -> Running | None:
        if thread_id in self._turns:
            return None
        self._turns[thread_id] = running = Running()
        if self._closing:  # accepted while the server goes down: it ends as stopped, having saved its message
            running.handle.stop()
        return running

    def __contains__(self, thread_id: str) -> bool:
        return thread_id in self._turns

    def get(self, thread_id: str) -> Running | None:
        return self._turns.get(thread_id)

    def stop_all(self) -> None:
        """Stop every turn in flight (the server is going down): each saves its partial reply as interrupted
        and frees its thread, so a hung engine cannot hold the shutdown. A turn taken after this is stopped
        as it is taken."""
        self._closing = True
        for turn in list(self._turns.values()):
            turn.handle.stop()

    def release(self, thread_id: str) -> None:
        turn = self._turns.pop(thread_id, None)
        if turn is not None:
            turn.replay.close()  # whoever is reading along gets what was said, and then the end
            turn.done.set()


class TurnStream(StreamingResponse):
    """The turn's response. A client that goes away takes neither its message nor the reply along, whenever it
    goes: before the body started (while the engine was probed, or as the headers went out) the turn runs
    unread; while a chunk was being sent, the body is closed here and waits for its turn to end. `cleanup`
    runs however the response ends; a body that started runs it itself once the turn is over."""

    def __init__(
        self,
        content: AsyncGenerator[str, None],
        cleanup: Callable[[], Awaitable[None]],
        started: list[bool],
        handle: TurnHandle,
        **kw: Any,
    ) -> None:
        super().__init__(content, **kw)
        self._content = content
        self._cleanup = cleanup
        self._started = started
        self._handle = handle

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                try:
                    if not self._started[0]:
                        self._handle.unread = True
                        async for _ in self._content:
                            pass
                    await self._content.aclose()
                finally:
                    await self._cleanup()


def chat_router(
    cfg: AirlieConfig,
    *,
    threads: ThreadStore,
    library: SkillLibrary | None,
    hooks: Hooks,
    web: Mapping[str, Tool],
    chat_skills: Mapping[str, Skill] | None = None,
    library_error: str | None = None,
    manager: Manager,
    attach: Attach,
    uploads: UploadStore | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    clock: Clock | None = None,
    busy: Busy | None = None,
    repo_sessions: RepoSessions | None = None,
    confirmations: Confirmations | None = None,
    publish: Callable[[str, str | None], None] = lambda topic, key: None,
    access: RepoAccess | None = None,
    background: set[asyncio.Task[None]] | None = None,
    start_story: StartStoryJob | None = None,
    allowlist: ModelAllowlist | None = None,
    live_ids: Callable[[], Awaitable[list[str]]] | None = None,
    chat_slot: ChatSlot | None = None,
    engine_probe: Callable[[str], Awaitable[None]] | None = None,
    agents: AgentStore | None = None,
    devices: Callable[[str], list[dict[str, Any]]] | None = None,
    device_online: Callable[[str], bool] | None = None,
    device_repos: Callable[[str], list[dict[str, str]]] | None = None,
    companion: CompanionStore | None = None,
) -> APIRouter:
    """`publish` is the live feed's: each change to a thread (made, a turn's end, an answer, deleted) sends
    the `chat` hint with no key (the feed reaches every signed-in client: it names no one's chat; each
    refetches its own). `access` is the server-side rule for repository chats: making one, each turn and the
    pre-warm ask it (a person's own repositories, nothing else: 403); without one every repository is
    allowed and none is pre-warmed. `background` keeps those starts (serve's shutdown and tests wait on
    them). `start_story` starts a story card's story on the board. A chat's model is one of the engine's
    live model ids (`live_ids`; the catalog's names when it cannot be asked) that `allowlist` has not
    switched off. `chat_slot`, when given, is what a turn awaits (with its thread's id) for one of the
    system's run slots before it replies: it may pause a board run to make room or wait for one, and the
    slot is released when the turn ends."""
    router = APIRouter()
    background = background if background is not None else set()
    prewarmed: dict[str, list[str]] = {}  # per person: the chats whose VM was started before a message
    prewarms: dict[str, asyncio.Task[None]] = {}  # by chat: its pre-warm while it runs (a delete stops it)
    starting: set[tuple[str, str]] = set()  # (chat, story card) while its story starts: one start per card
    busy = busy if busy is not None else Busy()
    clock = clock or RealClock()
    confirmations = confirmations if confirmations is not None else Confirmations(cfg)
    hooks.on("before_tool", before_tool(confirmations))
    # Off unless a probe is given: a turn refuses with 502 rather than open a stream a dead engine can only
    # answer with silence.
    probe = engine_probe
    # The digest rides the turn's end (decision 2): a background pass over a plain thread's undigested
    # messages, on the set serve's shutdown waits for. Off without an open companion store or the
    # distiller role: there is then nothing to distill into.
    digest: Distiller | None = None
    if companion is not None and "distiller" in cfg.roles:
        digest = Distiller(companion, cfg, transport=transport)

    async def drop_empty(thread: Thread, principal: Principal) -> None:
        """A thread this request opened and could not start leaves no empty row (nor VM) behind."""
        if thread.messages:
            return
        try:
            await threads.remove(thread.id, principal.user_id)
        except Exception:
            log.exception("removing the empty thread %s failed", thread.id)

    async def allowed_models() -> list[str]:
        """The model ids a chat may pick now: the engine's live ones (the catalog's when it cannot be
        asked) without the ones switched off."""
        live: list[str] = []
        if live_ids is not None:
            try:
                live = await live_ids()
            except (LiveModelsError, httpx.HTTPError) as e:
                log.warning("chat options: engine model list unavailable: %s", e)
        live = live or list(cfg.models)
        return live if allowlist is None else allowed_ids(allowlist, live)

    async def refuse_settings(model: str | None) -> str | JSONResponse:
        """The exact allowed id a named pick resolves to (case-tolerant: a pick stored as `uncensored`
        runs on an engine that serves `Uncensored`), or the 400 for one not allowed now. A turn that
        names no pick and a PATCH that changes none get ""."""
        if model is None:
            return ""
        allowed = await allowed_models()
        resolved = resolve_model(model, allowed)
        if resolved is None:
            return error(
                f"model '{model}' is not allowed in airlie; the models are {', '.join(allowed)}", 400
            )
        return resolved

    def engine_of(model: str, default: str) -> str:
        """The engine that serves `model`; `default` (the chat role's) for a live id the catalog does not
        list."""
        try:
            return cfg.engine_for_model(model)
        except KeyError:
            return default

    async def seed() -> str:
        """The model of a new chat: the chat role's, unless that is switched off (then the first allowed one).
        The engine is asked only in that case, so making a chat costs no request."""
        default = cfg.roles["chat"].model if "chat" in cfg.roles else ""
        if allowlist is None or allowlist.is_allowed(default):
            return default
        allowed = await allowed_models()
        return allowed[0] if allowed else default

    def thread_json(t: Thread) -> dict[str, Any]:
        return {
            "id": t.id,
            "title": t.title,
            "kind": t.kind,
            "repo": t.repo,
            "base_ref": t.base_ref,
            "branch": branch_of(t.id, t.kind),
            "model": t.model,
            "backend": t.backend,
            "worktree_pinned": t.worktree_pinned,
            "pinned": t.pinned,
            "working_mode": t.working_mode,
            "running": t.id in busy,
            "created": t.created,
            "updated": t.updated,
            "todos": t.todos,
            "messages": [shown_message(t.id, m) for m in t.messages],
        }

    def principal_of(request: Request) -> Principal | None:
        return getattr(request.state, "principal", None)

    async def denial(user_id: str, repo: str | None) -> JSONResponse | None:
        """The 403 for a repository the person may not use. The rule is `access` (never a listing); a
        source's own reason (GitHub ended airlie's access) is the answer when it has one."""
        on_mac = repo is not None and repo.startswith("local/")
        if on_mac and devices is not None and device_repos is not None:
            for row in devices(user_id):
                if any(item.get("name") == repo for item in device_repos(row["id"])):
                    return None
            # Not on a Mac: a pinned extra checkout is still decided by `access` below.
        if access is None or repo is None or await access.access(user_id, repo) is not None:
            return None
        found = await access.view(user_id)
        if not found.sources:
            return error(f"{repo} is not a repository airlie knows", 403)
        why = next((v.error for v in found.sources if v.error), None)
        return error(
            f"you have no access to {repo}: {why or 'connect GitHub, or ask for access to it on GitHub'}", 403
        )

    @router.post("/v1/airlie/chat/turn")
    async def chat_turn(body: TurnBody, request: Request) -> Any:
        principal = principal_of(request)
        if principal is None:
            return error("not signed in", 401)
        if "chat" not in cfg.roles:
            return error("the chat role is not configured", 503)
        if library_error is not None:
            return error(MISCONFIGURED, 503)  # the reason (it names a server path) is in the startup log
        try:
            engine_name = cfg.engine_for_role("chat")
        except Exception as e:  # no engine serves the chat role's model
            log.error("the chat role has no engine: %s", e)
            return error(NO_ENGINE, 503)
        if body.resumes and not threads.exists(body.id):  # an answer is for a chat that asked
            return error("no such thread", 404)
        refused_pick = await refuse_settings(body.model)  # before a thread is made for it
        if isinstance(refused_pick, JSONResponse):
            return refused_pick
        if body.kind == "repository":
            if repo_sessions is None:
                return error("repository chats are not configured on this server", 503)
            if body.repo is None and not threads.exists(body.id):
                return error("a repository chat names its repository: repo is owner/name", 422)
        fresh = not threads.exists(body.id)  # a thread this request makes leaves no empty row if refused
        model = await seed() if fresh else None
        try:
            thread = threads.open(
                body.id,
                principal.user_id,
                body.kind,
                repo=body.repo,
                base_ref=body.base_ref,
                model=model,
            )
        except ThreadNotFound:
            return error("no such thread", 404)
        if body.private is not None:
            # The adapter restates the chat's kind every turn, so a thread opened before the flag
            # existed corrects itself here: shared rooms stop offering recall on their next message.
            threads.set_private(thread.id, thread.owner, body.private)
            thread.private = body.private
        if thread.kind == "repository":
            refused = await denial(principal.user_id, thread.repo)
            if refused is not None:  # access lost since: the chat stays listed, its turn does not run
                if fresh:
                    await drop_empty(thread, principal)
                return refused
        turn = busy.take(thread.id)
        if turn is None:
            return error("this thread has a turn running; wait for it to finish", 409)
        if body.model is not None:  # the turn's own pick becomes the chat's, at its resolved exact id
            threads.set_settings(thread.id, model=refused_pick)
            thread.model = refused_pick or thread.model
        answered = confirmations.approve(thread.id, body.approvals)  # the person's own, never the model's
        engines: list[Engine] = []
        released = False
        started = [False]
        used = [False]  # the turn reached its answers (it holds the VM and the engine)

        async def cleanup() -> None:
            """Free the thread and the engine client, once: the body or the response, whichever ends first."""
            nonlocal released
            if released:
                return
            released = True
            if not used[0]:  # the turn ended before it used its answers: they still wait for it
                confirmations.reopen(thread.id, answered)
            confirmations.end_turn(thread.id)  # a yes lasts as long as the turn it came with
            if digest is not None and thread.kind == "plain":
                # The in-memory thread is the request's opening view: the turn persisted its
                # messages as it streamed, so the digest reads what was actually saved. A refused
                # or interrupted turn leaves no assistant reply and distills nothing. The pass
                # never raises (module docstring), so the task needs no error handling here.
                try:
                    saved = threads.get(thread.id, thread.owner)
                except ThreadNotFound:
                    saved = None
                if saved is not None and saved.messages and saved.messages[-1].role == "assistant":
                    active = digest  # narrowed to Distiller: the closure keeps the type, not the check

                    async def distill() -> None:  # the written count is for tests; the turn needs no report
                        await active.digest_thread(thread.owner, saved)

                    task = asyncio.create_task(distill())
                    background.add(task)
                    # The loop calls the callback WITH the task — passing discard directly is the
                    # pattern the prewarm tasks use; pre-binding the task made the callback call
                    # discard(task, task) and threw on every finished pass (caught in prod logs).
                    task.add_done_callback(background.discard)
            try:
                for engine in engines:
                    await engine.stop()
            finally:
                busy.release(thread.id)
                publish("chat", None)

        if body.resumes and not answered:  # answered already (another device, a second tap), or not ours
            await cleanup()
            return error("no permission request of this chat waits for that answer", 409)
        try:
            response = await start_turn(
                body, principal, thread, engine_name, engines, cleanup, turn, answered, started, used
            )
        except BaseException:
            if fresh:
                await drop_empty(thread, principal)  # a failed start leaves no empty row behind either
            await cleanup()
            raise
        if not isinstance(response, TurnStream):  # refused: nothing streams
            if fresh:
                await drop_empty(thread, principal)  # a thread this request opened leaves no empty row behind
            await cleanup()
        return response

    async def start_turn(
        body: TurnBody,
        principal: Principal,
        thread: Thread,
        engine_name: str,
        engines: list[Engine],
        cleanup: Callable[[], Awaitable[None]],
        turn: Running,
        answered: list[Answered],
        started: list[bool],
        used: list[bool],
    ) -> Response:
        addressed: list[str] = []  # the agents the message @names, read once its parts are known
        model = thread.model or cfg.roles["chat"].model
        if allowlist is not None and not allowlist.is_allowed(model):
            # a saved pick switched off since keeps its id (until another is picked), not its turns; the
            # allowlist alone says so, so a turn costs the engine no model-list request
            return error(f"model '{model}' is not allowed in airlie", 400)
        engine_name = engine_of(model, engine_name)
        # Prove that engine answers before taking any of the turn's state (thread, run slot, busy turn, VM).
        # Once the stream is open a dead engine has nothing left to say it with: the person keeps a spinner,
        # and the server log gets nothing pointing at the engine. That is how this shipped unnoticed.
        if probe is not None:
            try:
                await probe(cfg.engines[engine_name].base_url)
            except EngineOffline as e:
                log.error("chat turn refused: %s", e)
                return error(str(e), 502)
        stored: StoredMessage | None = None
        retries: str | None = None
        parts: list[dict[str, Any]] = []
        message = None if body.resumes else last_user(body.messages)
        if message is not None:
            parts = kept_parts(message)
            newest = next((m for m in reversed(thread.messages) if m.role == "user"), None)
            if message.id and newest is not None and message.id == newest.id:  # Retry: answer it again
                retries = newest.id
                parts = list(newest.parts)  # what is retried is the saved message, not the client's copy
                cut = thread.messages.index(newest) + 1
                replaced = thread.messages[cut:]
                thread.messages = thread.messages[:cut]  # the model does not see the reply it replaces
                asked = [
                    str(p.get("id")) for m in replaced for p in m.parts if p.get("type") == "data-approval"
                ]
                confirmations.drop(thread.id, asked)  # the replaced reply's prompts cannot be answered
            else:
                taken = {m.id for m in thread.messages}  # keep ids unique
                mid = message.id if message.id and message.id not in taken else f"msg-{uuid.uuid4().hex}"
                stored = StoredMessage(mid, "user", parts, clock.wall())
        last = thread.messages[-1] if thread.messages else None
        resumes = last.id if body.resumes and last is not None and last.role == "assistant" else None
        # The person's own stored agents join the configured roles as addressable names, so @name reaches
        # either; the menu offers both and the prompt's roster names both.
        stored_names = agents.names(thread.owner) if agents is not None else []
        addressed = [m.name for m in cfg.mentions(_text_of(parts), stored_names)]
        confirmations.bind(
            thread.id,
            thread.owner,
            thread.backend or "",
            thread.repo or "",
        )
        ctx = TurnContext(
            thread.id,
            thread.owner,
            thread.kind,
            principal,
            attachments=sum(p.get("type") == "airlie_upload" for p in parts),
            skill=body.skill,
            addressed=tuple(addressed),
            stored=tuple(stored_names),
        )
        try:
            await hooks.run("session_start", ctx)
            await hooks.run("before_turn", ctx)
        except TurnRefused as e:
            return error(e.message, e.status)
        if not ctx.system_prompt:  # never run a turn without its instructions
            reason = ctx.prompt_error or "the system prompt is empty"
            log.error("chat is misconfigured, this turn answers 503: %s", reason)
            return error(MISCONFIGURED, 503)
        todos = TodoList.load(thread.todos)
        chat: RepoChat | None = None
        if thread.kind == "repository":
            assert repo_sessions is not None  # checked at the top of the route
            try:
                chat = await repo_sessions.open(thread)
            except BoxUnavailable as e:
                return error(str(e), 409)
            except NoAccess as e:  # lost between the check above and the open
                return error(str(e), 403)
            except (EngineError, PublishError) as e:  # the repository or its recipe cannot be read
                return error(str(e), 422)
            tool_ctx = repo_sessions.tool_context(chat)
        else:
            tool_ctx = ToolContext(
                cfg.observability.state_dir.expanduser(),
                cfg.tools.shell_timeout_s,
                cfg.tools.output_cap_chars,
                role="chat",
            )
        try:
            # The person's stored agents join the task tool's roster: each is addressable by @name and the
            # chat model may route a question to it. Only the ones this message addressed are offered, so an
            # ordinary turn's tool list is unchanged.
            from airlie.chat.task_tool import AgentDef

            agent_defs = [
                AgentDef(a.name, a.description, a.instructions, a.role, a.model)
                for a in (agents.all(thread.owner) if agents is not None else [])
                if a.name in addressed
            ]
            registry = registry_for(
                thread.kind,
                cfg,
                library=library,
                todos=todos,
                ctx=tool_ctx,
                web=web,
                skills_extra=chat_skills,
                repo=chat,
                task_engine_for=lambda role, model=None: (  # the turn's engine, or one on the agent's model
                    engine if model is None else _http_engine(cfg, engine_name, model, transport=transport)
                ),
                models_for=allowed_models,
                addressed=addressed,
                agents=agent_defs,
            )
        except KindUnavailable as e:
            return error(str(e), 400)
        if uploads is not None:
            # The gen tool rides the kind's tool list, and only when a server is configured: a deployment
            # without one never sees the name.
            listed = cfg.chat.kinds.plain.tools if thread.kind == "plain" else cfg.chat.kinds.repository.tools
            if "generate_image" in listed:
                # The pictures this conversation already carries are what `image` may name: the model
                # sees them as pixels, never as ids, so the ids ride in the tool's description.
                references = reference_uploads(
                    [list(m.parts) for m in thread.messages] + [parts], uploads, str(principal.user_id)
                )
                image = GenerateImage(
                    cfg, uploads, str(principal.user_id), references=references, transport=transport
                )
                if image.usable:
                    registry.add(image)
        if companion is not None:
            # The companion's memory tools ride the kind's tool list too: a chat offers them only
            # when listed and a companion store is open. The Actor is the principal's — the tools
            # take no owner argument (F3), so the model cannot name another person's owner.
            listed_mem = (
                cfg.chat.kinds.plain.tools if thread.kind == "plain" else cfg.chat.kinds.repository.tools
            )
            if "recall" in listed_mem or "remember" in listed_mem:
                from airlie.companion.embeddings import Embedder
                from airlie.companion.tools import Recall, Remember

                embedder = Embedder(cfg.companion.embeddings, transport=transport)
                actor = Actor(str(principal.user_id))
                # Recall reads a person's private memory; a shared room is where it must not be
                # heard. Remember stays on everywhere: it only writes the actor's own memory.
                if thread.private and "recall" in listed_mem:
                    registry.add(Recall(companion, embedder, actor))
                if "remember" in listed_mem:
                    registry.add(Remember(companion, embedder, actor))
        guard(registry, confirmations, thread.id, thread.kind)  # a listed tool cannot run without a yes
        around: Callable[[], Any] | None = None
        if chat is not None and repo_sessions is not None:  # the VM is held for the turn, inside the stream
            around = partial(repo_sessions.turn, chat, f"chat:{thread.id}")  # (a boot failure is a chunk)
        try:
            user_parts = await attachment_parts(attach, principal, thread, stored, cfg.roles["chat"].vision)
        except TooManyAttachments as e:
            return error(str(e), 400)
        from airlie.cli import _http_engine  # imported here: the cli imports serve

        engine = _http_engine(cfg, engine_name, model, transport=transport)
        engines.append(engine)
        await engine.start()
        if uploads is not None and cfg.workflows:
            # The workflow tool rides the kind's tool list too: a chat offers it only when listed and the
            # deployment has workflows to run. It runs a named workflow with the person's own uploads.
            listed_wf = (
                cfg.chat.kinds.plain.tools if thread.kind == "plain" else cfg.chat.kinds.repository.tools
            )
            if "run_workflow" in listed_wf:
                from airlie.chat.workflow_tool import RunWorkflow

                wf = RunWorkflow(
                    cfg, uploads, str(principal.user_id), engine, cfg.observability.state_dir.expanduser()
                )
                if wf.usable:
                    registry.add(wf)
        answers = {a.id: a.approved for a in answered}
        calls = answered_calls(thread, answers) if body.resumes else {}
        skill = (chat_skills or {}).get(body.skill) if body.skill else None
        noted = [a for a in answered if a.id not in calls]  # no call to run: the model is told instead

        def use_answers() -> None:
            """The turn holds the VM and the engine and is about to use its answers: they are spent from
            here, and a reload or another device shows them answered."""
            used[0] = True
            if answers:
                threads.answer(thread.id, answers)
                for m in thread.messages:
                    mark_answered(m.parts, answers)
                publish("chat", None)

        @asynccontextmanager
        async def run_slot() -> AsyncIterator[None]:
            assert chat_slot is not None
            async with await chat_slot(thread.id):  # may pause a board run, or wait for a slot
                yield

        async def stream() -> AsyncGenerator[str, None]:
            started[0] = True
            try:
                said = run_turn(
                    TurnRequest(
                        thread,
                        stored,
                        ctx,
                        user_parts,
                        resumes=resumes,
                        retries=retries,
                        note=answered_note(noted) if body.resumes and noted else None,
                        answered_calls=calls,
                        answers=answers,
                        on_answers=use_answers,
                        action=skill.action if skill is not None else "",
                        skill=body.skill or "",
                    ),
                    engine=engine,
                    engine_name=engine_name,
                    holder=InProcessHolder(manager),
                    registry=registry,
                    todos=todos,
                    store=threads,
                    hooks=hooks,
                    role=cfg.roles["chat"],  # sampling, thinking, vision: the chat role's; tools: the kind's
                    role_name="chat",
                    max_steps=max(cfg.chat.max_steps, 160) if body.skill == "review" else cfg.chat.max_steps,
                    clock=clock,
                    status=manager.status,
                    handle=turn.handle,
                    replay=turn.replay,
                    slot=run_slot if chat_slot is not None else None,
                    around=around,
                    around_status=chat.vm_name if chat is not None else None,
                )
                async with aclosing(said):  # closed with this body: the cleanup below comes after the turn
                    async for chunk in said:
                        yield chunk
            except Exception as e:  # after the first byte a failure is a chunk, not a status
                log.exception("chat turn %s failed", thread.id)
                for chunk in (sse({"type": "error", "errorText": f"{type(e).__name__}: {e}"}), DONE):
                    turn.replay.append(chunk)
                    yield chunk
            finally:
                with anyio.CancelScope(
                    shield=True
                ):  # also when the response was cancelled as the client left
                    await cleanup()

        return TurnStream(
            stream(), cleanup, started, turn.handle, media_type="text/event-stream", headers=STREAM_HEADERS
        )

    async def may_prewarm(owner: str, thread_id: str, repo: str) -> bool:
        """A repository the person may pin, and fewer than `boxes.prewarm_max_per_person` of their chats
        whose VM was started early and that have had no message yet. The slot is taken before the await
        (the check and the take have no await between them), and given back when the repository is not one
        airlie knows: concurrent requests cannot all pass the count."""
        if repo_sessions is None or access is None:
            return False
        unused = [
            i
            for i in prewarmed.get(owner, [])
            if threads.exists(i) and not threads.get(i, owner).messages and i not in busy
        ]
        if len(unused) >= cfg.boxes.prewarm_max_per_person:
            prewarmed[owner] = unused
            return False
        prewarmed[owner] = [*unused, thread_id]
        try:
            allowed = await access.access(owner, repo) is not None
        except Exception:
            log.warning("could not check who may use %s before pre-warming it", repo, exc_info=True)
            allowed = False
        if allowed:
            return True
        prewarmed[owner] = [i for i in prewarmed.get(owner, []) if i != thread_id]
        return False

    def forget_prewarm(thread_id: str, task: asyncio.Task[None]) -> None:
        if prewarms.get(thread_id) is task:
            del prewarms[thread_id]

    async def prewarm(thread: Thread) -> None:
        """Open the session and start its VM (the code goes in too), then let go: the first turn finds it
        ready, or waits for it. A failure is only logged: the first turn meets it again and says why."""
        assert repo_sessions is not None
        try:
            chat = await repo_sessions.open(thread)
            async with repo_sessions.turn(chat, f"prewarm:{thread.id}"):
                pass
        except Exception:
            log.warning("pre-warming the VM of chat %s failed", thread.id, exc_info=True)
            mine = prewarmed.get(thread.owner, [])  # its slot goes back at once: nothing runs for it
            prewarmed[thread.owner] = [i for i in mine if i != thread.id]

    @router.get("/v1/airlie/chat/approvals")
    async def chat_approvals(request: Request) -> Any:
        """Pending one-time approvals for this person, each bound to its chat, Mac, repository and command."""
        principal = principal_of(request)
        if principal is None:
            return error("not signed in", 401)
        return confirmations.pending(principal.user_id)

    @router.get("/v1/airlie/chat/locations")
    async def chat_locations(request: Request) -> Any:
        """Where a repository chat may run for this person: id, name, type, status and why not."""
        principal = principal_of(request)
        if principal is None:
            return error("not signed in", 401)
        names = {
            "tart": "airlie",
            "docker": "airlie",
            "local": "This computer",
        }
        allowed = cfg.boxes.allowed_backends()
        locations: list[dict[str, Any]] = [
            {
                "id": backend,
                "name": names[backend],
                "type": backend,
                "status": "available",
                "reason": None,
            }
            for backend in ("tart", "docker", "local")
            if backend in allowed
        ]
        if devices is not None and principal.user_id:
            for row in devices(principal.user_id):
                online = bool(device_online and device_online(row["id"]))
                locations.append(
                    {
                        "id": row["id"],
                        "name": row["name"],
                        "type": "mac",
                        "status": "online" if online else "offline",
                        "reason": None if online else "This device is not connected",
                        "repos": [] if device_repos is None else device_repos(row["id"]),
                    }
                )
        return {"default": cfg.boxes.backend, "locations": locations}

    @router.get("/v1/airlie/chat/repos/{owner}/{name}/branches")
    async def chat_branches(owner: str, name: str, request: Request) -> Any:
        """The branches of a repository this person may use, and the default a new chat starts on."""
        principal = principal_of(request)
        if principal is None:
            return error("not signed in", 401)
        repo = f"{owner}/{name}"
        refused = await denial(principal.user_id, repo)
        if refused is not None:
            return refused
        if repo_sessions is None:
            return error("repository chats are not configured on this server", 503)
        try:
            branches, default = await repo_sessions.branches(principal.user_id, repo)
        except NoAccess as e:
            return error(str(e), 403)
        except Exception as e:
            return error(str(e), 502)
        return {"branches": branches, "default": default}

    @router.get("/v1/airlie/chat/threads")
    async def list_threads(request: Request, kind: ChatKind | None = None) -> Any:
        principal = principal_of(request)
        if principal is None:
            return error("not signed in", 401)
        return [summary_json(t, t.id in busy) for t in threads.list(principal.user_id, kind)]

    @router.post("/v1/airlie/chat/threads", status_code=201)
    async def create_thread(body: NewThread, request: Request) -> Any:
        """A new chat, empty, with an id the server chose; its first turn names it. A repository chat's VM
        starts here in the background when `may_prewarm` allows it; otherwise its first turn starts it, and
        the stream shows the VM's status while it does."""
        principal = principal_of(request)
        if principal is None:
            return error("not signed in", 401)
        if body.kind == "repository" and repo_sessions is None:
            return error("repository chats are not configured on this server", 503)
        if body.kind == "repository":
            refused = await denial(principal.user_id, body.repo)
            if refused is not None:
                return refused
            mine = {row["id"] for row in devices(principal.user_id)} if devices is not None else set()
            if body.backend is not None and body.backend not in cfg.boxes.allowed_backends():
                if body.backend not in mine:
                    return error("that location is not available to you", 403)
                if body.working_mode not in ("worktree", "live"):
                    return error("choose a worktree or the live checkout", 422)
            elif body.working_mode is not None:
                return error("a worktree or live checkout is only for a Mac", 422)
        if threads.count_empty(principal.user_id) >= EMPTY_CHATS_MAX:
            return error(f"you have {EMPTY_CHATS_MAX} chats with no message yet; use one or delete some", 429)
        model = await seed()
        t = threads.create(
            principal.user_id,
            body.kind,
            repo=body.repo,
            base_ref=body.base_ref,
            model=model,
            backend=body.backend,
            working_mode=body.working_mode,
        )
        publish("chat", None)
        on_mac = (t.backend or "").startswith("dev-")
        if t.repo is not None and not on_mac and await may_prewarm(principal.user_id, t.id, t.repo):
            task = asyncio.create_task(prewarm(t))
            background.add(task)
            prewarms[t.id] = task
            task.add_done_callback(background.discard)
            task.add_done_callback(partial(forget_prewarm, t.id))
        made = ThreadSummary(
            t.id,
            t.title,
            t.kind,
            t.updated,
            t.created,
            t.repo,
            t.base_ref,
            t.model,
            t.backend,
            t.worktree_pinned,
            t.pinned,
            t.working_mode,
        )
        return JSONResponse(summary_json(made, False), status_code=201)

    def shown_message(thread_id: str, message: StoredMessage) -> dict[str, Any]:
        """A stored message as GET gives it: a prompt nobody answered that the server no longer waits on
        (serve restarted, or the turn it came with is over) reads `data.expired`, so no client offers
        Approve and Deny that the turn route would refuse with 409."""
        out = asdict(message)
        out["parts"] = [
            {**p, "data": {**p["data"], "expired": True}}
            if p.get("type") == "data-approval"
            and "answer" not in (p.get("data") or {})
            and not confirmations.waiting(thread_id, str(p.get("id")))
            else p
            for p in out["parts"]
        ]
        return out

    @router.get("/v1/airlie/chat/threads/{thread_id}")
    async def get_thread(thread_id: str, request: Request) -> Any:
        principal = principal_of(request)
        if principal is None:
            return error("not signed in", 401)
        try:
            t = threads.get(thread_id, principal.user_id)
        except ThreadNotFound:
            return error("no such thread", 404)
        return thread_json(t)

    @router.post("/v1/airlie/chat/threads/{thread_id}/convert")
    async def convert_thread(thread_id: str, body: ConvertBody, request: Request) -> Any:
        """Answer a conversion offer. A yes turns this plain chat into a repository chat of `repo` and keeps
        its messages; the VM starts here when it can, otherwise on the next turn. A no leaves the chat plain.
        The offer id must be one this chat is still waiting on."""
        principal = principal_of(request)
        if principal is None:
            return error("not signed in", 401)
        try:
            threads.get(thread_id, principal.user_id)
        except ThreadNotFound:
            return error("no such thread", 404)
        if thread_id in busy:
            return error("this thread has a turn running; wait for it to finish", 409)
        if threads.pending_convert(thread_id, body.offer_id) is None:
            return error("no conversion offer of this chat waits for that answer", 409)
        if body.decline:
            threads.answer_convert(thread_id, body.offer_id, "declined")
            publish("chat", None)
            return thread_json(threads.get(thread_id, principal.user_id))
        if repo_sessions is None:
            return error("repository chats are not configured on this server", 503)
        if not body.repo:
            return error("a repository chat names its repository: repo is owner/name", 422)
        refused = await denial(principal.user_id, body.repo)
        if refused is not None:
            return refused
        try:
            threads.convert(thread_id, principal.user_id, body.repo, body.base_ref)
        except ValueError as e:
            return error(str(e), 409)
        threads.answer_convert(thread_id, body.offer_id, "converted", body.repo)
        publish("chat", None)
        converted = threads.get(thread_id, principal.user_id)
        if converted.repo is not None and await may_prewarm(principal.user_id, thread_id, converted.repo):
            task = asyncio.create_task(prewarm(converted))
            background.add(task)
            prewarms[thread_id] = task
            task.add_done_callback(background.discard)
            task.add_done_callback(partial(forget_prewarm, thread_id))
        return thread_json(converted)

    @router.patch("/v1/airlie/chat/threads/{thread_id}")
    async def patch_thread(thread_id: str, body: ChatSettings, request: Request) -> Any:
        """Change the chat's model: it must be one of the allowed ones.
        configured role (400 otherwise). Not while a turn runs (409): it holds the settings it began with."""
        principal = principal_of(request)
        if principal is None:
            return error("not signed in", 401)
        try:
            threads.get(thread_id, principal.user_id)
        except ThreadNotFound:
            return error("no such thread", 404)
        if thread_id in busy and body.model is not None:
            return error("this thread has a turn running; wait for it to finish", 409)
        if body.model is not None:
            refused = await refuse_settings(body.model)
            if isinstance(refused, JSONResponse):
                return refused
            threads.set_settings(thread_id, model=refused)
        if body.worktree_pinned is not None:
            threads.set_worktree_pinned(thread_id, body.worktree_pinned)
        if body.pinned is not None:
            threads.set_pinned(thread_id, body.pinned)
        publish("chat", None)
        return thread_json(threads.get(thread_id, principal.user_id))

    @router.get("/v1/airlie/chat/options")
    async def chat_options(request: Request) -> Any:
        """What a chat can be set to: the models allowed now, and the agents a person may address — the
        configured roles plus their own stored agents."""
        principal = principal_of(request)
        if principal is None:
            return error("not signed in", 401)
        stored = agents.names(str(principal.user_id)) if agents is not None else []
        # An agent the person made may carry a configured role's name, and one name is one address: with
        # the two lists concatenated the menu offered that name twice. Merged in order, first occurrence
        # kept, so a made agent still names itself once.
        addressable = list(dict.fromkeys([*cfg.chat.agents, *stored]))
        return {
            "models": [
                {"id": m, "label": (cfg.models[m].label if m in cfg.models else None) or m}
                for m in await allowed_models()
            ],
            "agents": [{"id": r, "label": r} for r in addressable],
            "default": await seed(),
        }

    @router.get("/v1/airlie/chat/threads/{thread_id}/status")
    async def thread_status(thread_id: str, request: Request) -> Any:
        """What the chat's header shows behind its status chip: the VM (a repository chat's, once it exists),
        the chat engine, the memory the manager holds against its budget, and the session branch's distance
        from its base, counted in the host's mirror (never in the VM)."""
        principal = principal_of(request)
        if principal is None:
            return error("not signed in", 401)
        try:
            t = threads.get(thread_id, principal.user_id)
        except ThreadNotFound:
            return error("no such thread", 404)
        try:
            engine_name = cfg.engine_for_role("chat")
        except Exception as e:  # no engine serves the chat role's model: as the turn route says it
            log.error("the chat role has no engine: %s", e)
            return error(NO_ENGINE, 503)
        rows = {s.name: s for s in manager.status()}
        clock_ = manager.clock
        vm = None
        branch = None
        if t.kind == "repository":
            row = rows.get(repo_sessions.resource_name(t) if repo_sessions is not None else f"vm:{t.id}")
            if row is not None:
                vm = {
                    "name": row.name,
                    "state": row.state,
                    "detail": row.detail,
                    # the manager stamps a change on its monotonic clock; a page wants a date
                    "since": clock_.wall() - (clock_.monotonic() - row.since),
                    "memory_gb": manager.footprint_gb(row.name),
                }
            ahead, pushed = (None, None)
            if repo_sessions is not None:
                ahead, pushed = await repo_sessions.branch_state(t)
            branch = {
                "name": session_branch(t.id),
                "base": (t.base_ref or "main"),
                "ahead": ahead,
                "pushed": pushed,
            }
        engine_name = engine_of(t.model, engine_name)
        engine = rows.get(engine_name)
        spec = cfg.models.get(t.model)
        return {
            "model": t.model,
            "vm": vm,
            "engine": {
                "name": engine_name,
                "model": t.model,
                "label": (spec.label if spec is not None else None) or t.model,
                "state": engine.state if engine is not None else "stopped",
                "footprint_gb": manager.footprint_gb(engine_name) if engine is not None else 0.0,
            },
            "memory": {
                "used_gb": manager.used_gb(),
                "budget_gb": manager.budget_gb,
                "waiting": manager.waiting(),
            },
            "branch": branch,
            "ask_first": list(
                cfg.chat.kinds.repository.ask_first
                if t.kind == "repository"
                else cfg.chat.kinds.plain.ask_first
            ),
        }

    @router.get("/v1/airlie/chat/threads/{thread_id}/stream")
    async def thread_stream(thread_id: str, request: Request) -> Any:
        """The turn this thread is running, from its very first chunk: the way back in for a client that lost
        its stream (a reload, another tab, another device). It reads what it missed and then whatever comes,
        to the turn's end. 204 when no turn is running, so the caller reads the saved thread instead. Reading
        along neither starts nor stops the turn, and a reader that goes away is not a disconnect of its own:
        only the turn's first stream and Stop have anything to say about that."""
        principal = principal_of(request)
        if principal is None:
            return error("not signed in", 401)
        try:
            threads.get(thread_id, principal.user_id)
        except ThreadNotFound:
            return error("no such thread", 404)
        turn = busy.get(thread_id)
        if turn is None:
            return Response(status_code=204)
        return StreamingResponse(turn.replay.follow(), media_type="text/event-stream", headers=STREAM_HEADERS)

    @router.post("/v1/airlie/chat/threads/{thread_id}/stop")
    async def stop_thread(thread_id: str, request: Request) -> Any:
        """Stop the thread's turn: generation is cancelled and the partial reply saved as interrupted. A
        client going away is not a Stop (the turn finishes without it), so this is its own call. 204 also
        when no turn is running, so a Stop that races the turn's end is not an error."""
        principal = principal_of(request)
        if principal is None:
            return error("not signed in", 401)
        try:
            threads.get(thread_id, principal.user_id)
        except ThreadNotFound:
            return error("no such thread", 404)
        turn = busy.get(thread_id)
        if turn is not None:
            turn.handle.stop()
            with suppress(TimeoutError):  # a turn whose body never began is freed by its response
                await asyncio.wait_for(turn.done.wait(), STOP_WAIT_S)
        return Response(status_code=204)

    @router.delete("/v1/airlie/chat/threads/{thread_id}")
    async def delete_thread(thread_id: str, request: Request) -> Any:
        principal = principal_of(request)
        if principal is None:
            return error("not signed in", 401)
        if busy.take(thread_id) is None:  # the slot is held while it goes: no turn starts on it meanwhile
            return error("this thread has a turn running; wait for it to finish", 409)
        try:
            threads.get(thread_id, principal.user_id)
        except ThreadNotFound:
            busy.release(thread_id)
            return error("no such thread", 404)
        warming = prewarms.pop(thread_id, None)
        if warming is not None:  # a VM started for a chat that is going: stopped first, so nothing holds it
            warming.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await warming
        try:
            removed = await threads.remove(thread_id, principal.user_id)
        except EngineError as e:  # its VM could not be deleted (in use): the chat stays
            return error(str(e), 409)
        finally:
            busy.release(thread_id)
        if not removed:
            return error("no such thread", 404)
        publish("chat", None)
        return Response(status_code=204)

    @router.post("/v1/airlie/chat/threads/{thread_id}/stories/{story_id}/start", status_code=201)
    async def story_start(thread_id: str, story_id: str, body: StartStory, request: Request) -> Any:
        """Start the story of card `story_id` (a /story reply's `data-story` part) on the board, once: the
        card is claimed before the story starts (a second start, from any tab or device, is 409 while it
        starts and after), and the job the board answered is kept as a `data-job` part on the same message,
        so a reload shows the job card. A start the board refuses gives the card back to try again."""
        principal = principal_of(request)
        if principal is None:
            return error("not signed in", 401)
        try:
            t = threads.get(thread_id, principal.user_id)
        except ThreadNotFound:
            return error("no such thread", 404)
        found = next(
            (
                m
                for m in t.messages
                if any(p.get("type") == "data-story" and p.get("id") == story_id for p in m.parts)
            ),
            None,
        )
        if found is None:
            return error("no such story in this chat", 404)
        part_id = f"{story_id}-job"
        claim = (thread_id, story_id)
        if claim in starting or any(
            p.get("type") == "data-job" and p.get("id") == part_id for p in found.parts
        ):
            return error("this story was started already", 409)
        if start_story is None:
            return error("stories cannot be started from this server's chat", 503)
        starting.add(claim)  # no await since the check: the claim and the check are one step
        try:
            try:
                job = await start_story(body.text.strip(), body.repo.strip(), body.workflow)
            except HTTPException as e:  # the board's reason: the card is free to try again
                return error(str(e.detail), e.status_code)
            label = f"{body.repo.strip().rstrip('/').rsplit('/', 1)[-1]} · story"
            data = {"story": story_id, "job_id": str(job["job_id"]), "kind": str(job["kind"]), "label": label}
            part = {"type": "data-job", "id": part_id, "data": data}
            threads.add_part(thread_id, found.id, part)
        finally:
            starting.discard(claim)
        publish("chat", None)
        return JSONResponse(part, status_code=201)

    return router
