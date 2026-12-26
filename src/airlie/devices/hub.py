"""Live Mac connections. A device dials out; the server never dials the Mac."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import WebSocket

Chunk = Callable[[str], Awaitable[None]]


class DeviceHub:
    def __init__(self) -> None:
        self._sockets: dict[str, WebSocket] = {}
        self._lock = asyncio.Lock()
        self._waiting: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._chunks: dict[str, Chunk] = {}
        self.repos: dict[str, list[dict[str, str]]] = {}
        self._online = asyncio.Event()

    def online(self, device_id: str) -> bool:
        return device_id in self._sockets

    async def attach(self, device_id: str, socket: WebSocket) -> None:
        async with self._lock:
            old = self._sockets.get(device_id)
            self._sockets[device_id] = socket
        self._online.set()
        if old is not None and old is not socket:
            await old.close()

    async def detach(self, device_id: str, socket: WebSocket) -> None:
        async with self._lock:
            if self._sockets.get(device_id) is socket:
                del self._sockets[device_id]
        if not self._sockets:
            self._online.clear()

    def note(self, device_id: str, message: dict[str, Any]) -> None:
        """Take a message from the Mac: its repository list, a piece of output, or an operation's result."""
        if message.get("type") == "status":
            repos = message.get("repos") or []
            self.repos[device_id] = [r for r in repos if isinstance(r, dict)]
            return
        op_id = str(message.get("id") or "")
        if message.get("type") == "chunk" and op_id in self._chunks:
            text = str(message.get("text") or "")
            chunk = self._chunks[op_id]

            async def forward() -> None:
                await chunk(text)

            asyncio.get_running_loop().create_task(forward())
            return
        if message.get("type") == "result" and op_id in self._waiting:
            fut = self._waiting[op_id]
            if not fut.done():
                fut.set_result(message)

    async def send(self, device_id: str, message: dict[str, Any]) -> bool:
        socket = self._sockets.get(device_id)
        if socket is None:
            return False
        await socket.send_json(message)
        return True

    async def call(
        self,
        device_id: str,
        message: dict[str, Any],
        *,
        on_chunk: Chunk | None = None,
        timeout_s: float = 180.0,
    ) -> dict[str, Any]:
        """Send one operation and wait for its result. If the Mac drops, the same id is sent again after it
        reconnects, and the Mac returns the journaled result instead of running it twice."""
        op_id = str(message.get("id") or uuid.uuid4().hex)
        message = {**message, "id": op_id, "type": "op"}
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._waiting[op_id] = fut
        if on_chunk is not None:
            self._chunks[op_id] = on_chunk
        try:
            deadline = loop.time() + timeout_s
            sent = False
            while not fut.done():
                if not self.online(device_id):
                    sent = False  # send the same id again once the Mac is back
                elif not sent:
                    await self.send(device_id, message)
                    sent = True
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return {"ok": False, "error": "the Mac did not answer", "output": "", "id": op_id}
                try:
                    return await asyncio.wait_for(asyncio.shield(fut), timeout=min(2.0, remaining))
                except TimeoutError:
                    continue
            return fut.result()
        finally:
            self._waiting.pop(op_id, None)
            self._chunks.pop(op_id, None)
