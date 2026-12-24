"""The inbound adapter as a process: `task telegram` / `airlie telegram`.

One uvicorn server, one FastAPI app, one route: `POST /v1/telegram/webhook`. Telegram calls it with
`X-Telegram-Bot-Api-Secret-Token`; the constant-time compare against the configured secret is the
whole boundary, and a mismatch is a 404 that says nothing about the install. Updates are answered
200 immediately and handled as tasks, so a slow turn never makes Telegram retry the webhook.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import sys
from collections.abc import AsyncIterator, Mapping
from typing import Any

import uvicorn
from fastapi import FastAPI, Request, Response

from airlie.config.schema import AirlieConfig
from airlie.serve.telegram.audio import VoiceNotes
from airlie.serve.telegram.clients import AirlieClient, TelegramBot
from airlie.serve.telegram.errors import TelegramError
from airlie.serve.telegram.handler import Handler, Update
from airlie.serve.telegram.session import bot_token, credential_env, state_path, webhook_secret
from airlie.serve.telegram.store import TelegramStore

log = logging.getLogger("airlie.telegram")
SECRET_HEADER = "x-telegram-bot-api-secret-token"


def parse_update(body: dict[str, Any]) -> Update | None:
    """One Telegram update into the fields the handler branches on, or None when there is nothing
    to do (a channel post, an edited message, a reaction). The boundary parses; the handler trusts."""
    message = body.get("message") or body.get("edited_message")
    callback = body.get("callback_query")
    if callback is not None:
        user = callback.get("from") or {}
        message = callback.get("message") or {}
        return Update(
            telegram_user_id=str(user.get("id", "")),
            chat_id=str((message.get("chat") or {}).get("id", "")),
            callback_id=str(callback.get("id", "")),
            callback_data=str(callback.get("data", "")),
        )
    if message is None:
        return None
    user = message.get("from") or {}
    chat = message.get("chat") or {}
    text = str(message.get("text") or message.get("caption") or "")
    photos = message.get("photo") or []
    voice = message.get("voice") or message.get("audio")
    document = message.get("document")
    return Update(
        telegram_user_id=str(user.get("id", "")),
        chat_id=str(chat.get("id", "")),
        text=text,
        photo_file_id=str(photos[-1].get("file_id", "")) if photos else "",
        voice_file_id=str((voice or {}).get("file_id", "")),
        document_file_id=str((document or {}).get("file_id", "")),
        document_name=str((document or {}).get("file_name", "")),
    )


def create_app(
    cfg: AirlieConfig,
    *,
    env: Mapping[str, str] | None = None,
    bot_transport: Any = None,
    airlie_transport: Any = None,
    store: TelegramStore | None = None,
) -> FastAPI:
    """The webhook app. Transports and the store inject for tests; the CLI leaves them None."""
    creds = credential_env(cfg.telegram, env)
    token = bot_token(cfg.telegram, creds)
    secret = webhook_secret(cfg.telegram, creds)
    state = store or TelegramStore(state_path(cfg))
    bot = TelegramBot(token, transport=bot_transport)
    airlie = AirlieClient(cfg.telegram.serve_url, transport=airlie_transport)
    voice = VoiceNotes(cfg.telegram.audio)
    provisioned = {u.telegram_user_id: u.airlie_user_id for u in cfg.telegram.users}
    handler = Handler(bot=bot, airlie=airlie, store=state, voice=voice, provisioned=provisioned)
    tasks: set[asyncio.Task[None]] = set()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await bot.close()
        await airlie.close()
        state.close()

    app = FastAPI(lifespan=lifespan)

    @app.post("/v1/telegram/webhook")
    async def webhook(request: Request) -> Response:
        supplied = request.headers.get(SECRET_HEADER, "")
        if not secrets.compare_digest(supplied, secret):
            return Response(status_code=404)
        try:
            body = await request.json()
        except ValueError:
            return Response(status_code=400)
        update = parse_update(body if isinstance(body, dict) else {})
        if update is not None and (update.telegram_user_id or update.chat_id):
            task = asyncio.create_task(_handled(handler, update))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        return Response(status_code=200)

    return app


async def _handled(handler: Handler, update: Update) -> None:
    """One update, to its end: a failure is logged, never raised into the task set."""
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
    """What `airlie telegram` runs: fail on a missing secret before the port binds."""
    if not cfg.telegram.users:
        raise TelegramError("telegram.users is empty; provision at least one account first")
    try:
        creds = credential_env(cfg.telegram, env)
        app = create_app(cfg, env=creds)
    except TelegramError as e:
        raise TelegramError(str(e)) from None
    run(app, host=cfg.telegram.host, port=cfg.telegram.port)
