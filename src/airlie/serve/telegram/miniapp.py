"""The Mini App seam: the page a bot's menu button opens, the two endpoints it calls, and the
allowlist for what a Mini App may send back.

The page carries no secret: it reads `Telegram.WebApp.initData` at run time and POSTs it to the
backend — in the request body, never a query parameter, which every access log between here and
Telegram would record, and initData carries a hash valid for a day. The backend checks it against
the bot token with Telegram's own algorithm (core.telegram.org/bots/webapps) before answering — the
hash compared in constant time, `auth_date` refused past a day. initData and every token stay out
of logs, responses and the page: a refusal names a reason, never the data.
What a Mini App sends back (`web_app_data`) is arbitrary client text, so it selects one of three
canned answers and never runs a command, reaches a shell, or carries anything the adapter acts on.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import urllib.parse
import uuid
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from airlie.serve.telegram.clients import AirlieClient, AirlieHTTP

if TYPE_CHECKING:  # the handler owns Update; importing it at run time would close the loop once
    from airlie.serve.telegram.clients import TelegramBot
    from airlie.serve.telegram.handler import Update  # the dispatcher wires this module into handler
    from airlie.serve.telegram.store import Account, TelegramStore

log = logging.getLogger("airlie.telegram.miniapp")

AUTH_MAX_AGE_S = 86400
"""Telegram's own freshness window for initData: an auth_date older than a day is refused."""

WEB_APP_NOTICE = "The mini app accepts only /help, /me and /agents."

_serve: AirlieClient | None = None
"""The loopback client `mount` installed: the routes and `handle_web_app_data` list agents through
it, so the account token and the fake-transport injection travel together. None before a mount:
nothing is fetched from an address nobody configured."""


def validate_init_data(bot_token: str, raw_query: str) -> tuple[bool, dict[str, str], str]:
    """Check a Mini App's initData: (ok, fields, reason).

    The algorithm is Telegram's own (core.telegram.org/bots/webapps): secret_key = HMAC-SHA256
    (key=b"WebAppData", msg=bot_token); data_check_string = every field except `hash`, each as
    key=value, sorted, joined with line feeds; hash = the hex HMAC-SHA256 of that string under
    secret_key. The compare is constant-time (`hmac.compare_digest`), and `auth_date` must be within
    AUTH_MAX_AGE_S of now. The reason names the failure and never carries the data."""
    if not bot_token:
        return False, {}, "no bot token configured"
    pairs = urllib.parse.parse_qsl(raw_query, keep_blank_values=True)
    fields = {key: value for key, value in pairs if key != "hash"}
    received = dict(pairs).get("hash", "")
    if not received:
        return False, fields, "no hash in initData"
    check_string = "\n".join(sorted(f"{key}={value}" for key, value in fields.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret_key, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received):
        return False, fields, "hash does not match"
    try:
        auth_date = int(fields.get("auth_date", ""))
    except ValueError:
        return False, fields, "no usable auth_date"
    if time.time() - auth_date > AUTH_MAX_AGE_S:
        return False, fields, "auth_date is too old"
    return True, fields, ""


def page_html() -> str:
    """The Mini App page itself: one self-contained document — inline CSS, no external assets, no
    embedded secret. It reads `Telegram.WebApp.initData` at run time and sends it to the two checked
    endpoints; what comes back is the person's own identity and agent names, rendered in place."""
    return """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>airlie mini app</title>
<style>
  :root { color-scheme: light dark; }
  body { font-family: system-ui, sans-serif; margin: 0; padding: 16px; }
  main { max-width: 480px; margin: 0 auto; }
  h1 { font-size: 1.3em; margin: 8px 0; }
  h2 { font-size: 1em; margin: 16px 0 4px; opacity: 0.7; }
  p, li { line-height: 1.5; }
  ul { margin: 4px 0; padding-left: 20px; }
</style>
</head>
<body>
<main>
<h1>airlie</h1>
<p id="who">…</p>
<h2>Agents</h2>
<ul id="agents"></ul>
</main>
<script>
(function () {
  var webapp = window.Telegram && window.Telegram.WebApp;
  if (webapp) { webapp.ready(); webapp.expand(); }
  var initData = webapp ? webapp.initData : "";
  function post(path, show) {
    fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ initData: initData })
    })
      .then(function (r) { return r.json().then(function (j) { show(r.ok, j); }); })
      .catch(function () { show(false, { error: "could not reach the adapter" }); });
  }
  post("/v1/telegram/miniapp/me", function (ok, me) {
    var who = document.getElementById("who");
    if (!ok) { who.textContent = me.error || "refused"; return; }
    who.textContent = "Telegram user " + me.telegram_user_id +
      (me.linked ? "" : " — not linked to airlie");
  });
  post("/v1/telegram/miniapp/agents", function (ok, agents) {
    var list = document.getElementById("agents");
    if (!ok) { list.textContent = agents.error || "refused"; return; }
    list.innerHTML = "";
    agents.forEach(function (name) {
      var li = document.createElement("li");
      li.textContent = name;
      list.appendChild(li);
    });
  });
})();
</script>
</body>
</html>"""


def menu_button(url: str) -> dict[str, Any]:
    """A MenuButtonWebApp for setChatMenuButton: the bot's menu button opens the Mini App at url."""
    return {"type": "web_app", "text": "airlie", "web_app": {"url": url}}


def mount(
    app: FastAPI,
    *,
    bot_token: str,
    state: TelegramStore,
    serve_url: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """Register the Mini App routes on `app`: the page, `/me` and `/agents`.

    `bot_token` signs the initData checks and never leaves this module; `state` answers "is this
    person linked"; `serve_url` is where `/v1/agents` is fetched from, as the linked person (their
    own token, never a shared key). `transport` injects a fake for tests, as `create_app` does."""
    global _serve
    client = AirlieClient(serve_url, transport=transport)
    _serve = client

    @app.get("/v1/telegram/miniapp")
    async def miniapp_page() -> HTMLResponse:
        return HTMLResponse(page_html())

    @app.post("/v1/telegram/miniapp/me")
    async def miniapp_me(request: Request) -> Any:
        ok, fields, reason = await _checked(request, bot_token)
        if not ok:
            return JSONResponse({"error": reason}, status_code=403)
        user_id = _user_id(fields)
        if user_id is None:
            return JSONResponse({"error": "no user in initData"}, status_code=403)
        return {"telegram_user_id": user_id, "linked": state.account(user_id) is not None}

    @app.post("/v1/telegram/miniapp/agents")
    async def miniapp_agents(request: Request) -> Any:
        ok, fields, reason = await _checked(request, bot_token)
        if not ok:
            return JSONResponse({"error": reason}, status_code=403)
        user_id = _user_id(fields)
        account = state.account(user_id) if user_id is not None else None
        if account is None:
            return JSONResponse({"error": "not linked"}, status_code=403)
        try:
            rows = await client.request("GET", "/v1/agents", account.airlie_token)
        except AirlieHTTP as e:
            log.warning("mini app could not fetch agents: %s", e)
            return JSONResponse({"error": "could not reach airlie serve"}, status_code=502)
        assert isinstance(rows, list)
        return [str(row.get("name", "")) for row in rows]


async def _checked(request: Request, bot_token: str) -> tuple[bool, dict[str, str], str]:
    """initData from the JSON body, checked against the bot token. The body and not the URL is where
    initData rides: a query parameter would land in every access log the request passes through, and
    the request line is logged whatever the log level says."""
    try:
        body = await request.json()
    except ValueError:
        body = None
    raw = body.get("initData", "") if isinstance(body, dict) else ""
    return validate_init_data(bot_token, str(raw))


def _user_id(fields: dict[str, str]) -> str | None:
    """The Telegram user id from initData's `user` field (a JSON-serialized object), or None."""
    raw = fields.get("user", "")
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    user_id = data.get("id")
    return str(user_id) if user_id is not None else None


async def handle_web_app_data(
    update: Update, bot: TelegramBot, store: TelegramStore, account: Account | None
) -> None:
    """A `web_app_data` message: arbitrary text the Mini App's button sent. Only the three exact
    strings are accepted — the data selects one of three canned answers; it never runs a command,
    reaches a shell, or carries anything the adapter acts on. Everything else gets the notice."""
    data = update.web_app_data
    if data == "/help":
        await bot.send_message(
            update.chat_id, "airlie mini app\n\nThe mini app answers /help, /me and /agents."
        )
        return
    if data == "/me":
        who = store.account(update.telegram_user_id)
        if who is None:
            await bot.send_message(update.chat_id, "This account is not linked.")
        else:
            await bot.send_message(
                update.chat_id,
                f"Acting as {who.airlie_user_id} (Telegram {who.telegram_user_id}).",
            )
        return
    if data == "/agents":
        if account is None:
            await bot.send_message(update.chat_id, "This account is not linked.")
            return
        client = _serve
        if client is None:
            await bot.send_message(update.chat_id, "The mini app is not configured on this adapter.")
            return
        try:
            rows = await client.request("GET", "/v1/agents", account.airlie_token)
        except AirlieHTTP as e:
            await bot.send_message(update.chat_id, f"airlie said {e.status}: {e.body[:300]}")
            return
        assert isinstance(rows, list)
        names = [str(row.get("name", "")) for row in rows]
        await bot.send_message(update.chat_id, f"Agents: {', '.join(names) if names else 'none yet.'}")
        return
    await bot.send_message(update.chat_id, WEB_APP_NOTICE)


def prepared_inline(user_id: int, text: str) -> dict[str, Any]:
    """A `savePreparedInlineMessage` request body. The article result uses the key names
    core.telegram.org/bots/api gives: type/id/title/input_message_content, and the text content's
    key is `message_text` — the type the docs now call InputTextMessageContent, once named
    InputMessageText."""
    return {
        "user_id": user_id,
        "result": {
            "type": "article",
            "id": uuid.uuid4().hex,
            "title": "airlie",
            "input_message_content": {"message_text": text},
        },
    }
