"""Repeatable live checks for the Telegram adapter against the real Bot API.

Every subcommand proves one Bot API surface from this machine, without printing any secret. The bot
token comes from `AIRLIE_TELEGRAM_BOT_TOKEN` or from `~/.config/airlie/telegram.env`; the serve admin
key comes from `AIRLIE_SERVE_API_KEY` or from `~/.config/airlie/bridge.env`.

    identify                          getMe: who am I, and which AI-agent modes are on
    probe --chat-id ID                outbound sendMessage + a streaming sendMessageDraft
    topic --chat-id ID --name NAME    createForumTopic in a private chat (topics mode)
    link --db PATH --serve-url URL --airlie-user-id ID --telegram-user-id ID
                                      mint a link code as admin and spend it for a Telegram account
    state --db PATH                   read back adapter state (tokens masked) for evidence

Operator-side checks (summoning a guest bot, an inline query, pressing Stop, bot-to-bot) need a
Telegram client; run those against the adapter while this script records the wire-side proof.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import uuid
from pathlib import Path
from typing import Any

import httpx

from airlie.serve.telegram.store import TelegramStore

API = "https://api.telegram.org"


def _die(message: str) -> None:
    print(f"live check failed: {message}", file=sys.stderr)
    raise SystemExit(1)


def bot_token() -> str:
    token = os.environ.get("AIRLIE_TELEGRAM_BOT_TOKEN", "")
    if token:
        return token
    path = Path.home() / ".config/airlie/telegram.env"
    if path.exists():
        for line in path.read_text().splitlines():
            if line.startswith("AIRLIE_TELEGRAM_BOT_TOKEN="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    _die("no AIRLIE_TELEGRAM_BOT_TOKEN in env or ~/.config/airlie/telegram.env")
    return ""  # unreachable; _die raises


def serve_key() -> str:
    key = os.environ.get("AIRLIE_SERVE_API_KEY", "")
    if key:
        return key
    path = Path.home() / ".config/airlie/bridge.env"
    if path.exists():
        for line in path.read_text().splitlines():
            if line.startswith("AIRLIE_SERVE_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    _die("no AIRLIE_SERVE_API_KEY in env or ~/.config/airlie/bridge.env")
    return ""  # unreachable


def call(token: str, method: str, **payload: Any) -> Any:
    response = httpx.post(f"{API}/bot{token}/{method}", json=payload, timeout=30.0)
    data = response.json()
    if response.status_code != 200 or not data.get("ok"):
        _die(f"{method}: {data.get('description', response.status_code)}")
    return data.get("result")


def cmd_identify(args: argparse.Namespace) -> None:
    me = call(bot_token(), "getMe")
    print(f"bot id={me['id']} username=@{me.get('username', '?')} name={me.get('first_name', '?')}")
    for key in (
        "supports_guest_queries",
        "can_communicate_with_bots",
        "can_manage_bots",
        "can_connect_to_business",
        "has_topics_enabled",
        "allows_users_to_create_topics",
        "supports_inline_queries",
        "supports_video_messages",
    ):
        if key in me:
            print(f"  {key}={me[key]}")


def cmd_probe(args: argparse.Namespace) -> None:
    token = bot_token()
    sent = call(token, "sendMessage", chat_id=args.chat_id, text="airlie live check: outbound works")
    print(f"sendMessage ok: message_id={sent['message_id']}")
    draft_id = int(uuid.uuid4().int % 1_000_000) + 1
    call(
        token,
        "sendMessageDraft",
        chat_id=args.chat_id,
        draft_id=draft_id,
        text="live streaming probe",
        can_stop=True,
    )
    print(f"sendMessageDraft ok: draft_id={draft_id}")


def cmd_topic(args: argparse.Namespace) -> None:
    token = bot_token()
    topic = call(token, "createForumTopic", chat_id=args.chat_id, name=args.name)
    print(f"createForumTopic ok: message_thread_id={topic['message_thread_id']} name={topic['name']}")


def cmd_link(args: argparse.Namespace) -> None:
    key = serve_key()
    headers = {"Authorization": f"Bearer {key}"}
    made = httpx.post(
        f"{args.serve_url.rstrip('/')}/v1/auth/telegram/links",
        json={"user_id": args.airlie_user_id},
        headers=headers,
        timeout=30.0,
    )
    if made.status_code != 201:
        _die(f"link code: {made.status_code} {made.text[:200]}")
    code = made.json()["code"]
    spent = httpx.post(
        f"{args.serve_url.rstrip('/')}/v1/auth/telegram/link",
        json={"code": code, "telegram_user_id": args.telegram_user_id, "airlie_user_id": args.airlie_user_id},
        timeout=30.0,
    )
    if spent.status_code != 201:
        _die(f"link spend: {spent.status_code} {spent.text[:200]}")
    store = TelegramStore(Path(args.db).expanduser())
    store.save_account(args.telegram_user_id, args.airlie_user_id, str(spent.json()["token"]))
    store.close()
    print(f"linked telegram {args.telegram_user_id} to airlie {args.airlie_user_id}; stored in {args.db}")


MASKED = {"airlie_token", "token"}


def cmd_state(args: argparse.Namespace) -> None:
    path = Path(args.db).expanduser()
    if not path.exists():
        _die(f"no state file at {path}")
    conn = sqlite3.connect(path)
    tables = (
        "accounts",
        "chats",
        "topic_chats",
        "bot2bot_seen",
        "bot2bot_rate",
        "managed_bots",
        "business_connections",
    )
    for table in tables:
        try:
            rows = conn.execute(f"select * from {table}").fetchall()
            names = [c[0] for c in conn.execute(f"select * from {table} limit 0").description]
        except sqlite3.OperationalError:
            print(f"{table}: (absent)")
            continue
        print(f"{table}: {len(rows)} row(s)")
        for row in rows:
            safe = {n: ("***" if n in MASKED else v) for n, v in zip(names, row, strict=True)}
            print(f"  {json.dumps(safe)}")
    conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("identify").set_defaults(fn=cmd_identify)
    probe = sub.add_parser("probe")
    probe.add_argument("--chat-id", required=True)
    probe.set_defaults(fn=cmd_probe)
    topic = sub.add_parser("topic")
    topic.add_argument("--chat-id", required=True)
    topic.add_argument("--name", default="live check topic")
    topic.set_defaults(fn=cmd_topic)
    link = sub.add_parser("link")
    link.add_argument("--serve-url", required=True)
    link.add_argument("--airlie-user-id", required=True)
    link.add_argument("--telegram-user-id", required=True)
    link.add_argument("--db", required=True, help="adapter state file the token goes into")
    link.set_defaults(fn=cmd_link)
    state = sub.add_parser("state")
    state.add_argument("--db", required=True)
    state.set_defaults(fn=cmd_state)
    args = parser.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
