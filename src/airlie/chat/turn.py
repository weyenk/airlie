"""One chat turn as a stream: the server-side tool loop on the `chat` role, written out as AI SDK UI message
chunks while it runs. The loop is `tools/loop.py`'s shape (one tool call per reply, a bounded number of
calls, then one last reply with no tools offered) but it streams and reports each step, which that loop
cannot.

The turn runs in a task of its own and the generator only relays what it puts on a queue. A client that goes
away (the generator is closed) does not stop the turn: it finishes, is saved, and `on_finish` hears
`disconnected`. A turn that is cancelled is stopped: generation cancelled, the partial reply saved
`interrupted`. Either way the engine hold is released. The person's own message is saved before the turn's
first chunk, and every chunk is mirrored to a `chat.replay.Replay`, so a client that comes back finds the chat
as they left it and can read the turn from its start."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, AsyncExitStack, suppress
from dataclasses import asdict, dataclass, field, replace
from typing import Any

import anyio

from airlie.chat.confirm import ANSWERED, NeedsApproval
from airlie.chat.hooks import Hooks, ToolEvent, TurnContext, TurnSummary, Verdict
from airlie.chat.replay import Replay
from airlie.chat.stream import StreamWriter
from airlie.chat.task_tool import OBSERVER, TaskObserver
from airlie.chat.threads import StoredMessage, Thread, ThreadNotFound, ThreadStore
from airlie.chat.tools import SkillTool, TodoList
from airlie.config.schema import RoleSpec
from airlie.engine.protocol import Engine
from airlie.engine.types import ContentPart, EngineError, GenRequest, GenResult, Message, TokenEvent, ToolCall
from airlie.manager.client import Holder
from airlie.manager.core import Status
from airlie.prompts import text
from airlie.serve.bridge.clock import Clock
from airlie.tools.image_gen import stored_upload_id
from airlie.tools.jsonargs import history_arguments, parse_tool_args
from airlie.tools.protocol import ToolResult
from airlie.tools.registry import ToolRegistry

log = logging.getLogger("airlie.chat.turn")

STATUS_EVERY_S = 1.0
INTERRUPTED_RESULT = "error: the turn ended before this call ran"
STOPPED_RESULT = "error: the turn was stopped before this call finished"
TOOL_PREFIX = "tool-"
COMPACT_KEEP = 20
"""Messages kept when a turn's history is compacted after a context-overflow error: the ten newest whole
exchanges (an exchange is a user message and everything up to the next one)."""

SKILL_TOOL = SkillTool.name
"""The tool whose results a compaction never drops: a skill's instructions outlive the turns around them."""

# Engine messages that mean "this prompt does not fit the model's context window", the overflow shapes
# Qwen Code matches (vLLM, TGI, OpenAI, llama.cpp, oMLX). A timeout that merely mentions context is not one.
_OVERFLOW_PATTERNS = (
    re.compile(r"\bcontext[_\s-]?length[_\s-]?exceeded\b", re.I),
    re.compile(r"\bmaximum context length\b", re.I),
    re.compile(r"\bprompt\s+(?:is\s+)?too long\b", re.I),
    re.compile(r"\binput\s+(?:token\s+)?(?:count\s+|length\s+)?(?:is\s+)?too long\b", re.I),
    re.compile(r"\brange of input length should be\b", re.I),
    re.compile(r"\btoo many tokens\b", re.I),
    re.compile(r"\bexceeds the available context size\b", re.I),
    re.compile(
        r"\b(?:input|prompt|messages?|context)\b[^\n]{0,120}\btokens?\b[^\n]{0,120}\bexceed(?:s|ed|ing)?\b",
        re.I,
    ),
)
_TIMEOUT_PATTERNS = (
    re.compile(r"\b(?:request|connection|read|context)\s+timed?\s?out\b", re.I),
    re.compile(r"\b(?:timeout|timed out)\s+(?:after|while|during)\b", re.I),
)


def _is_context_overflow_error(message: str) -> bool:
    """Whether an engine error says the prompt does not fit the context window (and it is not a timeout)."""
    if any(p.search(message) for p in _TIMEOUT_PATTERNS):
        return False
    return any(p.search(message) for p in _OVERFLOW_PATTERNS)


class TurnHandle:
    """The way to Stop a turn: a client going away does not stop it, only this does. Made before the turn
    starts; `stop()` may come at any time, also before the stream's first chunk."""

    def __init__(self) -> None:
        self.stopped = False
        self.unread = False
        """The client left before the turn's first chunk: it runs as one whose client went away."""
        self._driver: asyncio.Task[None] | None = None
        self._settled = False

    def stop(self) -> None:
        """A no-op once the turn's loop has returned: what remains (the save, the hold's release, `on_finish`)
        is cleanup that a cancel would cut short."""
        if self._settled:
            return
        self.stopped = True
        if self._driver is not None:
            self._driver.cancel()

    def settle(self) -> None:
        self._settled = True


@dataclass
class TurnRequest:
    thread: Thread
    user_message: StoredMessage | None
    """None for a turn that resumes on the person's answers to permission requests alone."""
    ctx: TurnContext
    user_parts: Mapping[str, tuple[ContentPart, ...]] = field(default_factory=dict)
    """Per user message id: what the model gets for a message that carries attachments (text, pictures and
    video frames, as `serve.uploads.resolve` made them). A message with no entry goes as its text."""
    resumes: str | None = None
    """The stored assistant message a resumed turn goes on (the thread's last); its parts are extended."""
    note: str | None = None
    """What the model is told, as the person, for this turn only: a resumed turn's answers to requests that
    are no tool call (the image build)."""
    answered_calls: Mapping[str, ToolCall] = field(default_factory=dict)
    """By approval id, the calls a resumed turn's answers were for, run (or refused) by the server before the
    model's first reply, with the arguments that were asked about; each result goes to the model as that
    call's result."""
    retries: str | None = None
    """A retry: the id of the thread's newest user message, which this turn answers again; its earlier
    reply (an interrupted partial, say) is replaced by this turn's once it has one."""
    answers: Mapping[str, bool] = field(default_factory=dict)
    """The person's answers this turn came with (approval id: yes or no)."""
    on_answers: Callable[[], None] | None = None
    """Called once the turn holds what it waits for (the VM, the engine) and is about to use the answers:
    from then on they are spent and shown answered. A turn that ends before it leaves them waiting."""
    action: str = ""
    """The action of the slash skill this turn runs (its file's `action:`). For `story` the reply that
    finishes well ends with a `data-story` part: the client's story card, which starts it on the board."""
    skill: str = ""
    """Slash skill this turn is running, if any. `/review` refuses one-line reads and repeats."""


def answered_calls(thread: Thread, answers: Mapping[str, bool]) -> dict[str, ToolCall]:
    """The stored tool calls whose permission requests `answers` names, by approval id, as calls to make
    again: same tool, same arguments, a call id of their own. A request that is no tool call has none."""
    out: dict[str, ToolCall] = {}
    for m in thread.messages:
        for part in m.parts:
            approval = part.get("approval")
            if not (isinstance(approval, dict) and approval.get("id") in answers and "input" in part):
                continue
            name = str(part["type"])[len(TOOL_PREFIX) :]
            out[approval["id"]] = ToolCall(f"{part['toolCallId']}-answered", name, json.dumps(part["input"]))
    return out


STORY_ACTION = "story"


def approval_part(approval_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """The `data-approval` part a permission request is kept as (the client renders the prompt from it)."""
    return {"type": "data-approval", "id": approval_id, "data": dict(payload)}


def _user_message(message: StoredMessage, user_parts: Mapping[str, tuple[ContentPart, ...]]) -> Message:
    parts = user_parts.get(message.id)
    if parts:
        return Message(role="user", content="\n".join(p.text for p in parts if p.type == "text"), parts=parts)
    return Message(role="user", content=_user_text(message))


def _user_text(message: StoredMessage) -> str:
    return "\n".join(str(p.get("text") or "") for p in message.parts if p.get("type") == "text")


def _tool_part_call(part: dict[str, Any]) -> ToolCall:
    raw = part.get("input") if "input" in part else part.get("rawInput")
    arguments = raw if isinstance(raw, str) else json.dumps(raw if raw is not None else {})
    return ToolCall(
        str(part["toolCallId"]), str(part["type"])[len(TOOL_PREFIX) :], history_arguments(arguments)
    )


def _fold_users(a: Message, b: Message) -> Message:
    def parts_of(m: Message) -> tuple[ContentPart, ...]:
        return m.parts or (ContentPart("text", text=m.content),)

    content = "\n\n".join(c for c in (a.content, b.content) if c)
    parts = (*parts_of(a), *parts_of(b)) if a.parts or b.parts else None
    return Message(role="user", content=content, parts=parts)


def _prune_orphaned_tool_calls(messages: list[Message]) -> list[Message]:
    """Drop assistant messages whose tool calls have no corresponding tool-result message, then drop
    any tool-result messages whose call no longer appears in a surviving assistant message.

    A strict server 400s on an assistant message that carries a tool_call with no matching tool result
    (e.g. after an interrupted turn). This is the same prune Qwen Code runs before each generation."""
    result_ids = {m.tool_call_id for m in messages if m.role == "tool" and m.tool_call_id}
    survivors: list[Message] = []
    live_call_ids: set[str] = set()
    for m in messages:
        if m.role == "assistant" and m.tool_calls:
            if not all(call.id in result_ids for call in m.tool_calls):
                continue  # orphaned: no result for at least one call
            live_call_ids.update(call.id for call in m.tool_calls)
        survivors.append(m)
    return [
        m
        for m in survivors
        if not (m.role == "tool" and m.tool_call_id and m.tool_call_id not in live_call_ids)
    ]


def _skill_exchanges(body: list[Message], heads: list[int]) -> set[int]:
    """The index of every exchange whose skill call succeeded. Those instructions are durable behavioral
    guidance, not conversation: dropping them mid-session leaves the model working without the skill it was
    told to follow, and nothing says so. A call that failed loaded nothing, so its exchange stays
    droppable."""
    stops = heads[1:] + [len(body)]
    return {
        head
        for head, stop in zip(heads, stops, strict=True)
        if any(m.role == "tool" and m.name == SKILL_TOOL and m.ok is not False for m in body[head:stop])
    }


def _compact_messages(messages: list[Message], *, keep: int) -> list[Message] | None:
    """Drop whole exchanges, the same trim the team loop does when a role fills its context
    (on_context_full: 'trim'). An exchange is one user message and everything up to the next user message:
    an assistant reply, its tool calls and their results.

    What survives is the newest exchanges that fit `keep`, plus every exchange that activated a skill, whose
    instructions outlive the turns around them. A mandatory skill exchange is kept and counted against the
    budget first — durable instructions outrank recent conversation — and it never stops the backward walk:
    the walk skips past it instead of breaking there, so an ordinary exchange older than the budget still
    goes. The result can therefore run past `keep` when a session loaded a great many skills; that is the
    documented tradeoff — a shorter history that lost the instructions is worse than a longer one that kept
    them — and it is bounded: a second compaction can shed the note, never a skill's instructions. The system
    prompt is always kept. The result carries a note, as the person, that the dropped ones are gone; None when
    the history already fits or nothing droppable remains."""
    if len(messages) <= keep:
        return None
    system = messages[0] if messages and messages[0].role == "system" else None
    body = messages[1:] if system is not None else messages
    heads = [i for i, m in enumerate(body) if m.role == "user"]
    if len(heads) < 2:
        return None  # one exchange: the newest one cannot be dropped
    pairs = list(zip(heads, heads[1:] + [len(body)], strict=True))
    kept = _skill_exchanges(body, heads) | {pairs[-1][0]}  # the newest exchange is always kept
    # skill exchanges count against the budget first: durable instructions outrank recent conversation
    used = sum(stop - head for head, stop in pairs if head in kept)
    for head, stop in reversed(pairs[:-1]):
        if head in kept:
            # a mandatory skill exchange: kept and counted, it neither consumes the walk nor stops it
            continue
        if used + (stop - head) > keep:
            break
        used += stop - head
        kept.add(head)
    if len(kept) == len(heads):
        return None  # nothing can be dropped without losing the newest or a skill's instructions
    dropped = len(heads) - len(kept)
    note = Message(role="user", content=text("context-compacted", dropped=dropped))
    out = ([system] if system is not None else []) + [note]
    for head, stop in pairs:
        if head in kept:
            out.extend(body[head:stop])
    return out


def history_messages(
    messages: list[StoredMessage], user_parts: Mapping[str, tuple[ContentPart, ...]] | None = None
) -> list[Message]:
    """Stored messages as the model's history: a user message's text; an assistant message's text and its
    tool calls (each with its result, or a note that it never ran). Reasoning and data parts stay behind."""
    out: list[Message] = []
    for m in messages:
        if m.role == "user":
            msg = _user_message(m, user_parts or {})
            if msg.content or msg.parts:
                if out and out[-1].role == "user":
                    # the turn before saved no reply (it failed, or only reasoned): fold, so roles alternate
                    out[-1] = _fold_users(out[-1], msg)
                else:
                    out.append(msg)
            continue
        buffer = ""
        for part in m.parts:
            kind = str(part.get("type") or "")
            if kind == "text":
                buffer += str(part.get("text") or "")
            elif kind.startswith(TOOL_PREFIX) and "toolCallId" in part:
                call = _tool_part_call(part)
                state = part.get("state")
                result = part.get("output") if state == "output-available" else part.get("errorText")
                if state == "approval-responded":  # the person answered: no longer "waiting for approval"
                    result = ANSWERED
                out.append(Message(role="assistant", content=buffer, tool_calls=(call,)))
                out.append(
                    Message(
                        role="tool",
                        content=INTERRUPTED_RESULT if result is None else str(result),
                        tool_call_id=call.id,
                        name=call.name,
                        ok=state == "output-available",
                    )
                )
                buffer = ""
        if buffer.strip():
            out.append(Message(role="assistant", content=buffer))
    return out


@dataclass
class _Run:
    """What one turn works with and has so far."""

    req: TurnRequest
    engine: Engine
    engine_name: str
    holder: Holder
    registry: ToolRegistry
    todos: TodoList
    store: ThreadStore
    hooks: Hooks
    role: RoleSpec
    max_steps: int
    clock: Clock
    status: Callable[[], list[Status]]
    out: asyncio.Queue[str | None]
    role_name: str = "chat"  # the role whose sampling, thinking and budget the model gets
    message_id: str = field(default_factory=lambda: f"msg-{uuid.uuid4().hex}")
    gone: bool = False  # the client closed the stream; keep going, stop writing
    parts: list[dict[str, Any]] = field(default_factory=list)
    messages: list[Message] = field(default_factory=list)  # what the model sees, grown by each step
    step_text: str = ""
    usage: dict[str, Any] | None = None
    completion_tokens: int = 0
    _compacted: bool = False  # the history was compacted after an overflow: the retry reuses it, not rebuilds
    _last_review_call: tuple[str, str] | None = None
    _review_nudges: int = 0
    handle: TurnHandle | None = None
    replay: Replay | None = None
    """Every chunk of this turn, mirrored here so a client that comes back can read it from its start."""
    prompt_saved: bool = False  # the person's message is in the thread before the turn's first word
    slot: Callable[[], AbstractAsyncContextManager[Any]] | None = None
    """One of the system's run slots, entered before all else the turn holds and left after it. The wait for
    it is the turn's, not the client's: a client that leaves meanwhile loses neither message nor reply."""
    around: Callable[[], AbstractAsyncContextManager[Any]] | None = None
    """Entered before the engine hold and left after the turn is saved: a repository chat's VM."""
    around_status: str | None = None
    """The manager resource `around` holds (`vm:<thread>`): its status is relayed while it is entered."""
    w: StreamWriter = field(init=False)

    def __post_init__(self) -> None:
        self.w = StreamWriter(self.message_id)

    def emit(self, chunks: list[str]) -> None:
        """Queue chunks for the client. The queue is unbounded on purpose: the turn is bounded (max_steps
        replies of at most max_tokens) and the chunks are small, so a slow reader costs a little memory and
        never holds the engine; once the client is gone nothing is queued. The replay keeps them whatever the
        reader does: the turn's own memory of what it said, so a client that comes back can watch it go on."""
        for c in chunks:
            if self.replay is not None:
                self.replay.append(c)
            if not self.gone:
                self.out.put_nowait(c)

    def add_delta(self, kind: str, delta: str) -> None:
        if self.parts and self.parts[-1].get("type") == kind and self.parts[-1].get("open"):
            self.parts[-1]["text"] += delta
        else:
            self.close_part()
            self.parts.append({"type": kind, "text": delta, "open": True})

    def close_part(self) -> None:
        if self.parts and self.parts[-1].get("open"):
            del self.parts[-1]["open"]

    def stored_parts(self) -> list[dict[str, Any]]:
        return [{k: v for k, v in p.items() if k != "open"} for p in self.parts]

    def finish_usage(self) -> dict[str, Any]:
        last = self.usage or {}
        return {
            "prompt_tokens": last.get("prompt_tokens", 0),
            "completion_tokens": self.completion_tokens,
            "cached_tokens": last.get("cached_tokens", 0),
            "max_context": self.role.max_context,
        }

    def messages_for_model(self) -> list[Message]:
        thread, user = self.req.thread, self.req.user_message
        stored = [*thread.messages, user] if user is not None else list(thread.messages)
        out = [
            Message(role="system", content=self.req.ctx.system_prompt),
            *_prune_orphaned_tool_calls(history_messages(stored, self.req.user_parts)),
        ]
        if self.req.note:
            note = Message(role="user", content=self.req.note)
            out[-1:] = [_fold_users(out[-1], note)] if out[-1].role == "user" else [out[-1], note]
        return out

    # --- the hold -------------------------------------------------------------------------------------------

    def emit_status(self, name: str, seen: dict[str, tuple[str, str]], *, quiet_ready: bool = False) -> None:
        """Relay the manager's status row for engine `name` when it changed since `seen`."""
        mine = [s for s in self.status() if s.name == name]
        if not mine or seen.get(name) == (mine[0].state, mine[0].detail):
            return
        s = mine[0]
        first = name not in seen
        seen[name] = (s.state, s.detail)
        if quiet_ready and first and s.state in ("ready", "stopped"):
            return  # an engine already up has nothing to show
        progress = None if s.progress is None else asdict(s.progress)
        payload = {"engine": s.name, "state": s.state, "detail": s.detail, "progress": progress}
        self.emit(self.w.data("engine", payload, transient=True))

    async def enter_hold(self, stack: AsyncExitStack) -> None:
        """Take the engine as `chat:{thread}`; while it is not ready, relay the manager's status."""
        owner = f"chat:{self.req.thread.id}"
        await self.enter_relayed(stack, self.holder.hold(self.engine_name, owner), self.engine_name)

    async def enter_relayed(
        self,
        stack: AsyncExitStack,
        cm: AbstractAsyncContextManager[Any],
        name: str | None,
        *,
        quiet_ready: bool = False,
    ) -> None:
        """Enter `cm` on `stack`; while that waits, relay the manager's status row `name` (the engine, or the
        VM: "building image", "starting VM", "waiting for memory: ..."). With `quiet_ready`, a first row that
        says ready or stopped is not shown (a VM already up, or about to start, has nothing to say yet)."""
        enter = asyncio.create_task(stack.enter_async_context(cm))
        seen: dict[str, tuple[str, str]] = {}
        try:
            await asyncio.sleep(0)  # a resource already up is held at once: no status to show
            while not enter.done():
                if name is not None:
                    self.emit_status(name, seen, quiet_ready=quiet_ready)
                sleeper = asyncio.create_task(self.clock.sleep(STATUS_EVERY_S))
                try:
                    await asyncio.wait({enter, sleeper}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    sleeper.cancel()
            await enter  # a failed hold raises here
        finally:
            if not enter.done():
                enter.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await enter

    async def relay_task_engines(self, names: list[str]) -> None:
        """While a `task` call runs: relay the status of the engines its subagent may wait on."""
        seen: dict[str, tuple[str, str]] = {}
        while True:
            for name in names:
                self.emit_status(name, seen, quiet_ready=True)
            await self.clock.sleep(STATUS_EVERY_S)

    async def run_registry_call(self, call: ToolCall) -> ToolResult:
        """`registry.call`; for a `task` call, its subagent's tool calls also reach `after_tool` (the audit
        log) marked `via`, and the status of the engines it may wait on goes to the client."""
        if call.name != "task":
            return await self.registry.call(call)
        engines: list[str] = list(getattr(self.registry.get("task"), "engines", ()))

        async def after_call(sub: ToolCall, result: ToolResult) -> None:
            event = ToolEvent(sub.id, sub.name, sub.arguments, result.output, result.ok, f"task:{call.id}")
            await self.hooks.run("after_tool", self.req.ctx, event)

        token = OBSERVER.set(TaskObserver(after_call))
        relay = asyncio.create_task(self.relay_task_engines(engines))
        try:
            return await self.registry.call(call)
        finally:
            OBSERVER.reset(token)
            relay.cancel()
            try:
                await relay
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is not None and current.cancelling():
                    raise  # the turn itself is being stopped, not just the relay
            except Exception:  # the status relay failed: the tool's own result still stands
                log.exception("chat turn %s: the task status relay failed", self.req.thread.id)

    # --- one generation -------------------------------------------------------------------------------------

    async def generate(self, gen_req: GenRequest) -> GenResult:
        """Run one generation, relaying its tokens as they arrive."""
        tokens: asyncio.Queue[TokenEvent | None] = asyncio.Queue()
        self.step_text = ""
        streamed = {"text": False, "reasoning": False}
        task = asyncio.create_task(self.engine.generate(gen_req, tokens.put_nowait))
        task.add_done_callback(lambda _t: tokens.put_nowait(None))
        try:
            while (ev := await tokens.get()) is not None:
                self.relay(ev)
                streamed["reasoning" if ev.reasoning else "text"] = True
            res = task.result()
            if res.reasoning and not streamed["reasoning"]:
                self.relay(TokenEvent(res.reasoning, reasoning=True))
            if res.text and not streamed["text"]:
                self.relay(TokenEvent(res.text))
            return res
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task
                try:
                    await self.engine.cancel(gen_req.request_id)
                except Exception:
                    log.exception("cancelling generation %s failed", gen_req.request_id)

    def relay(self, ev: TokenEvent) -> None:
        if ev.reasoning:
            self.add_delta("reasoning", ev.text)
            self.emit(self.w.reasoning(ev.text))
        else:
            self.add_delta("text", ev.text)
            self.step_text += ev.text
            self.emit(self.w.text(ev.text))

    def note_result(self, res: GenResult) -> None:
        self.completion_tokens += res.completion_tokens
        self.usage = {"prompt_tokens": res.prompt_tokens, "cached_tokens": res.cached_tokens or 0}

    # --- one tool call --------------------------------------------------------------------------------------

    async def run_tool(self, call: ToolCall) -> None:
        owner = self.req.thread.owner
        try:
            parse_tool_args(call.arguments)
            parsed = True
        except ValueError:
            parsed = False
        self.close_part()
        part: dict[str, Any] = {"type": f"{TOOL_PREFIX}{call.name}", "toolCallId": call.id}
        if parsed:
            part["input"] = json.loads(history_arguments(call.arguments))
            self.emit(self.w.tool_call(call.id, call.name, history_arguments(call.arguments)))
        else:
            part["rawInput"] = call.arguments
        verdict: Verdict | None = None
        try:
            if parsed:
                verdict = await self.hooks.gate(self.req.ctx, call)
            if verdict is not None:  # refused before it runs: a request for the person's yes, or a no
                result = ToolResult(False, verdict.message)
            elif parsed and (blocked := self._review_guard(call)) is not None:
                result = blocked
            else:
                result = await self.run_registry_call(call)  # never runs a call whose arguments do not parse
        except asyncio.CancelledError:  # stopped mid-call: history keeps the call the client saw
            part.update(state="output-error", errorText=STOPPED_RESULT)
            self.parts.append(part)
            raise
        asked: dict[str, Any] | None = None
        if parsed:
            self.emit(self.w.tool_result(call.id, result.output, result.ok))
            if verdict is not None and verdict.approval_id is not None:
                self.emit(self.w.tool_approval_request(verdict.approval_id, call.id))
                payload = {"id": verdict.approval_id, "tool": call.name, "arguments": verdict.arguments}
                self.emit(self.w.data("approval", payload, part_id=verdict.approval_id))
                asked = approval_part(verdict.approval_id, payload)
        else:
            self.emit(self.w.tool_input_error(call.id, call.name, call.arguments, result.output))
        if result.ok:
            part.update(state="output-available", output=result.output)
        else:
            part.update(state="output-error", errorText=result.output)
        if asked is not None:  # kept as the stream left it (requested), so a reload shows the prompt
            part.update(state="approval-requested", approval={"id": asked["id"]})
        self.parts.append(part)
        if asked is not None:
            self.parts.append(asked)
        if parsed:
            self._last_review_call = (call.name, history_arguments(call.arguments))
        await self.hooks.run(
            "after_tool",
            self.req.ctx,
            ToolEvent(call.id, call.name, call.arguments, result.output, result.ok),
        )
        if call.name == "offer_repository" and result.ok and parsed:
            offered = json.loads(history_arguments(call.arguments))
            payload = {
                "id": call.id,
                "reason": str(offered.get("reason") or ""),
                "repo": str(offered.get("repo") or "") or None,
            }
            self.emit(self.w.data("convert", payload, part_id=call.id))
            self.parts.append({"type": "data-convert", "id": call.id, "data": payload})
        if call.name == "todo" and result.ok:
            items = [asdict(i) for i in self.todos.items()]
            self.emit(self.w.data("todos", items))
            self.store.get(self.req.thread.id, owner)
            self.store.set_todos(self.req.thread.id, items)
        if result.ok and call.name in ("generate_image", "run_workflow"):
            # The render is stored as an upload; surface it as its own part so the web shows the picture
            # inline, not only the URL inside the tool's text answer.
            image_id = stored_upload_id(result.output)
            if image_id:
                payload = {"id": image_id, "url": f"/v1/airlie/uploads/{image_id}"}
                self.emit(self.w.data("image", payload, part_id=call.id))
                self.parts.append({"type": "data-image", "id": call.id, "data": payload})
        self.messages.append(
            Message(role="tool", content=result.output, tool_call_id=call.id, name=call.name, ok=result.ok)
        )

    def _review_guard(self, call: ToolCall) -> ToolResult | None:
        """Keep a `/review` turn from burning its step budget on one-line reads and identical repeats."""
        if self.req.skill != "review":
            return None
        sig = (call.name, history_arguments(call.arguments))
        if self._last_review_call == sig:
            return ToolResult(
                False,
                "error: this exact call already ran; continue the /review skill from the next unfinished "
                "step (live_check, live_hint, assemble, save_report). Do not repeat commands.",
            )
        if call.name == "read_file":
            try:
                args = parse_tool_args(call.arguments)
            except ValueError:
                return None
            limit = args.get("limit")
            if limit is not None and str(limit).strip() != "":
                try:
                    n = int(str(limit).strip())
                except ValueError:
                    return None
                if n < 40:
                    return ToolResult(
                        False,
                        "error: /review read_file needs the whole file or a window of at least 40 lines; "
                        "do not walk a file one line at a time",
                    )
        return None

    # --- the loop -------------------------------------------------------------------------------------------

    def shown_approval(self, approval_id: str) -> dict[str, Any] | None:
        """The stored prompt of request `approval_id` (its `data-approval` part), as it now reads."""
        for m in self.req.thread.messages:
            for part in m.parts:
                if part.get("type") == "data-approval" and part.get("id") == approval_id:
                    return part
        return None

    def use_answers(self) -> None:
        """The answers are about to be used: they are spent and shown answered, here and on the client."""
        if self.req.on_answers is not None:
            self.req.on_answers()
        for approval_id in self.req.answers:
            shown = self.shown_approval(approval_id)
            if shown is not None:
                self.emit(self.w.data("approval", shown["data"], part_id=approval_id))

    async def run_answered(self, approval_id: str, call: ToolCall) -> None:
        """Make the call the person answered (or refuse it); an approved call that fails says so on its
        prompt, so the prompt does not read Approved over a call that did not happen."""
        self.messages.append(Message(role="assistant", content="", tool_calls=(call,)))
        await self.run_tool(call)
        ran = next((p for p in reversed(self.parts) if p.get("toolCallId") == call.id), None)
        if self.req.answers.get(approval_id) and ran is not None and ran.get("state") == "output-error":
            error = str(ran.get("errorText") or "")
            self.store.fail_answer(self.req.thread.id, approval_id, error)
            shown = self.shown_approval(approval_id)
            if shown is not None:
                shown["data"].update(answer="failed", error=error)
                self.emit(self.w.data("approval", shown["data"], part_id=approval_id))
        self.emit(self.w.next_step())
        self.parts.append({"type": "step-start"})

    async def loop(self) -> None:
        self.use_answers()  # the VM and the engine are held: from here the answers are used
        if not self._compacted:
            self.messages = self.messages_for_model()
        schemas = self.registry.schemas() or None
        role = self.role
        for approval_id, call in self.req.answered_calls.items():  # the server makes the answered call
            await self.run_answered(approval_id, call)
        for _ in range(self.max_steps):
            gen_req = GenRequest(
                role=self.role_name,
                messages=list(self.messages),
                sampling=role.sampling,
                max_tokens=role.max_tokens,
                thinking=role.thinking,
                tools=schemas,
            )
            res = await self.generate(gen_req)
            self.note_result(res)
            if not res.tool_calls or schemas is None:
                if (
                    self.req.skill == "review"
                    and schemas is not None
                    and not (res.text or "").strip()
                    and self._review_nudges < 2
                ):
                    # A reasoning-only reply used to end the turn before assemble/save/present.
                    self._review_nudges += 1
                    self.messages.append(
                        Message(
                            role="user",
                            content=(
                                "Continue the /review skill. Finish any unfinished live-evidence step, then "
                                "review op=assemble, review op=save_report, and present the findings and the "
                                "live-evidence snapshots in Chat. End with the line: Review complete."
                            ),
                        )
                    )
                    continue
                return
            call = res.tool_calls[0]  # one action per reply, as the team loop does
            replay = replace(call, arguments=history_arguments(call.arguments))
            self.messages.append(Message(role="assistant", content=res.text, tool_calls=(replay,)))
            await self.run_tool(call)
            self.emit(self.w.next_step())
            self.parts.append({"type": "step-start"})
        self.messages.append(Message(role="user", content=text("no-more-tools")))
        last = GenRequest(
            role=self.role_name,
            messages=list(self.messages),
            sampling=role.sampling,
            max_tokens=role.max_tokens,
            thinking=role.thinking,
            tools=None,
        )
        self.note_result(await self.generate(last))

    def add_story(self) -> None:
        """A /story turn's reply, the last generation's text, as the story card's part: sent, and saved with
        the message, so a reload shows the card (and, once started, its job: the chat route adds that)."""
        story = self.step_text.strip()
        if self.req.action != STORY_ACTION or not story:
            return
        part_id = f"story-{uuid.uuid4().hex[:12]}"
        data = {"text": story}
        self.close_part()
        self.emit(self.w.data("story", data, part_id=part_id))
        self.parts.append({"type": "data-story", "id": part_id, "data": data})

    # --- the turn -------------------------------------------------------------------------------------------

    def settle(self) -> None:
        if self.handle is not None:
            self.handle.settle()

    def save_prompt(self) -> None:
        """The person's message goes into the thread before the turn's first word, so a reload, another tab or
        another device finds the chat as they left it: their message there, its answer still to come. The save
        at the turn's end writes it too, and says so, if this one could not."""
        if self.req.user_message is None:
            return
        try:
            self.store.get(self.req.thread.id, self.req.thread.owner)  # nothing is written for a thread gone
            self.store.append(self.req.thread.id, self.req.user_message)
            self.prompt_saved = True
        except ThreadNotFound:  # the save at the turn's end is the one that reports it, as ever
            log.debug("chat thread %s cannot be written before its turn", self.req.thread.id)

    def replay_resumed(self) -> None:
        """A turn that goes on with a stored message sends only what it adds, under that message's id. A
        client that comes back rebuilds the message from the replay alone, so its stored parts go first."""
        if self.replay is None or self.req.resumes is None:
            return
        for m in self.req.thread.messages:
            if m.id == self.req.resumes:
                for chunk in self.w.saved(m.parts):
                    self.replay.append(chunk)

    async def drive(self) -> None:
        interrupted = failed = False
        stack = AsyncExitStack()
        try:
            self.save_prompt()  # before the first chunk: whoever reads this chat next finds the message sent
            self.emit(
                self.w.start()
            )  # first, so a Stop before the turn began still ends a stream that opened
            self.replay_resumed()
            if self.handle is not None and self.handle.stopped:
                raise asyncio.CancelledError
            if self.slot is not None:
                await stack.enter_async_context(self.slot())
            if self.around is not None:
                await self.enter_relayed(stack, self.around(), self.around_status, quiet_ready=True)
            await self.enter_hold(stack)
            await self._attempt()
        except NeedsApproval as e:  # a step that is no tool call (the image build) waits for a yes
            failed = True
            payload = {"id": e.approval_id, "tool": e.tool, "arguments": e.arguments}
            self.emit(self.w.data("approval", payload, part_id=e.approval_id))
            self.close_part()
            self.parts.append(approval_part(e.approval_id, payload))
            self.emit(self.w.error(str(e)))
            self.emit(self.w.finish(self.finish_usage()))
        except EngineError as e:
            overflow = _is_context_overflow_error(str(e))
            compacted = _compact_messages(self.messages, keep=COMPACT_KEEP) if overflow else None
            if compacted is not None:
                self.messages = compacted
                self._compacted = True
                self.emit(self.w.next_step())  # the turn goes on: the oldest exchanges were dropped
                await self._attempt()
            else:
                failed = True
                self.emit(self.w.error(str(e)))
                self.emit(self.w.finish(self.finish_usage()))
        except asyncio.CancelledError:  # Stop (or the loop shutting down): the client still gets an ending
            interrupted = True
            self.emit(self.w.finish(self.finish_usage()))
        except Exception as e:  # a bug or a failed save is a chunk, not a stream that just stops
            log.exception("chat turn %s failed", self.req.thread.id)
            failed = True
            self.emit(self.w.error(f"{type(e).__name__}: {e}"))
            self.emit(self.w.finish(self.finish_usage()))
        finally:
            self.settle()  # a Stop from here on would only cut the save or the hold's release short
            try:
                await self.persist(interrupted=interrupted, failed=failed)
            finally:
                try:
                    await stack.aclose()
                finally:  # also when a release failed: the reader waits for this
                    self.out.put_nowait(None)

    async def _attempt(self) -> None:
        """One pass of the tool loop to its end: the loop, the story, the finish chunk. The overflow retry
        (drive) runs this again on the compacted history; a second failure surfaces to drive's handlers."""
        await self.loop()
        self.add_story()
        self.settle()
        self.emit(self.w.finish(self.finish_usage()))

    async def persist(self, *, interrupted: bool, failed: bool) -> None:
        req = self.req
        thread, owner = req.thread, req.thread.owner
        self.close_part()
        parts = self.stored_parts()
        usage = None if self.usage is None else self.finish_usage()
        title = thread.title
        try:
            self.store.get(thread.id, owner)
            if req.user_message is not None and not self.prompt_saved:
                self.store.append(thread.id, req.user_message)  # `save_prompt` could not write it earlier
            replied = any(p.get("type") != "step-start" for p in parts)
            if replied and req.retries is not None:
                self.store.drop_after(thread.id, req.retries)
            if replied and req.resumes is not None:
                step = [{"type": "step-start"}]  # the resumed part of the message is a step of its own
                self.store.extend(thread.id, req.resumes, [*step, *parts], usage, interrupted)
            elif replied:
                created = self.clock.wall()
                assistant = StoredMessage(self.message_id, "assistant", parts, created, usage, interrupted)
                self.store.append(thread.id, assistant)
            title = self.store.get(thread.id, owner).title
        except Exception:
            log.exception("saving chat thread %s failed", thread.id)
            failed = True
        summary = TurnSummary(
            thread_id=thread.id,
            owner=owner,
            kind=thread.kind,
            title=title,
            text=self.step_text,
            usage=self.finish_usage(),
            interrupted=interrupted,
            failed=failed,
            disconnected=self.gone,
        )
        await self.hooks.run("on_finish", summary)


async def run_turn(
    req: TurnRequest,
    *,
    engine: Engine,
    engine_name: str,
    holder: Holder,
    registry: ToolRegistry,
    todos: TodoList,
    store: ThreadStore,
    hooks: Hooks,
    role: RoleSpec,
    max_steps: int,
    clock: Clock,
    status: Callable[[], list[Status]],
    handle: TurnHandle | None = None,
    replay: Replay | None = None,
    slot: Callable[[], AbstractAsyncContextManager[Any]] | None = None,
    around: Callable[[], AbstractAsyncContextManager[Any]] | None = None,
    around_status: str | None = None,
    role_name: str = "chat",
) -> AsyncGenerator[str, None]:
    """The turn's SSE strings. `req.ctx` is already prepared (the route ran `session_start` and `before_turn`
    first, so a refusal is an HTTP error before the first byte)."""
    out: asyncio.Queue[str | None] = asyncio.Queue()
    run = _Run(
        req,
        engine,
        engine_name,
        holder,
        registry,
        todos,
        store,
        hooks,
        role,
        max_steps,
        clock,
        status,
        out,
        role_name,
    )
    if req.resumes is not None:  # the client goes on with the message it has: the stream names it
        run.message_id = req.resumes
        run.w = StreamWriter(req.resumes)
    run.handle = handle
    run.gone = handle is not None and handle.unread
    run.replay = replay
    run.slot = slot
    run.around = around
    run.around_status = around_status
    driver = asyncio.create_task(run.drive())
    if handle is not None:
        handle._driver = driver
    try:
        while (chunk := await out.get()) is not None:
            yield chunk
        await driver
    except (GeneratorExit, asyncio.CancelledError):
        # The client is gone (a closed generator, or the server cancelling the response as the connection
        # drops). The turn is not: it finishes and is saved, and `on_finish` hears `disconnected`. Only
        # `handle.stop()` cancels it. The wait is shielded so that the caller's cleanup (releasing the
        # thread, stopping the engine client) comes after the turn, not under it.
        run.gone = True
        with anyio.CancelScope(shield=True):
            try:
                await driver
            except (asyncio.CancelledError, Exception):
                log.exception("chat turn %s ended badly after the client went away", req.thread.id)
        raise
