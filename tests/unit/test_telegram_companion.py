"""Telegram bind/unbind against the companion store, through the real Handler.

The store runs on a fake connection (the same injected-connection pattern as
test_companion_store.py): no live Postgres, but the binding SQL the handler drives is real.
The SQLite TelegramStore still owns credentials; only the identity moves to Postgres.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from airlie.companion.store import CompanionStore
from airlie.config.schema import TelegramRichSpec, TelegramSpec
from airlie.serve.telegram.handler import Handler, Update
from airlie.serve.telegram.store import TelegramStore

PLAIN = TelegramSpec(rich=TelegramRichSpec(enabled=False))


class FakeCursor:
    def __init__(self, rows: list[tuple] | None = None, rowcount: int = 0) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    def fetchone(self) -> tuple | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple]:
        return list(self._rows)


class FakeConnection:
    """Answers the identities statements CompanionStore issues, from an in-memory dict."""

    def __init__(self) -> None:
        self.identities: dict[tuple[str, str], str] = {}
        self.fail_bind = False
        self.closed = False

    def execute(self, sql: str, params: tuple = ()) -> FakeCursor:
        if sql.startswith(("create table", "create extension", "create index")):
            return FakeCursor()  # the store's DDL: identities, memory, knowledge, extensions, indexes
        if "from identities where channel" in sql and sql.startswith("select"):
            owner = self.identities.get((params[0], params[1]))
            return FakeCursor([(owner,)] if owner is not None else [])
        if "insert into identities" in sql:
            if self.fail_bind:
                raise RuntimeError("companion is down")
            self.identities[(params[0], params[1])] = params[2]
            return FakeCursor(rowcount=1)
        if "delete from identities" in sql:
            return FakeCursor(rowcount=int(self.identities.pop((params[0], params[1]), None) is not None))
        raise AssertionError(f"unexpected SQL: {sql}")

    def close(self) -> None:
        self.closed = True


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[dict[str, Any] | None, str]] = []
        self.markups: list[dict[str, Any]] = []

    async def send_message(self, chat_id, text, reply_markup=None, **kw: Any):
        self.sent.append((reply_markup, str(text)))
        if reply_markup:
            self.markups.append(reply_markup)
        return None

    async def answer_callback(self, callback_id, text: str = "") -> None:
        return None


class FakeAirlie:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []

    async def request(self, method, path, token=None, body=None):
        self.requests.append((method, path))
        if path == "/v1/auth/telegram/link":
            return {"user": {"id": body["airlie_user_id"], "name": "Noah"}, "token": "raw"}
        return {}

    async def stream(self, path, token, body):
        return
        yield {}


def make_handler(tmp_path: Path, *, provisioned: dict[str, str] | None, companion_conn: FakeConnection):
    state = TelegramStore(tmp_path / "tg.sqlite")
    bot, airlie = FakeBot(), FakeAirlie()
    companion = CompanionStore(connect=lambda: companion_conn)
    handler = Handler(
        bot=bot,  # type: ignore[arg-type]
        airlie=airlie,  # type: ignore[arg-type]
        store=state,
        provisioned=provisioned,
        companion=companion,  # type: ignore[arg-type]
        telegram_cfg=PLAIN,
    )
    return handler, state, bot, airlie, companion_conn


def test_link_binds_the_identity_in_postgres_and_keeps_the_credential_in_sqlite(tmp_path: Path) -> None:
    conn = FakeConnection()
    handler, state, bot, _, _ = make_handler(tmp_path, provisioned={"111": "u-1"}, companion_conn=conn)
    asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="/link secret-code")))
    assert conn.identities == {("telegram", "111"): "u-1"}
    account = state.account("111")
    assert account is not None and account.airlie_token == "raw", "the credential still lives in SQLite"
    assert any("Linked as Noah" in text for _, text in bot.sent)


def test_link_uses_the_companion_identity_once_provisioning_is_gone(tmp_path: Path) -> None:
    conn = FakeConnection()
    conn.identities[("telegram", "111")] = "u-1"
    handler, state, bot, airlie, _ = make_handler(tmp_path, provisioned={}, companion_conn=conn)
    asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="/link code")))
    assert ("POST", "/v1/auth/telegram/link") in airlie.requests
    assert any("Linked as Noah" in text for _, text in bot.sent)


def test_link_for_an_unprovisioned_and_unbound_account_never_reaches_serve(tmp_path: Path) -> None:
    handler, state, bot, airlie, _ = make_handler(tmp_path, provisioned={}, companion_conn=FakeConnection())
    asyncio.run(handler.handle(Update(telegram_user_id="999", chat_id="222", text="/link code")))
    assert airlie.requests == []
    assert any("not in telegram.users" in text for _, text in bot.sent)


def test_a_failed_companion_bind_does_not_undo_the_link(tmp_path: Path) -> None:
    conn = FakeConnection()
    conn.fail_bind = True
    handler, state, bot, _, _ = make_handler(tmp_path, provisioned={"111": "u-1"}, companion_conn=conn)
    asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="/link code")))
    assert conn.identities == {}, "the bind failed"
    assert state.account("111") is not None, "serve accepted the link; SQLite keeps it"
    assert any("Linked as Noah" in text for _, text in bot.sent)


def test_unlink_confirmation_drops_the_companion_identity(tmp_path: Path) -> None:
    conn = FakeConnection()
    handler, state, bot, airlie, _ = make_handler(tmp_path, provisioned={"111": "u-1"}, companion_conn=conn)
    state.save_account("111", "u-1", "raw")
    conn.identities[("telegram", "111")] = "u-1"
    asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="/unlink")))
    assert bot.markups, "/unlink must ask first"
    token = next(
        button["callback_data"].split(":", 1)[1]
        for row in bot.markups[0]["inline_keyboard"]
        for button in row
        if button["callback_data"].startswith("confirm:")
    )
    asyncio.run(
        handler.handle(
            Update(telegram_user_id="111", chat_id="222", callback_id="cb1", callback_data=f"confirm:{token}")
        )
    )
    assert conn.identities == {}
    assert state.account("111") is None
    assert ("POST", "/v1/auth/telegram/unlink") in airlie.requests
    assert any("Unlinked." in text for _, text in bot.sent)


def test_handler_without_a_companion_store_links_as_before(tmp_path: Path) -> None:
    state = TelegramStore(tmp_path / "tg.sqlite")
    bot, airlie = FakeBot(), FakeAirlie()
    handler = Handler(
        bot=bot,  # type: ignore[arg-type]
        airlie=airlie,  # type: ignore[arg-type]
        store=state,
        provisioned={"111": "u-1"},
        telegram_cfg=PLAIN,
    )
    asyncio.run(handler.handle(Update(telegram_user_id="111", chat_id="222", text="/link code")))
    assert state.account("111") is not None


class _FakeCompanion:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _telegram_cfg(tmp_path: Path):
    from airlie.config.schema import TelegramUserSpec
    from tests.support.serve import cfg

    return cfg(tmp_path).model_copy(
        update={
            "telegram": TelegramSpec(
                enabled=True,
                public_url="",
                serve_url="http://127.0.0.1:8090",
                state_file=tmp_path / "tg.sqlite",
                users=[TelegramUserSpec(telegram_user_id="111", airlie_user_id="u-1")],
            )
        }
    )


def _capture_handler(monkeypatch: pytest.MonkeyPatch, seen: dict[str, Any]) -> None:
    from airlie.serve.telegram import app as app_module

    def fake_handler(**kwargs: Any) -> object:
        seen.update(kwargs)
        return object()

    monkeypatch.setattr(app_module, "Handler", fake_handler)


def test_create_app_opens_companion_from_cfg_and_passes_it_to_the_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from airlie.serve.telegram import app as app_module

    fake = _FakeCompanion()
    monkeypatch.setattr(app_module, "open_companion", lambda spec, env=None: fake)
    seen: dict[str, Any] = {}
    _capture_handler(monkeypatch, seen)
    app_module.create_app(_telegram_cfg(tmp_path), env={"AIRLIE_TELEGRAM_BOT_TOKEN": "123:abc"})
    assert seen["companion"] is fake


def test_create_app_honours_an_explicit_none_companion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from airlie.serve.telegram import app as app_module

    monkeypatch.setattr(app_module, "open_companion", lambda spec, env=None: pytest.fail("must not open"))
    seen: dict[str, Any] = {}
    _capture_handler(monkeypatch, seen)
    app_module.create_app(
        _telegram_cfg(tmp_path), env={"AIRLIE_TELEGRAM_BOT_TOKEN": "123:abc"}, companion=None
    )
    assert seen["companion"] is None


def test_run_polling_opens_companion_and_closes_it_on_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from airlie.serve.telegram import app as app_module

    fake = _FakeCompanion()
    monkeypatch.setattr(app_module, "open_companion", lambda spec, env=None: fake)

    async def no_updates(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(app_module, "poll_updates", no_updates)
    seen: dict[str, Any] = {}
    _capture_handler(monkeypatch, seen)
    asyncio.run(app_module.run_polling(_telegram_cfg(tmp_path), env={"AIRLIE_TELEGRAM_BOT_TOKEN": "123:abc"}))
    assert seen["companion"] is fake
    assert fake.closed
