"""The two HTTP seams the adapter talks through: the Telegram Bot API, and loopback airlie serve.

Both are plain `httpx.AsyncClient`s with an injected transport so tests drive them without a network.
Nothing here holds business logic: it parses a boundary's reply into a domain result, or raises
`AirlieHTTP` / `TelegramAPI` with what a person needs to see. The token never appears in an error.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx

log = logging.getLogger("airlie.telegram.clients")
API_BASE = "https://api.telegram.org"


class TelegramAPI(RuntimeError):
    """The Bot API answered with ok: false, or the call could not be made."""


class AirlieHTTP(RuntimeError):
    """airlie serve answered with a non-2xx. `status` and `body` are what the caller branches on."""

    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"airlie serve answered {status}: {body[:200]}")
        self.status = status
        self.body = body


class TelegramBot:
    """Outbound calls to api.telegram.org for one bot token."""

    def __init__(
        self,
        token: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._token = token
        # `timeout` is the httpx ceiling; a long poll must be allowed to hold past the Bot API's own
        # `timeout` argument or every idle poll would be cut off and read as a failure.
        self._client = httpx.AsyncClient(
            base_url=f"{API_BASE}/bot{token}", transport=transport, timeout=timeout
        )

    async def call(self, method: str, **payload: Any) -> Any:
        """One Bot API method. `ok: false` or a transport failure raises TelegramAPI naming the method
        and its description, never the token (it lives in the URL, which no error text carries)."""
        try:
            response = await self._client.post(f"/{method}", json=payload)
        except httpx.HTTPError as e:
            raise TelegramAPI(f"telegram {method} failed: {type(e).__name__}") from e
        try:
            data = response.json()
        except ValueError as e:
            raise TelegramAPI(f"telegram {method} answered non-JSON ({response.status_code})") from e
        if response.status_code != 200 or not data.get("ok"):
            raise TelegramAPI(f"telegram {method} failed: {data.get('description', response.status_code)}")
        return data.get("result")

    async def send_message(
        self,
        chat_id: int | str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        message_thread_id: int = 0,
    ) -> Any:
        """Send as Telegram Markdown. A reply the dialect cannot parse is retried as plain text:
        MarkdownV2 rejects a malformed message whole, and a person should never lose a reply to a
        formatting slip. `message_thread_id` routes the reply into a forum topic; 0 (unset) means
        the chat's default thread."""
        from airlie.serve.telegram.markdown import telegram_markdown

        payload: dict[str, Any] = {"chat_id": chat_id, "text": telegram_markdown(text)[:4096]}
        payload["parse_mode"] = "MarkdownV2"
        if reply_markup is not None:
            payload["reply_markup"] = json.dumps(reply_markup)
        if message_thread_id:
            payload["message_thread_id"] = message_thread_id
        try:
            return await self.call("sendMessage", **payload)
        except TelegramAPI as e:
            if "can't parse entities" not in str(e):
                raise
            # The rejected text, so a conversion gap is diagnosable rather than guessed at.
            log.warning("markdown rejected, sending plain: %s\nTEXT: %r", e, payload["text"][:600])
            plain: dict[str, Any] = {"chat_id": chat_id, "text": text[:4096]}
            if reply_markup is not None:
                plain["reply_markup"] = json.dumps(reply_markup)
            if message_thread_id:
                plain["message_thread_id"] = message_thread_id
            return await self.call("sendMessage", **plain)

    async def send_message_draft(
        self, chat_id: int | str, *, draft_id: int, text: str, can_stop: bool = False
    ) -> None:
        """One streamed preview of a reply that is still being written.

        Telegram animates updates that share a ``draft_id`` and drops the preview once the bot sends the
        real message, so this is a preview and never a second copy: the caller still has to
        ``send_message`` the finished text. Empty ``text`` shows the "Thinking…" placeholder.

        Plain text on purpose — a half-written MarkdownV2 message (an unclosed code fence, a stray ``_``)
        is refused whole, and a preview is not worth losing an answer over; the final send carries the
        formatting. ``can_stop`` puts a Stop button on the preview, which comes back as a
        ``stopped_message_generation`` update. Drafts exist in private chats only, so a refusal is the
        caller's to fall back on, not this method's.
        """
        payload: dict[str, Any] = {"chat_id": chat_id, "draft_id": draft_id, "text": text[:4096]}
        if can_stop:
            payload["can_stop"] = True
        await self.call("sendMessageDraft", **payload)

    async def send_chat_action(
        self, chat_id: int | str, action: str = "typing", message_thread_id: int = 0
    ) -> None:
        payload: dict[str, Any] = {"chat_id": chat_id, "action": action}
        if message_thread_id:
            payload["message_thread_id"] = message_thread_id
        await self.call("sendChatAction", **payload)

    async def answer_callback(self, callback_query_id: str, text: str | None = None) -> None:
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text is not None:
            payload["text"] = text[:200]
        await self.call("answerCallbackQuery", **payload)

    async def get_updates(self, *, offset: int | None = None, timeout: int = 30) -> list[Any]:
        """One long-poll. `offset` acknowledges everything up to it, so a restart resumes rather than
        replays. The client's own timeout must outlast `timeout` or every idle poll would look failed.

        `allowed_updates` is an allowlist, so a type left out is never delivered: the Stop button on a
        streamed draft arrives as `stopped_message_generation` and would be silently dropped otherwise.
        """
        payload: dict[str, Any] = {
            "timeout": timeout,
            "allowed_updates": ["message", "callback_query", "stopped_message_generation"],
        }
        if offset is not None:
            payload["offset"] = offset
        result = await self.call("getUpdates", **payload)
        return list(result) if isinstance(result, list) else []

    async def get_file(self, file_id: str) -> dict[str, Any]:
        result = await self.call("getFile", file_id=file_id)
        assert isinstance(result, dict)
        return result

    async def download_file(self, file_path: str) -> bytes:
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.get(f"{API_BASE}/file/bot{self._token}/{file_path}")
            if response.status_code != 200:
                raise TelegramAPI(f"telegram file download failed ({response.status_code})")
            return response.read()

    async def close(self) -> None:
        await self._client.aclose()


class AirlieClient:
    """Loopback calls to `task serve` as one linked person: the Bearer token is their per-user credential."""

    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._client = httpx.AsyncClient(base_url=base_url.rstrip("/"), transport=transport, timeout=600.0)

    async def request(self, method: str, path: str, token: str | None, body: Any = None) -> Any:
        # No token means an unauthenticated route (the pairing exchange); an empty Bearer would be
        # rejected by httpx before the request ever left.
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            response = await self._client.request(method, path, json=body, headers=headers)
        except httpx.HTTPError as e:
            raise AirlieHTTP(0, f"{type(e).__name__}: could not reach airlie serve") from e
        if response.status_code >= 400:
            raise AirlieHTTP(response.status_code, response.text)
        return response.json() if response.content else None

    async def stream(self, path: str, token: str, body: Any) -> AsyncIterator[dict[str, Any]]:
        """POST that answers as an SSE stream: each `data:` line is one JSON event. The stream ends at
        `[DONE]`; a connection cut mid-stream ends it without one (the caller treats that as a cut)."""
        headers = {"Authorization": f"Bearer {token}", "Accept": "text/event-stream"}
        async with self._client.stream("POST", path, json=body, headers=headers) as response:
            if response.status_code >= 400:
                text = (await response.aread()).decode("utf-8", errors="replace")
                raise AirlieHTTP(response.status_code, text)
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    return
                yield json.loads(payload)

    async def close(self) -> None:
        await self._client.aclose()
