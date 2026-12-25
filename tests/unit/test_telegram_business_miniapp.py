"""The business-bot and Mini App seams without a network: initData checks are driven by a query the
test signs with the same HMAC primitives the docs spell out (plus a fixed vector computed once from
them), the mount is served by a FastAPI TestClient over a real store, the serve calls ride a mock
transport, and every token here is a fake."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import urllib.parse
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from airlie.config.schema import TelegramBusinessSpec
from airlie.serve.telegram import business, miniapp
from airlie.serve.telegram.clients import AirlieClient, TelegramBot
from airlie.serve.telegram.handler import Update
from airlie.serve.telegram.store import TelegramStore

BOT = "123:abc-token"
"""A fake bot token: nothing real signs or is signed by it."""
USER = "111"
ACCOUNT_TOKEN = "tok-1"
"""A fake per-user credential, as the adapter's store would hold it."""
VECTOR_HASH = "f3fe9923ffdcce3153ce3b6bb831fd039d263eca8cfb56f7ddfa873e7b425818"
"""The hash the documented algorithm gives the fields below under BOT: computed once, from
core.telegram.org/bots/webapps, so the check below does not only mirror the implementation."""


# ---- helpers ----


def _recording_bot(seen: list[httpx.Request]) -> TelegramBot:
    """A bot whose every reply is ok: True, with each request recorded for the payload assertions."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True, "result": True})

    return TelegramBot(BOT, transport=httpx.MockTransport(handler))


def _calls(seen: list[httpx.Request]) -> list[tuple[str, dict[str, Any]]]:
    """Each recorded POST as (Bot API method, payload). The token lives in the URL path, so only the
    method segment is kept — a test never sees the token."""
    return [(request.url.path.rsplit("/", 1)[-1], json.loads(request.content)) for request in seen]


def _plain(text: str) -> str:
    """Undo MarkdownV2 escapes the way Telegram's renderer does, so an assertion reads as the
    person sees the message."""
    return text.replace("\\", "")


def _signed_init_data(fields: dict[str, str], bot_token: str = BOT) -> str:
    """Reproduce the initData algorithm from core.telegram.org/bots/webapps — the same primitives the
    module uses, written from the docs: secret_key = HMAC-SHA256(key=b"WebAppData", msg=bot_token);
    data_check_string = every field except hash, each as key=value, sorted, joined with line feeds;
    hash = the hex HMAC-SHA256 of that string under secret_key."""
    check = "\n".join(sorted(f"{key}={value}" for key, value in fields.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    pairs = dict(fields)
    pairs["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urllib.parse.urlencode(pairs)


def _fresh_fields() -> dict[str, str]:
    return {"auth_date": str(int(time.time())), "user": json.dumps({"id": 111, "first_name": "Noah"})}


CUSTOMER = "999"


def _connection_update(**over: Any) -> Update:
    fields: dict[str, Any] = {
        "kind": "business_connection",
        "telegram_user_id": USER,
        "chat_id": "",
        "business_connection_id": "bc-1",
        "business_rights": {"can_reply": True, "can_read_messages": False, "can_edit_name": True},
    }
    fields.update(over)
    return Update(**fields)


def _business_message(**over: Any) -> Update:
    fields: dict[str, Any] = {
        "kind": "business_message",
        "telegram_user_id": CUSTOMER,
        "chat_id": "222",
        "business_connection_id": "bc-1",
        "text": "what is the status?",
        "message_id": 501,
    }
    fields.update(over)
    return Update(**fields)


def _turn_airlie(delta: str, seen: list[httpx.Request] | None = None) -> AirlieClient:
    """A serve that answers one turn with a single text delta, recording what was asked for."""

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        body = f"data: {json.dumps({'type': 'text-delta', 'delta': delta})}\n\ndata: [DONE]\n\n"
        return httpx.Response(200, text=body)

    return AirlieClient("http://serve.test", transport=httpx.MockTransport(handler))


def _mounted(tmp_path: Path, *, serve_handler: Any = None) -> tuple[Any, TelegramStore]:
    app = FastAPI()
    state = TelegramStore(tmp_path / "tg.sqlite")
    transport = httpx.MockTransport(serve_handler) if serve_handler is not None else None
    miniapp.mount(app, bot_token=BOT, state=state, serve_url="http://serve.test", transport=transport)
    return app, state


# ---- validate_init_data ----


def test_validate_init_data_accepts_a_query_signed_with_the_documented_algorithm() -> None:
    fields = _fresh_fields()
    ok, got, reason = miniapp.validate_init_data(BOT, _signed_init_data(fields))
    assert ok, reason
    assert got == fields
    assert "hash" not in got, "the hash is a signature, not a field"


def test_validate_init_data_matches_a_fixed_vector_from_the_documented_algorithm(
    monkeypatch,
) -> None:
    # The fields {"auth_date": "100", "query_id": "AAH"} hash to VECTOR_HASH under BOT by the
    # algorithm above. The clock is pinned so the old auth_date is only about freshness away from
    # refusing it: the hash is the point of this test, the freshness its own.
    monkeypatch.setattr(miniapp.time, "time", lambda: 150.0)
    query = f"auth_date=100&query_id=AAH&hash={VECTOR_HASH}"
    ok, fields, reason = miniapp.validate_init_data(BOT, query)
    assert ok, reason
    assert fields == {"auth_date": "100", "query_id": "AAH"}


def test_validate_init_data_rejects_a_tampered_field() -> None:
    pairs = dict(urllib.parse.parse_qsl(_signed_init_data(_fresh_fields())))
    pairs["user"] = json.dumps({"id": 999})  # the hash still signs the original fields
    ok, _, reason = miniapp.validate_init_data(BOT, urllib.parse.urlencode(pairs))
    assert not ok
    assert "hash" in reason


def test_validate_init_data_rejects_a_query_signed_for_another_bot() -> None:
    ok, _, reason = miniapp.validate_init_data("999:other-token", _signed_init_data(_fresh_fields()))
    assert not ok
    assert "hash" in reason


def test_validate_init_data_rejects_a_stale_auth_date() -> None:
    fields = dict(_fresh_fields(), auth_date=str(int(time.time()) - miniapp.AUTH_MAX_AGE_S - 1))
    ok, _, reason = miniapp.validate_init_data(BOT, _signed_init_data(fields))
    assert not ok
    assert "too old" in reason


def test_validate_init_data_rejects_a_missing_hash() -> None:
    ok, _, reason = miniapp.validate_init_data(BOT, urllib.parse.urlencode(_fresh_fields()))
    assert not ok
    assert "hash" in reason
    ok, _, reason = miniapp.validate_init_data(BOT, "")
    assert not ok
    assert reason


# ---- the page and the menu button ----


def test_the_page_is_served_and_carries_no_secret(tmp_path: Path) -> None:
    app, state = _mounted(tmp_path)
    page = TestClient(app).get("/v1/telegram/miniapp")
    assert page.status_code == 200
    assert "airlie mini app" in page.text
    assert BOT not in page.text, "the page must embed no secret"
    assert "initData" in page.text, "the page sends its own initData at run time"
    assert "?initData=" not in page.text, "initData must not ride in a request URL"
    assert 'method: "POST"' in page.text
    state.close()


def test_menu_button_is_the_web_app_shape_set_chat_menu_button_takes() -> None:
    assert miniapp.menu_button("https://app.example") == {
        "type": "web_app",
        "text": "airlie",
        "web_app": {"url": "https://app.example"},
    }


# ---- the mounted endpoints ----


def test_me_refuses_without_initdata_and_answers_the_link_state(tmp_path: Path) -> None:
    app, state = _mounted(tmp_path)
    client = TestClient(app)
    refused = client.post("/v1/telegram/miniapp/me")
    assert refused.status_code == 403

    query = _signed_init_data(_fresh_fields())
    pairs = dict(urllib.parse.parse_qsl(query))
    pairs["user"] = json.dumps({"id": 999})  # the hash still signs the original fields
    tampered = client.post("/v1/telegram/miniapp/me", json={"initData": urllib.parse.urlencode(pairs)})
    assert tampered.status_code == 403

    made = client.post("/v1/telegram/miniapp/me", json={"initData": query})
    assert made.status_code == 200
    assert made.json() == {"telegram_user_id": "111", "linked": False}
    assert query not in made.text, "the answer never echoes the initData"

    state.save_account("111", "u-1", ACCOUNT_TOKEN)
    again = client.post("/v1/telegram/miniapp/me", json={"initData": query})
    assert again.json() == {"telegram_user_id": "111", "linked": True}
    state.close()


def test_the_initdata_endpoints_are_post_only(tmp_path: Path) -> None:
    """initData rides a POST body, never a query parameter: the request line is logged by every
    access log between the app and Telegram, and initData carries a hash valid for a day."""
    app, state = _mounted(tmp_path)
    client = TestClient(app)
    query = _signed_init_data(_fresh_fields())
    for path in ("/v1/telegram/miniapp/me", "/v1/telegram/miniapp/agents"):
        assert client.get(path, params={"initData": query}).status_code == 405, path
        assert client.post(path, params={"initData": query}).status_code == 403, path
    state.close()


def test_agents_requires_a_link_and_asks_serve_as_the_person(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json=[{"name": "research", "description": "deep dives"}, {"name": "writer", "description": ""}],
        )

    app, state = _mounted(tmp_path, serve_handler=handler)
    client = TestClient(app)
    query = _signed_init_data(_fresh_fields())

    refused = client.post("/v1/telegram/miniapp/agents", json={"initData": query})
    assert refused.status_code == 403, "an unlinked person gets no agents"

    state.save_account("111", "u-1", ACCOUNT_TOKEN)
    made = client.post("/v1/telegram/miniapp/agents", json={"initData": query})
    assert made.status_code == 200
    assert made.json() == ["research", "writer"]
    (request,) = seen
    assert request.url.path == "/v1/agents"
    assert request.headers["Authorization"] == f"Bearer {ACCOUNT_TOKEN}", "the person's own token"
    state.close()


# ---- the /business command ----


def _business_store(tmp_path: Path, rights: dict[str, bool]) -> TelegramStore:
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_business("bc-1", USER, rights, True)
    return store


async def test_a_delete_without_the_right_is_refused(tmp_path: Path) -> None:
    store = _business_store(tmp_path, {"can_reply": True})
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    handled = await business.command(
        Update(telegram_user_id=USER, chat_id="222"),
        None,
        ["delete", "bc-1", "501", "yes"],
        bot,
        store,
        TelegramBusinessSpec(enabled=True, mutation_actions=["delete"]),
    )
    assert handled is True
    ((method, payload),) = _calls(seen)
    assert method == "sendMessage"
    assert "rights" in _plain(payload["text"])


async def test_a_delete_without_the_mutation_action_is_refused(tmp_path: Path) -> None:
    store = _business_store(tmp_path, {"can_delete_sent_messages": True})
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    handled = await business.command(
        Update(telegram_user_id=USER, chat_id="222"),
        None,
        ["delete", "bc-1", "501", "yes"],
        bot,
        store,
        TelegramBusinessSpec(enabled=True, mutation_actions=[]),
    )
    assert handled is True
    ((method, payload),) = _calls(seen)
    assert method == "sendMessage"
    assert "mutation_actions" in _plain(payload["text"])


async def test_a_delete_without_yes_is_refused(tmp_path: Path) -> None:
    store = _business_store(tmp_path, {"can_delete_all_messages": True})
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    handled = await business.command(
        Update(telegram_user_id=USER, chat_id="222"),
        None,
        ["delete", "bc-1", "501", "nope"],
        bot,
        store,
        TelegramBusinessSpec(enabled=True, mutation_actions=["delete"]),
    )
    assert handled is True
    ((method, payload),) = _calls(seen)
    assert method == "sendMessage"
    assert "yes" in _plain(payload["text"])


async def test_a_confirmed_delete_records_the_payload(tmp_path: Path) -> None:
    store = _business_store(tmp_path, {"can_delete_sent_messages": True})
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    handled = await business.command(
        Update(telegram_user_id=USER, chat_id="222"),
        None,
        ["delete", "bc-1", "501", "502", "yes"],
        bot,
        store,
        TelegramBusinessSpec(enabled=True, mutation_actions=["delete"]),
    )
    assert handled is True
    methods = [method for method, _ in _calls(seen)]
    assert "deleteBusinessMessages" in methods
    delete = next(payload for method, payload in _calls(seen) if method == "deleteBusinessMessages")
    assert delete == {"business_connection_id": "bc-1", "message_ids": [501, 502]}
    confirm = next(payload for method, payload in _calls(seen) if method == "sendMessage")
    assert _plain(confirm["text"]) == "Deleted 2 messages from bc-1."


async def test_a_delete_on_another_accounts_connection_is_refused(tmp_path: Path) -> None:
    store = _business_store(tmp_path, {"can_delete_sent_messages": True})
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    handled = await business.command(
        Update(telegram_user_id="999", chat_id="222"),
        None,
        ["delete", "bc-1", "501", "yes"],
        bot,
        store,
        TelegramBusinessSpec(enabled=True, mutation_actions=["delete"]),
    )
    assert handled is True
    ((method, payload),) = _calls(seen)
    assert method == "sendMessage"
    assert "another account" in _plain(payload["text"])
    assert "deleteBusinessMessages" not in [method for method, _ in _calls(seen)]


async def test_an_unknown_subcommand_is_not_handled(tmp_path: Path) -> None:
    store = _business_store(tmp_path, {"can_delete_sent_messages": True})
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    handled = await business.command(
        Update(telegram_user_id=USER, chat_id="222"),
        None,
        ["nope"],
        bot,
        store,
        TelegramBusinessSpec(enabled=True, mutation_actions=["delete"]),
    )
    assert handled is False
    assert seen == []


async def test_the_rights_command_lists_the_stored_connections(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_account(USER, "u-1", ACCOUNT_TOKEN)
    store.save_business("bc-1", USER, {"can_reply": True, "can_edit_name": False}, True)
    store.save_business("bc-2", USER, {"can_read_messages": True}, False)
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    handled = await business.command(
        Update(telegram_user_id=USER, chat_id="222"),
        store.account(USER),
        ["rights"],
        bot,
        store,
        TelegramBusinessSpec(),
    )
    assert handled is True
    text = _plain(json.loads(seen[0].content)["text"])
    assert "bc-1: `can_edit_name`=no, `can_reply`=yes" in text, "rights list in a stable order"
    assert "bc-2" in text and "(disabled)" in text


# ---- the update entry points ----


async def test_handle_connection_stores_the_rights_and_confirms_to_the_owner(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_account(USER, "u-1", ACCOUNT_TOKEN)
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    await business.handle_connection(_connection_update(), bot, store, TelegramBusinessSpec(enabled=True))
    stored = store.get_business("bc-1")
    assert stored is not None
    assert stored.rights == {"can_reply": True, "can_read_messages": False, "can_edit_name": True}
    assert stored.is_enabled is True, "an update that does not say otherwise is an enabled connection"
    ((method, payload),) = _calls(seen)
    assert method == "sendMessage"
    assert payload["chat_id"] == USER, "the confirmation goes to the owner, not to a chat"
    plain = _plain(payload["text"])
    assert "bc-1" in plain
    assert "`can_reply`" in plain and "`can_edit_name`" in plain
    assert "can_read_messages" not in plain, "only the granted rights are named"


async def test_handle_connection_never_raises_when_the_confirmation_fails(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": False, "description": "nope"})

    bot = TelegramBot(BOT, transport=httpx.MockTransport(handler))
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_account(USER, "u-1", ACCOUNT_TOKEN)
    await business.handle_connection(
        _connection_update(), bot, store, TelegramBusinessSpec(enabled=True)
    )  # must not raise
    assert store.get_business("bc-1") is not None, "the rights are stored even when the DM fails"


async def test_a_business_message_runs_a_turn_and_replies_on_behalf(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_account(USER, "u-1", ACCOUNT_TOKEN)
    store.save_business("bc-1", USER, {"can_reply": True, "can_read_messages": True}, True)
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    turn_seen: list[httpx.Request] = []
    airlie = _turn_airlie("all good", turn_seen)

    await business.handle_message(
        _business_message(), bot, airlie, store, TelegramBusinessSpec(enabled=True, auto_reply=True)
    )

    (turn,) = turn_seen
    body = json.loads(turn.content)
    assert body["id"].startswith("biz-"), "each business message gets a throwaway thread"
    assert body["kind"] == "plain"
    assert body["messages"][0]["parts"][0]["text"] == "what is the status?"
    assert turn.headers["Authorization"] == f"Bearer {ACCOUNT_TOKEN}"

    methods = [method for method, _ in _calls(seen)]
    assert "sendMessage" in methods and "readBusinessMessage" in methods
    send = next(payload for method, payload in _calls(seen) if method == "sendMessage")
    assert send["chat_id"] == "222"
    assert send["business_connection_id"] == "bc-1"
    assert _plain(send["text"]) == "all good"
    read = next(payload for method, payload in _calls(seen) if method == "readBusinessMessage")
    assert read == {"business_connection_id": "bc-1", "chat_id": 222, "message_id": 501}


async def test_the_turn_uses_the_connection_owner_not_the_customer(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_account(USER, "u-owner", "owner-token")
    store.save_account("999", "u-customer", "customer-token")
    store.save_business("bc-1", USER, {"can_reply": True}, True)
    turn_seen: list[httpx.Request] = []
    bot = _recording_bot([])
    airlie = _turn_airlie("all good", turn_seen)

    await business.handle_message(
        _business_message(),
        bot,
        airlie,
        store,
        TelegramBusinessSpec(enabled=True),
    )

    (turn,) = turn_seen
    assert turn.headers["Authorization"] == "Bearer owner-token"


async def test_a_business_message_without_a_link_sends_nothing(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_business("bc-1", USER, {"can_reply": True}, True)
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    await business.handle_message(
        _business_message(), bot, _turn_airlie("hi"), store, TelegramBusinessSpec(enabled=True)
    )
    assert seen == []


async def test_a_business_message_without_can_reply_is_read_but_not_answered(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_account(USER, "u-1", ACCOUNT_TOKEN)
    store.save_business("bc-1", USER, {"can_read_messages": True}, True)
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    await business.handle_message(
        _business_message(),
        bot,
        _turn_airlie("hi"),
        store,
        TelegramBusinessSpec(enabled=True),
    )
    methods = [method for method, _ in _calls(seen)]
    assert "readBusinessMessage" in methods
    assert "sendMessage" not in methods, "without can_reply the account is never answered for"


async def test_a_disabled_business_config_ignores_the_message(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_account(USER, "u-1", ACCOUNT_TOKEN)
    store.save_business("bc-1", USER, {"can_reply": True}, True)
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    await business.handle_message(
        _business_message(),
        bot,
        _turn_airlie("hi"),
        store,
        TelegramBusinessSpec(enabled=False),
    )
    assert seen == []


async def test_an_unstored_connection_is_ignored(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_account(USER, "u-1", ACCOUNT_TOKEN)
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    await business.handle_message(
        _business_message(),
        bot,
        _turn_airlie("hi"),
        store,
        TelegramBusinessSpec(enabled=True),
    )
    assert seen == []


async def test_a_deletion_update_is_logged_and_calls_nothing(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="airlie.telegram.business"):
        await business.handle_deleted(
            Update(
                kind="deleted_business_messages",
                telegram_user_id="",
                chat_id="222",
                business_connection_id="bc-1",
            )
        )
    assert "bc-1" in caplog.text and "222" in caplog.text


async def test_a_reply_waits_for_the_owner_by_default(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_account(USER, "u-1", ACCOUNT_TOKEN)
    store.save_business("bc-1", USER, {"can_reply": True}, True)
    seen: list[httpx.Request] = []
    bot = _recording_bot(seen)
    cfg = TelegramBusinessSpec(enabled=True)
    await business.handle_message(_business_message(), bot, _turn_airlie("all good"), store, cfg)
    ((_, offer),) = _calls(seen)
    assert offer["chat_id"] == USER and "business_connection_id" not in offer
    token = json.loads(offer["reply_markup"])["inline_keyboard"][0][0]["callback_data"].partition(":")[2]
    pending = store.confirmation(token)
    assert pending is not None
    await business.send_draft(pending.target, bot, store, cfg)
    sent = [p for _, p in _calls(seen) if p.get("business_connection_id") == "bc-1"]
    assert [p["chat_id"] for p in sent] == ["222"]


@pytest.mark.parametrize("sender,enabled", [(USER, True), (CUSTOMER, False)])
async def test_the_owner_and_a_revoked_connection_get_no_reply(
    tmp_path: Path, sender: str, enabled: bool
) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_account(USER, "u-1", ACCOUNT_TOKEN)
    store.save_business("bc-1", USER, {"can_reply": True}, enabled)
    seen: list[httpx.Request] = []
    await business.handle_message(
        _business_message(telegram_user_id=sender),
        _recording_bot(seen),
        _turn_airlie("hi"),
        store,
        TelegramBusinessSpec(enabled=True, auto_reply=True),
    )
    assert seen == []


async def test_a_revocation_is_stored(tmp_path: Path) -> None:
    store = TelegramStore(tmp_path / "tg.sqlite")
    store.save_account(USER, "u-1", ACCOUNT_TOKEN)
    cfg = TelegramBusinessSpec(enabled=True)
    for enabled in (True, False):
        update = _connection_update(business_enabled=enabled)
        await business.handle_connection(update, _recording_bot([]), store, cfg)
        stored = store.get_business("bc-1")
        assert stored is not None and stored.is_enabled is enabled


def test_the_page_loads_telegrams_script_before_its_own() -> None:
    page = miniapp.page_html()
    assert page.index("telegram.org/js/telegram-web-app.js") < page.index("window.Telegram")
