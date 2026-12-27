"""Server-side confirmations: a tool on a chat kind's `ask_first` list runs only after a person approved that
exact call. A model cannot approve for itself: an approval is made only by `approve`, which the turn route
calls with the `approvals` of the request body, authenticated as the person who owns the thread. It matches
one tool, one set of arguments (their canonical JSON's sha256) and one session, and is spent by the call it
allows. Two places hold the line: the `before_tool` hook asks the person (and the stream carries the request),
and `Confirmed` wraps each listed tool so that no path to its `run` skips the check."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from airlie.chat.hooks import TurnContext, Verdict
from airlie.chat.kinds import ChatKind, needs_yes
from airlie.config.schema import AirlieConfig
from airlie.engine.types import EngineError, ToolCall
from airlie.tools.jsonargs import parse_tool_args
from airlie.tools.protocol import Tool, ToolContext, ToolResult
from airlie.tools.registry import ToolRegistry

Answer = Literal["allowed", "pending", "denied"]
MAX_PENDING_PER_SESSION = 50
WAITING = "waiting for your approval: the person has been asked; do not retry until they have answered"
ANSWERED = "the person answered this request: the call was made for them, or refused, right after"
"""What the model's history shows for a call whose request the person has answered, in place of WAITING; the
answered call itself follows it (the server runs it, or refuses it, on the turn the answer came with)."""


class Approval(BaseModel):
    """One answer from the client: the id of a request the server made, and the person's yes or no."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=128)
    approved: bool


@dataclass(frozen=True)
class Answered:
    """An answer `approve` applied: the request's id, the tool it was for, and the person's yes or no."""

    id: str
    tool: str
    approved: bool


def answered_note(answers: Sequence[Answered]) -> str:
    """What the model is told when a turn resumes on the person's answers alone (no new message of theirs)."""
    said = "; ".join(f"{a.tool}: {'approved' if a.approved else 'I said no'}" for a in answers)
    return f"I answered your permission request ({said})."


@dataclass
class _Item:
    id: str
    session: str
    tool: str
    digest: str
    state: Literal["pending", "approved", "denied"] = "pending"
    owner: str = ""
    device: str = ""
    repo: str = ""
    command: str = ""
    expires: float = 0.0


def digest_of(args: Mapping[str, Any]) -> str:
    canonical = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


class NeedsApproval(EngineError):
    """A step that is not a tool call (the image build) needs a yes first; the turn ends with a request."""

    def __init__(self, approval_id: str, tool: str, arguments: Mapping[str, Any], what: str) -> None:
        super().__init__(f"waiting for your approval: {what}")
        self.approval_id = approval_id
        self.tool = tool
        self.arguments = dict(arguments)


Subject = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
"""What a tool asks the person about in place of the model's arguments (`push_branch`: the commits it would
push, bound to their head); read fresh at every look, so a yes for one subject never lets another through.
A tool has one when it has `subject(args)` and `run_approved(args, subject, ctx)`."""


class Confirmations:
    def __init__(
        self,
        cfg: AirlieConfig,
        path: Path | None = None,
        *,
        now: Callable[[], float] = time.time,
        ttl_s: float = 900,
    ) -> None:
        self._cfg = cfg
        self._items: dict[str, _Item] = {}
        self._subjects: dict[str, dict[str, Subject]] = {}
        self._device: set[str] = set()
        self._standing: set[tuple[str, str, str]] = set()
        self._said_yes: set[tuple[str, str, str]] = set()
        self._bind: dict[str, tuple[str, str, str]] = {}
        self.device_probe: Any = None
        self._now = now
        self._ttl = ttl_s
        self._db: sqlite3.Connection | None = None
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
            self._db.execute(
                "create table if not exists approvals ("
                "id text primary key, session text, tool text, digest text, state text, "
                "owner text, device text, repo text, command text, expires real)"
            )
            for row in self._db.execute(
                "select id, session, tool, digest, state, owner, device, repo, command, expires "
                "from approvals"
            ):
                self._items[row[0]] = _Item(*row)

    def bind(self, session_id: str, owner: str, device: str, repo: str) -> None:
        """What a later approval is bound to: this person, Mac and repository."""
        self._bind[session_id] = (owner, device, repo)

    def pending(self, owner: str) -> list[dict[str, Any]]:
        now = self._now()
        return [
            {
                "id": item.id,
                "session": item.session,
                "tool": item.tool,
                "device": item.device,
                "repo": item.repo,
                "command": item.command,
            }
            for item in self._items.values()
            if item.owner == owner and item.state == "pending" and item.expires > now
        ]

    def _write(self, item: _Item) -> None:
        if self._db is None:
            return
        self._db.execute(
            "insert or replace into approvals "
            "(id, session, tool, digest, state, owner, device, repo, command, expires) "
            "values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                item.id,
                item.session,
                item.tool,
                item.digest,
                item.state,
                item.owner,
                item.device,
                item.repo,
                item.command,
                item.expires,
            ),
        )

    def _drop_id(self, item_id: str) -> None:
        self._items.pop(item_id, None)
        if self._db is not None:
            self._db.execute("delete from approvals where id = ?", (item_id,))

    def use_subjects(self, session_id: str, subjects: Mapping[str, Subject]) -> None:
        """The subjects of the session's tools that have one, for this turn's registry (guard sets them)."""
        if subjects:
            self._subjects[session_id] = dict(subjects)
        else:  # a plain chat's: nothing kept per session
            self._subjects.pop(session_id, None)

    async def subject(self, session_id: str, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """What the person is asked about for this call: the tool's subject when it has one, else the
        arguments. A subject that cannot be read raises its EngineError: the call is an error, not a
        request."""
        found = self._subjects.get(session_id, {}).get(tool)
        return args if found is None else await found(args)

    def for_device(self, session_id: str) -> None:
        """This chat runs on a Mac: its commands ask unless the Mac's own rules allow them."""
        self._device.add(session_id)

    def mark_standing(self, session_id: str, tool: str, args: Mapping[str, Any]) -> None:
        self._standing.add((session_id, tool, digest_of(args)))

    def person_said_yes(self, session_id: str, tool: str, args: Mapping[str, Any]) -> bool:
        return (session_id, tool, digest_of(args)) in self._said_yes

    def required(self, tool: str, kind: ChatKind = "repository", session_id: str = "") -> bool:
        if session_id in self._device and tool in {"shell", "git", "run_tests"}:
            return True
        return tool in needs_yes(kind, self._cfg)  # the config cannot drop the always-asked ones

    def request(self, session_id: str, call_id: str, tool: str, args: Mapping[str, Any]) -> str:
        """Record that `tool` with `args` waits for a yes and return the request's id; the same call asked
        again before it is answered is the same request."""
        digest = digest_of(args)
        now = self._now()
        for item in self._items.values():
            same = (item.session, item.tool, item.digest, item.state) == (
                session_id,
                tool,
                digest,
                "pending",
            )
            if same and (item.expires == 0 or item.expires > now):
                return item.id
        mine = [i for i in self._items.values() if i.session == session_id and i.state == "pending"]
        if len(mine) >= MAX_PENDING_PER_SESSION:
            self._drop_id(mine[0].id)  # the oldest unanswered request goes
        owner, device, repo = self._bind.get(session_id, ("", "", ""))
        command = str(args.get("cmd") or args.get("command") or json.dumps(dict(args), sort_keys=True))
        item = _Item(
            uuid.uuid4().hex,
            session_id,
            tool,
            digest,
            owner=owner,
            device=device,
            repo=repo,
            command=command,
            expires=now + self._ttl,
        )
        self._items[item.id] = item
        self._write(item)
        return item.id

    def approve(self, session_id: str, approvals: Sequence[Approval]) -> list[Answered]:
        """Apply the person's answers and return those applied. An id that is not a pending request of this
        session (another session's, an answered one, a made-up one) changes nothing."""
        applied: list[Answered] = []
        for a in approvals:
            item = self._items.get(a.id)
            expired = item is not None and item.expires and item.expires <= self._now()
            if item is not None and item.session == session_id and item.state == "pending" and not expired:
                item.state = "approved" if a.approved else "denied"
                self._write(item)
                applied.append(Answered(item.id, item.tool, a.approved))
        return applied

    def waiting(self, session_id: str, approval_id: str) -> bool:
        """The request is this session's and still waits for an answer, and has not expired."""
        item = self._items.get(approval_id)
        if item is None or item.session != session_id or item.state != "pending":
            return False
        return not item.expires or item.expires > self._now()

    def drop(self, session_id: str, approval_ids: Sequence[str]) -> None:
        """Forget these requests of the session: the reply that asked them is gone (a retry replaced it)."""
        for approval_id in approval_ids:
            item = self._items.get(approval_id)
            if item is not None and item.session == session_id:
                self._drop_id(approval_id)

    def reopen(self, session_id: str, answers: Sequence[Answered]) -> None:
        """Put answers `approve` applied back to waiting: the turn they came with never started, so the
        person can answer again."""
        for a in answers:
            item = self._items.get(a.id)
            if item is not None and item.session == session_id:
                item.state = "pending"
                self._write(item)

    def status(
        self, session_id: str, tool: str, args: Mapping[str, Any], kind: ChatKind = "repository"
    ) -> Answer:
        """What `check` would answer, spending nothing."""
        return self._answer(session_id, tool, args, kind, spend=False)

    def check(
        self, session_id: str, tool: str, args: Mapping[str, Any], kind: ChatKind = "repository"
    ) -> Answer:
        """`allowed` for a tool that needs no yes, or that has one for exactly these arguments (spent now);
        `denied` once for a call the person refused (spent now); else `pending`."""
        return self._answer(session_id, tool, args, kind, spend=True)

    def _answer(
        self, session_id: str, tool: str, args: Mapping[str, Any], kind: ChatKind, *, spend: bool
    ) -> Answer:
        digest = digest_of(args)
        if (session_id, tool, digest) in self._standing:
            if spend:
                self._standing.discard((session_id, tool, digest))
            return "allowed"
        if not self.required(tool, kind, session_id):
            return "allowed"
        for item in self._items.values():
            if (item.session, item.tool, item.digest) != (
                session_id,
                tool,
                digest,
            ) or item.state == "pending":
                continue
            if item.expires and item.expires <= self._now():
                if spend:
                    self._drop_id(item.id)
                return "pending"
            bound = self._bind.get(session_id)
            if bound and (item.owner, item.device, item.repo) != bound:
                return "pending"
            if spend:
                self._drop_id(item.id)
                if item.state == "approved":
                    self._said_yes.add((session_id, tool, digest))
            return "allowed" if item.state == "approved" else "denied"
        return "pending"

    def end_turn(self, session_id: str) -> None:
        """An answer is for the turn whose request body carried it: at that turn's end (however it ended)
        every answered item the turn did not spend goes. Requests still waiting for an answer stay."""
        for item_id in [
            i.id for i in self._items.values() if i.session == session_id and i.state != "pending"
        ]:
            self._drop_id(item_id)

    def __len__(self) -> int:
        return len(self._items)

    def forget(self, session_id: str) -> None:
        self._subjects.pop(session_id, None)
        for item_id in [i.id for i in self._items.values() if i.session == session_id]:
            self._drop_id(item_id)


def before_tool(confirmations: Confirmations) -> Any:
    """The `before_tool` hook: a listed call with no yes ends as a request, a refused one as a refusal. It
    spends nothing: `Confirmed` does, when the call runs."""

    async def hook(ctx: TurnContext, call: ToolCall) -> Verdict | None:
        if confirmations.device_probe is not None and call.name in {"shell", "git", "run_tests"}:
            try:
                parsed = parse_tool_args(call.arguments)
            except ValueError:
                return None
            verdict = await confirmations.device_probe(ctx.thread_id, call.name, parsed)
            if verdict == "allow":
                confirmations.mark_standing(ctx.thread_id, call.name, parsed)
                return None
            if verdict == "deny":
                return Verdict("denied", f"error: the Mac refused {call.name}", None, parsed)
        if not confirmations.required(call.name, ctx.kind, ctx.thread_id):
            return None
        try:
            parsed = parse_tool_args(call.arguments)
        except ValueError:
            return None  # the call never runs: the registry answers it as malformed
        try:
            args = await confirmations.subject(ctx.thread_id, call.name, parsed)
        except EngineError as e:  # nothing to ask about (nothing to push): the call is an error
            return Verdict("denied", f"error: {e}")
        answer = confirmations.status(ctx.thread_id, call.name, args, ctx.kind)
        if answer == "allowed":
            return None
        if answer == "denied":
            confirmations.check(
                ctx.thread_id, call.name, args, ctx.kind
            )  # the no is reported once, then spent
            return Verdict("denied", f"denied by the person: {call.name} did not run", None, args)
        approval_id = confirmations.request(ctx.thread_id, call.id, call.name, args)
        return Verdict("pending", f"error: {WAITING}", approval_id, args)

    return hook


def guard(
    registry: ToolRegistry, confirmations: Confirmations, session_id: str, kind: ChatKind
) -> ToolRegistry:
    """`registry` with every tool the kind lists in `ask_first` wrapped in `Confirmed`, and the subjects of
    those that have one given to `confirmations` for the hook."""
    subjects: dict[str, Subject] = {}
    for name in registry.names():
        tool = registry.get(name)
        if tool is not None and confirmations.required(name, kind, session_id):
            if _has_subject(tool):
                subjects[name] = cast(Any, tool).subject
            registry.add(Confirmed(tool, confirmations, session_id, kind))
    confirmations.use_subjects(session_id, subjects)
    return registry


def _has_subject(tool: Tool) -> bool:
    return callable(getattr(tool, "subject", None)) and callable(getattr(tool, "run_approved", None))


class Confirmed:
    """A tool that runs only with a yes: `run` spends it, so the call cannot get here any other way."""

    def __init__(self, inner: Tool, confirmations: Confirmations, session_id: str, kind: ChatKind) -> None:
        self.name = inner.name
        self.description = inner.description
        self.parameters = inner.parameters
        self.distinct_by_arguments = bool(getattr(inner, "distinct_by_arguments", False))
        self._inner = inner
        self._confirmations = confirmations
        self._session = session_id
        self._kind: ChatKind = kind

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """A tool with a subject is checked against it, read now, and runs with exactly that subject."""
        inner: Any = self._inner
        subject = args
        if _has_subject(self._inner):
            try:
                subject = await inner.subject(args)
            except EngineError as e:
                return ToolResult(False, f"error: {e}")
        if self._confirmations.check(self._session, self.name, subject, self._kind) != "allowed":
            return ToolResult(False, f"error: {self.name} needs the person's approval first")
        if _has_subject(self._inner):
            return cast(ToolResult, await inner.run_approved(args, subject, ctx))
        return await self._inner.run(args, ctx)
