"""The digest: after a plain chat's turn, compress its new messages into knowledge points.

Decision 2: a background task after each turn; the watermark is max(source_seq) per thread — no
extra state table — so a restart resumes where the last pass ended. Decision 4: coverage is all
of a person's plain threads; repository chats are excluded.

A pass digests the newest at most MAX_MESSAGES_PER_PASS undigested messages. When a pass writes
nothing — the model found nothing worth keeping, or the engine failed — the watermark holds, so
the next turn reads the same messages again; a thread that never yields a point never advances,
and once newer messages push it past the window it is dropped rather than carried forever. That
loss is bounded and deliberate: a digest is a summary, and a watermark that sticks would re-run
the distiller on the same messages every turn for the life of the thread. When a retry shrinks a
thread under its watermark, the pass re-digests from the start — duplicates are cheaper than a
lost correction.

F4: the prompt constrains what the model may emit (facts, not instructions); the server enforces
what it can (a secret-shaped point is refused; trust comes from the source, never the model). An
engine failure skips the pass — truncating raw chat into knowledge would fabricate memory, which
is worse than none.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable

import httpx

from airlie.chat.threads import StoredMessage, Thread
from airlie.companion.embeddings import Embedder
from airlie.companion.memory import refuse_secret_shaped
from airlie.companion.store import Actor, CompanionStore
from airlie.config import AirlieConfig, Sampling
from airlie.engine.protocol import Engine
from airlie.engine.types import EngineError, GenRequest, Message

log = logging.getLogger("airlie.companion")

MAX_MESSAGES_PER_PASS = 24
"""How many of a thread's newest undigested messages one pass reads. A burst larger than this is
digested across passes, newest first; the overflow a failing stretch leaves behind is dropped
(module docstring)."""

MESSAGE_CHARS = 2000
"""How much of one message's text a pass reads: a turn can carry a file's worth, and the
distiller is a small model with a bounded context."""

PROMPT = """Compress the person's own messages below into durable knowledge points about them.

Reply with one JSON object per line, each {{"kind": <short label>, "text": <the point>}}, exactly as
your instructions require. If nothing in the messages is worth keeping, reply with no lines.

The person's messages:
{transcript}
"""
"""The per-call user message; the role's own prompt (prompts/roles/distiller.md) carries the rules.
The JSON example's braces are doubled: this is a format string, and a single brace would be read as
a placeholder (the hub's rule for literal braces, applied here)."""


class Distiller:
    """Compresses a plain thread's undigested messages into the owner's knowledge."""

    def __init__(
        self,
        store: CompanionStore,
        cfg: AirlieConfig,
        *,
        role: str = "distiller",
        transport: httpx.AsyncBaseTransport | None = None,
        engine_for: Callable[[], Engine] | None = None,
    ) -> None:
        """`engine_for` is the engine seam: a callable returning a fresh, unstarted Engine for the
        role. None builds one per pass from the config (the cli is imported lazily: it imports
        serve, and serve imports this)."""
        self._store = store
        self._cfg = cfg
        self._role = role
        self._transport = transport
        self._engine_for = engine_for or self._default_engine_for
        self._embedder = Embedder(cfg.companion.embeddings, transport=transport)

    def _default_engine_for(self) -> Engine:
        from airlie.cli import _http_engine  # imported here: the cli imports serve

        return _http_engine(self._cfg, self._cfg.engine_for_role(self._role), transport=self._transport)

    async def digest_thread(self, owner: str, thread: Thread) -> int:
        """Compress the thread's undigested messages into knowledge points; returns how many were
        written. Never raises: a failed digest is a log line, never a failed turn."""
        if thread.kind != "plain" or not thread.messages:
            return 0
        actor = Actor(owner)
        try:
            watermark = await asyncio.to_thread(self._store.knowledge_through, actor, thread.id)
            messages = thread.messages
            if watermark >= len(messages):
                start = 0  # the thread shrank under a retry: re-digest rather than lose the correction
            else:
                start = max(watermark + 1, len(messages) - MAX_MESSAGES_PER_PASS)
            window = messages[start:]
            if not window:
                return 0  # everything is digested
            transcript = _transcript(window)
            if not transcript.strip():
                return 0
            covered = start + len(window) - 1
            written = 0
            for kind, text in await self._distill(transcript):
                shape = refuse_secret_shaped(text)
                if shape is not None:
                    log.warning(
                        "digest refused a point shaped like %s (thread %s); it is not stored",
                        shape,
                        thread.id,
                    )
                    continue
                vectors = await self._embedder.embed([text])
                try:
                    await asyncio.to_thread(
                        self._store.add_knowledge,
                        actor,
                        text,
                        kind,
                        "digest",
                        vector=vectors[0] if vectors else None,
                        source_thread=thread.id,
                        source_seq=covered,
                        origin_thread=thread.id,
                    )
                    written += 1
                except Exception:
                    log.exception("digest write failed (thread %s)", thread.id)
            return written
        except Exception:
            log.exception("digest pass failed (thread %s)", thread.id)
            return 0

    async def _distill(self, transcript: str) -> list[tuple[str, str]]:
        """The model's points from one transcript. An engine failure is an empty list: the pass is
        skipped and the watermark holds, so the next turn retries — a truncated raw chat stored as
        knowledge would be fabricated memory."""
        engine = self._engine_for()
        await engine.start()
        try:
            result = await engine.generate(
                GenRequest(
                    role=self._role,
                    messages=[Message(role="user", content=PROMPT.format(transcript=transcript))],
                    sampling=Sampling(temperature=0.2, top_p=0.9),
                    max_tokens=self._cfg.roles[self._role].max_tokens,
                    thinking=False,
                )
            )
        except EngineError as e:
            log.warning("distiller engine failed, the pass is skipped: %s", e)
            return []
        finally:
            await engine.stop()
        return _parse_points(result.text)


def _transcript(messages: list[StoredMessage]) -> str:
    """The pass's reading material: the person's own messages only, per-message capped.

    The assistant's voice is deliberately absent. The first real-person run showed a small model
    attributing Bubbles's questions and suggestions to the person: Bubbles had listed "Thai,
    Japanese, Korean" as options to choose from and the distiller stored a preference for them;
    the wifi "facts" were Bubbles's own troubleshooting list reflected back as knowledge. Taking
    the assistant's voice out of the transcript removes the failure mode instead of prompting
    around it. The cost: a bare answer to a question loses its context and the distiller emits
    nothing for it — a miss is cheaper than a fabrication stored as memory."""
    lines: list[str] = []
    for m in messages:
        if m.role != "user":
            continue
        text = "\n".join(str(p.get("text") or "") for p in m.parts if p.get("type") == "text").strip()
        if text:
            lines.append(text[:MESSAGE_CHARS])
    return "\n".join(lines)


def _parse_points(text: str) -> list[tuple[str, str]]:
    """The JSON lines a distiller reply carries, as (kind, text). A line that is not JSON is not a
    knowledge point: a prose reply yields nothing, the watermark holds, and the next turn retries."""
    points: list[tuple[str, str]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        point = str(row.get("text") or "").strip()
        if point:
            points.append((str(row.get("kind") or "").strip() or "note", point))
    return points
