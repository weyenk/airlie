"""The companion's two chat tools: `recall` and `remember`.

F3's hard rule lives in their shape: neither takes an owner argument. The server builds each tool
with the Actor of the authenticated principal (chat/api.py, beside GenerateImage), so the model can
search and write the acting person's own durable knowledge but cannot name another person's owner —
a tool callable as `recall(owner="ashley")` would be an authorization bypass waiting for a prompt
injection to find it. A unit test pins the absence.

F4's write discipline is the same one the digest passes through: a secret-shaped point is refused,
not stored, and recalls render with the peer-message discipline rather than as bare text.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from airlie.companion.embeddings import Embedder
from airlie.companion.memory import refuse_secret_shaped, render_recalls
from airlie.companion.store import Actor, CompanionStore
from airlie.tools.protocol import ToolContext, ToolResult

log = logging.getLogger("airlie.companion")

DEFAULT_K = 5
MAX_K = 20


class Recall:
    """Search the acting person's durable knowledge."""

    name = "recall"
    description = (
        "Search this person's durable knowledge: facts their past conversations established, kept "
        "across chats. Use it when they reference something from an earlier conversation "
        "('remember when…', 'as I told you before…') or ask what you know about them. Returns the "
        "recalled points with their source; a digest point is a summary, not their exact words."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "what to look for, in the person's own words"},
            "k": {
                "type": "integer",
                "description": f"how many points to recall (default {DEFAULT_K}, at most {MAX_K})",
                "minimum": 1,
                "maximum": MAX_K,
            },
        },
        "required": ["query"],
    }

    def __init__(self, store: CompanionStore, embedder: Embedder, actor: Actor) -> None:
        self._store = store
        self._embedder = embedder
        self._actor = actor

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        query = str(args.get("query") or "").strip()
        if not query:
            return ToolResult(False, "error: query is required")
        try:
            k = int(args.get("k") or DEFAULT_K)
        except (TypeError, ValueError):
            k = DEFAULT_K
        k = max(1, min(k, MAX_K))
        try:
            # The query-side prefix is the embedder's (the only place either prefix is written);
            # no endpoint configured leaves the vector unmade and the search lexical.
            vectors = await self._embedder.embed([query], query=True)
            hits = await asyncio.to_thread(
                self._store.search, self._actor, query, k, vectors[0] if vectors else None
            )
        except Exception as e:
            log.exception("recall failed")
            return ToolResult(False, f"error: recall failed: {type(e).__name__}: {e}")
        return ToolResult(True, render_recalls(hits))


class Remember:
    """Store something the person explicitly asked to be remembered."""

    name = "remember"
    description = (
        "Store something this person explicitly asked you to remember ('remember that I…', 'don't "
        "forget that…'). The point joins their durable knowledge, and recall can find it. Use it "
        "when they ask; facts the conversation merely implied are the digest's job, not this."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "the fact to remember, as a standalone point"},
            "kind": {
                "type": "string",
                "description": "short label for the point: preference, fact, decision, …",
            },
        },
        "required": ["text"],
    }

    def __init__(self, store: CompanionStore, embedder: Embedder, actor: Actor) -> None:
        self._store = store
        self._embedder = embedder
        self._actor = actor

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        text = str(args.get("text") or "").strip()
        if not text:
            return ToolResult(False, "error: text is required")
        shape = refuse_secret_shaped(text)
        if shape is not None:
            return ToolResult(False, f"error: refusing to store text shaped like {shape}")
        kind = str(args.get("kind") or "").strip() or "note"
        try:
            vectors = await self._embedder.embed([text])
            knowledge_id = await asyncio.to_thread(
                self._store.add_knowledge,
                self._actor,
                text,
                kind,
                "user-stated",
                vector=vectors[0] if vectors else None,
            )
        except Exception as e:
            log.exception("remember failed")
            return ToolResult(False, f"error: remember failed: {type(e).__name__}: {e}")
        return ToolResult(True, f"Remembered: {text} (point {knowledge_id[:8]})")
