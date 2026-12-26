"""The chunks of a chat turn, kept for the client that comes back: what it missed, then what comes next.

A turn outlives the connection it began on (`chat.turn`'s driver keeps going when its reader is gone), so the
person can leave the page and return to a reply still being written. `_Run.emit` mirrors each chunk here as it
queues it, and `GET /v1/airlie/chat/threads/{id}/stream` replays from the first one and follows until the turn
closes it. The AI SDK resumes by replay, so a follower needs the whole turn from its `start` chunk; two tabs
can follow one turn.

Like the queue it mirrors, its size is bounded by the turn (`max_steps` replies of at most `max_tokens`), not
by how long a client takes to read, and it is dropped when the turn ends."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator


class Replay:
    """The chunks of one turn, and the way to read them from the first while the turn runs."""

    def __init__(self) -> None:
        self._chunks: list[str] = []
        self._closed = False
        self._wrote = asyncio.Event()

    def append(self, chunk: str) -> None:
        if self._closed:  # a chunk after the turn's end is a bug, not a tail to hold on to
            return
        self._chunks.append(chunk)
        self._wrote.set()

    def close(self) -> None:
        """The turn is over: a follower reads what is left of it and stops."""
        self._closed = True
        self._wrote.set()

    async def follow(self) -> AsyncIterator[str]:
        """Every chunk from the first, then each as it arrives, until the turn closed. A follower that arrives
        after the close still gets the whole turn."""
        i = 0
        while True:
            if i < len(self._chunks):
                chunk = self._chunks[i]
                i += 1
                yield chunk
                continue
            if self._closed:
                return
            self._wrote.clear()  # set again by the next append, or by the close
            if len(self._chunks) > i or self._closed:  # it moved while the yield above was awaited
                continue
            await self._wrote.wait()
