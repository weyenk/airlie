"""The inbound adapter as a process: `task telegram` / `airlie telegram`.

Two transports, one handler. The default is **polling**: the adapter calls `getUpdates` outbound and
needs no public URL, which is what a server behind a NAT or firewall wants (the shape Qwen Code's own
telegram channel uses). A webhook is available when `telegram.public_url` is set: Telegram then calls
`POST /v1/telegram/webhook` with `X-Telegram-Bot-Api-Secret-Token`, and the constant-time compare
against the configured secret is the whole boundary. Either way an update is handled as a task, so a
slow turn never blocks the next one.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import signal
import sys
from collections.abc import AsyncIterator, Mapping
from typing import Any

import uvicorn
from fastapi import FastAPI, Request, Response

from airlie.companion.store import CompanionStore, open_companion
from airlie.config.schema import AirlieConfig
from airlie.serve.telegram import managed, miniapp
from airlie.serve.telegram.audio import VoiceNotes
from airlie.serve.telegram.clients import AirlieClient, TelegramBot
from airlie.serve.telegram.errors import TelegramError
from airlie.serve.telegram.handler import Handler, Update
from airlie.serve.telegram.polling import poll_updates
from airlie.serve.telegram.session import bot_token, credential_env, state_path, webhook_secret
from airlie.serve.telegram.store import TelegramStore

log = logging.getLogger("airlie.telegram")
_COMPANION_UNSET: Any = object()
"""Sentinel for `create_app(companion=...)`: unset opens from cfg, an explicit None disables."""
SECRET_HEADER = "x-telegram-bot-api-secret-token"
POLL_TIMEOUT_S = 30
"""Long-poll seconds per `getUpdates` call: Telegram holds the connection this long before answering empty."""


def _message_fields(message: dict[str, Any]) -> dict[str, Any]:
    """The Update fields every Message-shaped update carries: who sent it, what it says, and where it
    landed — topic, reply, web app data, business connection. The boundary parses; the handler trusts."""
    user = message.get("from") or {}
    chat = message.get("chat") or {}
    text = str(message.get("text") or message.get("caption") or "")
    photos = message.get("photo") or []
    voice = message.get("voice")
    audio = message.get("audio") or {}
    document = message.get("document")
    topic = message.get("forum_topic_created") or message.get("forum_topic_edited") or {}
    replied = message.get("reply_to_message") or {}
    return {
        "telegram_user_id": str(user.get("id", "")),
        "chat_id": str(chat.get("id", "")),
        "chat_type": str(chat.get("type", "")),
        "text": text,
        "photo_file_id": str(photos[-1].get("file_id", "")) if photos else "",
        "voice_file_id": str((voice or audio).get("file_id", "")),
        # A recorded voice note is always OGG/Opus and has no name; an audio file is whatever was sent.
        "voice_name": "voice.ogg" if voice else str(audio.get("file_name", "")),
        "document_file_id": str((document or {}).get("file_id", "")),
        "document_name": str((document or {}).get("file_name", "")),
        "message_thread_id": int(message.get("message_thread_id") or 0),
        "is_topic_message": bool(message.get("is_topic_message", False)),
        "topic_name": str(topic.get("name", "")),
        "topic_service": "forum_topic_created" in message or "forum_topic_edited" in message,
        "sender_is_bot": bool(user.get("is_bot", False)),
        "sender_username": str(user.get("username", "")),
        "reply_to_message_id": int(replied.get("message_id", 0) or 0),
        "via_bot": str((message.get("via_bot") or {}).get("username", "")),
        "reply_to_text": str(replied.get("text") or replied.get("caption") or ""),
        "reply_to_sender_username": str((replied.get("from") or {}).get("username", "")),
        "message_id": int(message.get("message_id") or 0),
        "business_connection_id": str(message.get("business_connection_id", "")),
    }


def _message_update(message: dict[str, Any], kind: str = "message", **extra: Any) -> Update:
    """One Message-shaped update into an Update: the who/what/where fields from `_message_fields`, the
    kind, and whatever the branch adds (a guest query id). The two required ids go in explicitly, so a
    malformed message fails here rather than becoming an Update with empty ids."""
    fields = _message_fields(message)
    fields.update(extra)
    return Update(
        kind=kind,
        telegram_user_id=fields.pop("telegram_user_id"),
        chat_id=fields.pop("chat_id"),
        **fields,
    )


def parse_update(body: dict[str, Any]) -> Update | None:
    """One Telegram update into the fields the handler branches on, or None when there is nothing
    to do (a channel post, a reaction). The boundary parses; the handler trusts."""
    stopped = body.get("stopped_message_generation")
    if stopped is not None:
        # The Stop button under a streamed preview. It carries a chat and a draft id and no message, and
        # drafts exist in private chats — so the chat id is the person's own id.
        chat_id = str((stopped.get("chat") or {}).get("id", ""))
        return Update(
            telegram_user_id=chat_id,
            chat_id=chat_id,
            stopped_draft_id=int(stopped.get("draft_id", 0) or 0),
        )
    guest = body.get("guest_message")
    if guest is not None:
        # A guest message is a Message of its own: the guest_query_id on it is what answerGuestQuery
        # answers, and the from/chat are the guest's.
        return _message_update(guest, "guest_message", guest_query_id=str(guest.get("guest_query_id", "")))
    inline = body.get("inline_query")
    if inline is not None:
        # An inline query has no chat: the user asking is the actor, the chat id stays empty.
        return Update(
            kind="inline_query",
            telegram_user_id=str((inline.get("from") or {}).get("id", "")),
            chat_id="",
            inline_query_id=str(inline.get("id", "")),
            inline_query_text=str(inline.get("query", "")),
            inline_query_offset=str(inline.get("offset", "")),
        )
    chosen = body.get("chosen_inline_result")
    if chosen is not None:
        return Update(
            kind="chosen_inline_result",
            telegram_user_id=str((chosen.get("from") or {}).get("id", "")),
            chat_id="",
            inline_message_id=str(chosen.get("inline_message_id", "")),
            chosen_result_id=str(chosen.get("result_id", "")),
        )
    managed = body.get("managed_bot")
    if managed is not None:
        # The person who created the managed bot is the account it acts for; no chat until it speaks.
        # The update's bot object carries the bot's own id and username: the id is what the managed-
        # bot token methods ask for (passing the owner's id earns "user is not a bot").
        managed_bot = managed.get("bot") or {}
        return Update(
            kind="managed_bot",
            telegram_user_id=str((managed.get("user") or {}).get("id", "")),
            chat_id="",
            managed_bot_id=int(managed_bot.get("id", 0) or 0),
            bot_username=str(managed_bot.get("username", "")),
        )
    connection = body.get("business_connection")
    if connection is not None:
        rights = connection.get("rights") or {}
        return Update(
            kind="business_connection",
            telegram_user_id=str((connection.get("user") or {}).get("id", "")),
            chat_id="",
            business_connection_id=str(connection.get("id", "")),
            business_rights={str(name): bool(granted) for name, granted in rights.items()},
            business_enabled=bool(connection.get("is_enabled", True)),
        )
    business = body.get("business_message")
    if business is not None:
        return _message_update(business, "business_message")
    edited_business = body.get("edited_business_message")
    if edited_business is not None:
        return _message_update(edited_business, "edited_business_message")
    deleted = body.get("deleted_business_messages")
    if deleted is not None:
        # Deletions name the chat and the connection, not a person: the user id stays empty.
        return Update(
            kind="deleted_business_messages",
            telegram_user_id="",
            chat_id=str((deleted.get("chat") or {}).get("id", "")),
            business_connection_id=str(deleted.get("business_connection_id", "")),
        )
    message = body.get("message") or body.get("edited_message")
    callback = body.get("callback_query")
    if callback is not None:
        user = callback.get("from") or {}
        message = callback.get("message") or {}
        chat = message.get("chat") or {}
        return Update(
            telegram_user_id=str(user.get("id", "")),
            chat_id=str(chat.get("id", "")),
            chat_type=str(chat.get("type", "")),
            callback_id=str(callback.get("id", "")),
            callback_data=str(callback.get("data", "")),
            message_thread_id=int(message.get("message_thread_id", 0) or 0),
            inline_message_id=str(callback.get("inline_message_id", "")),
        )
    if message is None:
        return None
    if "managed_bot_created" in message:
        # The managed-bot creation receipt rides its own message; routed as a plain textless message
        # it would answer the service message with "Send text, or /help." Its bot object carries the
        # managed bot's id and username, the same pair the update carries.
        created_bot = (message.get("managed_bot_created") or {}).get("bot") or {}
        return _message_update(
            message,
            kind="managed_bot_created",
            managed_bot_id=int(created_bot.get("id", 0) or 0),
            bot_username=str(created_bot.get("username", "")),
        )
    return _message_update(message)


def create_app(
    cfg: AirlieConfig,
    *,
    env: Mapping[str, str] | None = None,
    bot_transport: Any = None,
    airlie_transport: Any = None,
    store: TelegramStore | None = None,
    companion: CompanionStore | None = _COMPANION_UNSET,
    with_webhook: bool = True,
) -> FastAPI:
    """The webhook app. Transports and the store inject for tests; the CLI leaves them None.

    `with_webhook` False serves no route: the process then only polls, which is the shape a server
    behind a NAT runs (no listener to expose). `companion` unset opens the store from
    `cfg.companion`; an injected store (or explicit None) is used as given."""
    creds = credential_env(cfg.telegram, env)
    token = bot_token(cfg.telegram, creds)
    secret = webhook_secret(cfg.telegram, creds) if cfg.telegram.public_url else ""
    state = store or TelegramStore(state_path(cfg))
    if companion is _COMPANION_UNSET:
        companion = open_companion(cfg.companion, creds)
    bot = TelegramBot(token, transport=bot_transport, timeout=cfg.telegram.poll_timeout + 15)
    airlie = AirlieClient(cfg.telegram.serve_url, transport=airlie_transport)
    voice = VoiceNotes(cfg.telegram.audio, creds)
    provisioned = {u.telegram_user_id: u.airlie_user_id for u in cfg.telegram.users}
    handler = Handler(
        bot=bot,
        airlie=airlie,
        store=state,
        voice=voice,
        provisioned=provisioned,
        companion=companion,
        telegram_cfg=cfg.telegram,
    )
    tasks: set[asyncio.Task[None]] = set()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        tasks.add(asyncio.create_task(managed.serve(state, airlie, cfg.telegram.managed)))
        yield
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await bot.close()
        await airlie.close()
        state.close()
        if companion is not None:
            companion.close()

    app = FastAPI(lifespan=lifespan)
    if cfg.telegram.miniapp.enabled:
        # The Mini App backend lives on the webhook app only: it needs the HTTPS origin that hosting
        # one requires, and polling mode has no server to hang routes on.
        miniapp.mount(
            app,
            bot_token=token,
            state=state,
            serve_url=cfg.telegram.serve_url,
            transport=airlie_transport,
        )

    async def dispatch(body: dict[str, Any]) -> bool:
        """One raw update into the handler, as its own task. False means there was nothing to do."""
        update = parse_update(body)
        if update is None or not (update.telegram_user_id or update.chat_id):
            return False
        task = asyncio.create_task(_handled(handler, update))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return True

    if with_webhook:

        @app.post("/v1/telegram/webhook")
        async def webhook(request: Request) -> Response:
            supplied = request.headers.get(SECRET_HEADER, "")
            if not secrets.compare_digest(supplied, secret):
                return Response(status_code=404)
            try:
                body = await request.json()
            except ValueError:
                return Response(status_code=400)
            await dispatch(body if isinstance(body, dict) else {})
            return Response(status_code=200)

    return app


def _configure_logging() -> None:
    """The adapter is a daemon: its log is the only window into what updates arrived and what each
    became, so the level is set here rather than left to whoever launches the process. httpx and
    httpcore log request URLs at INFO, and a Bot API URL carries the token: their level is pinned
    to WARNING so the token never reaches the log."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


async def run_polling(cfg: AirlieConfig, *, env: dict[str, str] | None = None) -> None:
    """The polling process: no listener, no public URL, outbound `getUpdates` only."""
    _configure_logging()
    creds = credential_env(cfg.telegram, env)
    token = bot_token(cfg.telegram, creds)
    state = TelegramStore(state_path(cfg))
    companion = open_companion(cfg.companion, creds)
    bot = TelegramBot(token, timeout=cfg.telegram.poll_timeout + 15)
    airlie = AirlieClient(cfg.telegram.serve_url)
    provisioned = {u.telegram_user_id: u.airlie_user_id for u in cfg.telegram.users}
    handler = Handler(
        bot=bot,
        airlie=airlie,
        store=state,
        voice=VoiceNotes(cfg.telegram.audio, creds),
        provisioned=provisioned,
        companion=companion,
        telegram_cfg=cfg.telegram,
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    log.info(
        "airlie telegram polling (serve %s; %d provisioned user%s)",
        cfg.telegram.serve_url,
        len(provisioned),
        "" if len(provisioned) == 1 else "s",
    )
    managing = asyncio.create_task(managed.serve(state, airlie, cfg.telegram.managed))
    try:
        await poll_updates(
            bot,
            lambda body: dispatch_raw(handler, body),
            timeout=cfg.telegram.poll_timeout,
            stop=stop,
        )
    finally:
        managing.cancel()
        await asyncio.gather(managing, return_exceptions=True)
        await bot.close()
        await airlie.close()
        state.close()
        if companion is not None:
            companion.close()


async def dispatch_raw(handler: Handler, body: dict[str, Any]) -> None:
    """One raw update from a poll into the handler: the same parse the webhook route does."""
    update = parse_update(body)
    if update is not None and (update.telegram_user_id or update.chat_id):
        await _handled(handler, update)


async def _handled(handler: Handler, update: Update) -> None:
    """One update, to its end: a failure is logged, never raised into the task set.

    The kind and chats ride along at info level: a command that answers, or a handler that sends
    nothing on purpose, leaves no other trace, and a person reporting "nothing happened" needs the
    log to say what arrived and where."""
    log.info("update kind=%s chat=%s user=%s", update.kind, update.chat_id, update.telegram_user_id)
    try:
        await handler.handle(update)
    except Exception:
        log.exception("update failed")


class TelegramServer(uvicorn.Server):
    """Plain uvicorn server: the adapter holds no feed or turn state of its own to close."""

    def __init__(self, app: FastAPI, **options: Any) -> None:
        super().__init__(uvicorn.Config(app, **options))


def run(app: FastAPI, *, host: str, port: int) -> None:
    server = TelegramServer(app, host=host, port=port, log_level="info", proxy_headers=False)
    with contextlib.suppress(KeyboardInterrupt):
        server.run()
    if not server.started:
        sys.exit(1)


def run_telegram(cfg: AirlieConfig, *, env: dict[str, str] | None = None) -> None:
    """What `airlie telegram` runs: poll unless `telegram.public_url` asks for a webhook."""
    if not cfg.telegram.users:
        raise TelegramError("telegram.users is empty; provision at least one account first")
    creds = credential_env(cfg.telegram, env)
    bot_token(cfg.telegram, creds)  # fail on a missing token before anything binds
    if cfg.telegram.public_url:
        webhook_secret(cfg.telegram, creds)
        run(create_app(cfg, env=creds), host=cfg.telegram.host, port=cfg.telegram.port)
    else:
        asyncio.run(run_polling(cfg, env=dict(creds)))
