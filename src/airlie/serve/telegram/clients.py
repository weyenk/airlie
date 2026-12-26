"""The two HTTP seams the adapter talks through: the Telegram Bot API, and loopback airlie serve.

Both are plain `httpx.AsyncClient`s with an injected transport so tests drive them without a network.
Nothing here holds business logic: it parses a boundary's reply into a domain result, or raises
`AirlieHTTP` / `TelegramAPI` with what a person needs to see. The token never appears in an error.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from contextvars import ContextVar
from typing import Any

import httpx

log = logging.getLogger("airlie.telegram.clients")
API_BASE = "https://api.telegram.org"

REPLY_TOPIC: ContextVar[tuple[str, int] | None] = ContextVar("telegram_reply_topic", default=None)
"""(chat id, forum topic) of the update being handled. A send to that chat that names no topic lands
there, so no command module can answer outside the topic it was asked in."""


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

    async def send_photo(
        self,
        chat_id: int | str,
        data: bytes,
        *,
        caption: str = "",
        message_thread_id: int | None = None,
    ) -> Any:
        """One picture as multipart sendPhoto: the Bot API takes the file as form data, so this is the
        one method that does not ride `call`'s JSON."""
        payload: dict[str, Any] = {"chat_id": chat_id}
        if caption:
            payload["caption"] = caption
        if message_thread_id:
            payload["message_thread_id"] = message_thread_id
        try:
            response = await self._client.post(
                "/sendPhoto", data=payload, files={"photo": ("image.png", data, "image/png")}
            )
        except httpx.HTTPError as e:
            raise TelegramAPI(f"telegram sendPhoto failed: {type(e).__name__}") from e
        try:
            body = response.json()
        except ValueError as e:
            raise TelegramAPI(f"telegram sendPhoto answered non-JSON ({response.status_code})") from e
        if response.status_code != 200 or not body.get("ok"):
            raise TelegramAPI(f"telegram sendPhoto failed: {body.get('description', response.status_code)}")
        return body.get("result")

    async def send_message(
        self,
        chat_id: int | str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        message_thread_id: int | None = None,
        *,
        business_connection_id: str | None = None,
    ) -> Any:
        """Send as Telegram Markdown. A reply the dialect cannot parse is retried as plain text:
        MarkdownV2 rejects a malformed message whole, and a person should never lose a reply to a
        formatting slip. `message_thread_id` lands the reply in a forum topic; `business_connection_id`
        sends it on behalf of a business account. Both ride the plain retry too."""
        from airlie.serve.telegram.markdown import telegram_markdown

        topic = REPLY_TOPIC.get()
        if not message_thread_id and not business_connection_id and topic and topic[0] == str(chat_id):
            message_thread_id = topic[1]

        def payload(body: str, *, markdown: bool, thread: int | None) -> dict[str, Any]:
            out: dict[str, Any] = {"chat_id": chat_id, "text": body[:4096]}
            if markdown:
                out["parse_mode"] = "MarkdownV2"
            if reply_markup is not None:
                out["reply_markup"] = json.dumps(reply_markup)
            if thread:
                out["message_thread_id"] = thread
            if business_connection_id:
                out["business_connection_id"] = business_connection_id
            return out

        # A thread Telegram no longer knows (a topic closed since the update was sent, or a
        # replayed update) must not cost the reply: drop the thread and send to the chat instead.
        markdown = True
        while True:
            try:
                return await self.call(
                    "sendMessage",
                    **payload(
                        telegram_markdown(text) if markdown else text,
                        markdown=markdown,
                        thread=message_thread_id,
                    ),
                )
            except TelegramAPI as e:
                if "message thread not found" in str(e) and message_thread_id:
                    log.warning("message thread %s not found, sending without it: %s", message_thread_id, e)
                    message_thread_id = None
                elif "can't parse entities" in str(e) and markdown:
                    # The rejected text, so a conversion gap is diagnosable rather than guessed at.
                    log.warning(
                        "markdown rejected, sending plain: %s\nTEXT: %r", e, telegram_markdown(text)[:600]
                    )
                    markdown = False
                else:
                    raise

    async def send_message_draft(
        self,
        chat_id: int | str,
        *,
        draft_id: int,
        text: str,
        can_stop: bool = False,
        message_thread_id: int | None = None,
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
        if message_thread_id:
            payload["message_thread_id"] = message_thread_id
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

    # ---- topics: one thread per forum topic ----

    async def create_forum_topic(
        self,
        chat_id: int | str,
        name: str,
        *,
        icon_color: int | None = None,
        icon_custom_emoji_id: str | None = None,
    ) -> Any:
        """Open a topic in a forum (or a private chat with topic mode); returns the ForumTopic."""
        payload: dict[str, Any] = {"chat_id": chat_id, "name": name}
        if icon_color is not None:
            payload["icon_color"] = icon_color
        if icon_custom_emoji_id:
            payload["icon_custom_emoji_id"] = icon_custom_emoji_id
        return await self.call("createForumTopic", **payload)

    async def edit_forum_topic(
        self,
        chat_id: int | str,
        message_thread_id: int,
        *,
        name: str | None = None,
        icon_custom_emoji_id: str | None = None,
    ) -> Any:
        """Rename or re-icon an existing topic; True on success."""
        payload: dict[str, Any] = {"chat_id": chat_id, "message_thread_id": message_thread_id}
        if name:
            payload["name"] = name
        if icon_custom_emoji_id:
            payload["icon_custom_emoji_id"] = icon_custom_emoji_id
        return await self.call("editForumTopic", **payload)

    # ---- guests: answer a message a guest bot sent on the user's behalf ----

    async def answer_guest_query(self, guest_query_id: str, result: dict[str, Any]) -> Any:
        """Reply to a guest message; returns a SentGuestMessage."""
        return await self.call("answerGuestQuery", guest_query_id=guest_query_id, result=result)

    # ---- inline mode ----

    async def answer_inline_query(
        self,
        inline_query_id: str,
        results: list[dict[str, Any]],
        *,
        cache_time: int | None = None,
        next_offset: str | None = None,
        is_personal: bool | None = None,
    ) -> Any:
        """Answer an inline query with up to 50 results; True on success."""
        payload: dict[str, Any] = {"inline_query_id": inline_query_id, "results": results}
        if cache_time is not None:
            payload["cache_time"] = cache_time
        if next_offset:
            payload["next_offset"] = next_offset
        if is_personal is not None:
            payload["is_personal"] = is_personal
        return await self.call("answerInlineQuery", **payload)

    # ---- rich messages ----

    async def send_rich_message(
        self,
        chat_id: int | str,
        rich_message: dict[str, Any],
        *,
        message_thread_id: int | None = None,
        business_connection_id: str | None = None,
        reply_markup: dict[str, Any] | None = None,
    ) -> Any:
        """Send a rich message (Telegram's block-based rich text); returns the sent Message."""
        payload: dict[str, Any] = {"chat_id": chat_id, "rich_message": rich_message}
        if message_thread_id is not None:
            payload["message_thread_id"] = message_thread_id
        if business_connection_id:
            payload["business_connection_id"] = business_connection_id
        if reply_markup is not None:
            payload["reply_markup"] = json.dumps(reply_markup)
        return await self.call("sendRichMessage", **payload)

    # ---- managed bots: tokens are credentials — stored by the caller, never logged ----

    async def get_managed_bot_token(self, user_id: int) -> Any:
        """The token of a managed bot, as a String."""
        return await self.call("getManagedBotToken", user_id=user_id)

    async def replace_managed_bot_token(self, user_id: int) -> Any:
        """Revoke a managed bot's token and return the new one, as a String."""
        return await self.call("replaceManagedBotToken", user_id=user_id)

    async def set_managed_bot_access_settings(
        self, user_id: int, *, is_access_restricted: bool, added_user_ids: list[int] | None = None
    ) -> Any:
        """Restrict (or open) who may use the managed bot; True on success."""
        payload: dict[str, Any] = {"user_id": user_id, "is_access_restricted": is_access_restricted}
        if added_user_ids is not None:
            payload["added_user_ids"] = added_user_ids
        return await self.call("setManagedBotAccessSettings", **payload)

    # ---- business chats: act on behalf of a connected business account ----

    async def read_business_message(self, business_connection_id: str, chat_id: int, message_id: int) -> Any:
        """Mark an incoming business message read for the account; True on success."""
        return await self.call(
            "readBusinessMessage",
            business_connection_id=business_connection_id,
            chat_id=chat_id,
            message_id=message_id,
        )

    async def delete_business_messages(self, business_connection_id: str, message_ids: list[int]) -> Any:
        """Delete 1-100 messages on behalf of the account; True on success."""
        return await self.call(
            "deleteBusinessMessages", business_connection_id=business_connection_id, message_ids=message_ids
        )

    # ---- the bot's own menu button ----

    async def set_chat_menu_button(
        self, *, chat_id: int | None = None, menu_button: dict[str, Any] | None = None
    ) -> Any:
        """Set the menu button for one private chat, or the default when chat_id is unset."""
        payload: dict[str, Any] = {}
        if chat_id is not None:
            payload["chat_id"] = chat_id
        if menu_button is not None:
            payload["menu_button"] = menu_button
        return await self.call("setChatMenuButton", **payload)

    async def get_me(self) -> dict[str, Any]:
        result = await self.call("getMe")
        return result if isinstance(result, dict) else {}

    async def edit_inline_message(self, inline_message_id: str, text: str) -> None:
        """Replace an inline or guest answer's text, as Markdown when Telegram will take it."""
        try:
            await self.call(
                "editMessageText",
                inline_message_id=inline_message_id,
                rich_message={"markdown": text[:32768]},
            )
        except TelegramAPI as e:
            log.warning("rich edit refused, editing as plain text: %s", e)
            await self.call("editMessageText", inline_message_id=inline_message_id, text=text[:4096])

    async def get_updates(self, *, offset: int | None = None, timeout: int = 30) -> list[Any]:
        """One long-poll. `offset` acknowledges everything up to it, so a restart resumes rather than
        replays. The client's own timeout must outlast `timeout` or every idle poll would look failed.

        `allowed_updates` is an allowlist, so a type left out is never delivered: the Stop button on a
        streamed draft arrives as `stopped_message_generation` and would be silently dropped otherwise,
        and so would every AI-agent kind — guests, inline queries, managed bots, business chats.
        """
        payload: dict[str, Any] = {
            "timeout": timeout,
            "allowed_updates": [
                "message",
                "edited_message",
                "callback_query",
                "stopped_message_generation",
                "guest_message",
                "inline_query",
                "chosen_inline_result",
                "managed_bot",
                "business_connection",
                "business_message",
                "edited_business_message",
                "deleted_business_messages",
            ],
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
        self.base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(base_url=self.base_url, transport=transport, timeout=600.0)

    async def request(self, method: str, path: str, token: str | None, body: Any = None) -> Any:
        # No token means an unauthenticated route (the pairing exchange); an empty Bearer would be
        # rejected by httpx before the request ever left.
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        # A bytes body is an upload: the uploads route streams the raw bytes, so they go as content,
        # never as JSON for httpx to encode.
        payload: dict[str, Any] = {"json": body}
        if isinstance(body, (bytes, bytearray)):
            payload = {"content": bytes(body)}
        try:
            response = await self._client.request(method, path, headers=headers, **payload)
        except httpx.HTTPError as e:
            raise AirlieHTTP(0, f"{type(e).__name__}: could not reach airlie serve") from e
        if response.status_code >= 400:
            raise AirlieHTTP(response.status_code, response.text)
        return response.json() if response.content else None

    async def get_bytes(self, path: str, token: str | None) -> bytes:
        """A binary answer (an uploaded picture): the body as bytes, the same 4xx seam as `request`."""
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            response = await self._client.get(path, headers=headers)
        except httpx.HTTPError as e:
            raise AirlieHTTP(0, f"{type(e).__name__}: could not reach airlie serve") from e
        if response.status_code >= 400:
            raise AirlieHTTP(response.status_code, response.text)
        return response.content

    async def stream(self, path: str, token: str, body: Any) -> AsyncIterator[dict[str, Any]]:
        """POST that answers as an SSE stream: each `data:` line is one JSON event. The stream ends at
        `[DONE]`; a connection cut mid-stream ends it without one (the caller treats that as a cut)."""
        headers = {"Authorization": f"Bearer {token}", "Accept": "text/event-stream"}
        # A cut connection or a malformed event is the seam's failure, not the caller's: both become
        # AirlieHTTP so every turn path that catches it degrades the same way.
        try:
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
                    try:
                        yield json.loads(payload)
                    except ValueError as e:
                        raise AirlieHTTP(response.status_code, f"malformed SSE line: {line[:80]}") from e
        except httpx.HTTPError as e:
            raise AirlieHTTP(0, f"{type(e).__name__}: stream cut") from e

    async def close(self) -> None:
        await self._client.aclose()
