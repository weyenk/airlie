"""The adapter's commands: the state machine over what a Telegram chat does next.

One chat carries one airlie thread. A message is one of four things, and this module is the only place
that decides which: a command, a callback tap (approve / deny / confirm / cancel), an attachment
(photo, voice, document), or plain text for the turn. Every route acts as the chat's own linked
person, never as the shared admin key: the bearer is the account's own per-user credential.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import shlex
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from airlie.config.schema import TelegramSpec
from airlie.persistent.store import PersistentStore
from airlie.serve.telegram import bot2bot, business, managed, miniapp, rich, summon, topics
from airlie.serve.telegram.clients import (
    REPLY_TOPIC,
    AirlieClient,
    AirlieHTTP,
    TelegramAPI,
    TelegramBot,
)
from airlie.serve.telegram.store import ChatRow, TelegramStore, TopicChatRow

log = logging.getLogger("airlie.telegram")

HELP = (
    "airlie over telegram\n\n"
    "Send a message and the linked airlie person's chat answers it.\n"
    "A photo, a voice note or a document rides along as an attachment.\n\n"
    "Commands:\n"
    "/link <code> — bind this account to an airlie person (one-time code)\n"
    "/unlink — revoke this account's credential\n"
    "/me — who this account acts as\n"
    "/agents — list your agents\n"
    "/agent <name> — chat with that agent (@name in the turn)\n"
    "/agent new <name> — create one\n"
    "/squads — list your squads\n"
    "/squad <name> — run that squad with your next message\n"
    "/squad new <name> <leader> — create one\n"
    "/squad members <name> — its members and tasks\n"
    "/squad run <name> <brief> — one run now\n"
    "/squad delete <name> — delete it (asks first)\n"
    "/topic — list this chat's forum topics; new/rename manage them\n"
    "/managedbot — the bot this adapter manages for you: list, rotate, access, send\n"
    "/business — rights and delete for a connected business account\n"
    "/miniapp menu — point this chat's menu button at the mini app\n"
    "/chat — go back to plain chat\n"
    "/model [name] — show the models this chat can use, or set one\n"
    "/help — this text"
)

MAX_MESSAGE = 4096

DRAFT_MIN_INTERVAL_S = 2.0
"""The floor between two previews of the same reply. The Bot API flood-limits writes and Telegram animates
the draft it already has; skipping a preview costs nothing, because the finished text arrives whole in the
final ``sendMessage``."""

TYPING_REFRESH_S = 4.0
"""How long a typing indicator lasts before Telegram clears it, minus headroom: a turn longer than
that needs the indicator re-sent to stay visible. Drafts are accepted by the API even on clients
that never render them, so typing runs alongside them rather than only when a draft is refused."""


@dataclass(frozen=True)
class Update:
    """One Telegram update, parsed at the boundary into what the handler branches on."""

    telegram_user_id: str
    chat_id: str
    text: str = ""
    callback_id: str = ""
    callback_data: str = ""
    photo_file_id: str = ""
    voice_file_id: str = ""
    voice_name: str = ""
    document_file_id: str = ""
    document_name: str = ""
    stopped_draft_id: int = 0
    """Non-zero when the person pressed Stop on a streamed reply carrying that draft id."""
    kind: str = "message"
    """What the update is: 'message' for a plain message, else the Telegram update type — 'guest_message',
    'inline_query', 'chosen_inline_result', 'managed_bot', 'business_connection', 'business_message',
    'edited_business_message', 'deleted_business_messages'."""
    message_thread_id: int = 0
    """The forum topic the message landed in; 0 when the chat has no topics."""
    is_topic_message: bool = False
    topic_name: str = ""
    """The name from a forum_topic_created / forum_topic_edited service message; '' otherwise."""
    guest_query_id: str = ""
    """What answerGuestQuery answers: the guest query a guest_message arrived with."""
    inline_query_id: str = ""
    inline_query_text: str = ""
    inline_query_offset: str = ""
    business_connection_id: str = ""
    """The business account a business message belongs to, or the connection an update names."""
    business_rights: dict[str, bool] = field(default_factory=dict)
    """BusinessBotRights as given on a business_connection update."""
    topic_service: bool = False
    """A forum_topic_created / forum_topic_edited service message, with or without a new name."""
    reply_to_text: str = ""
    """The text of the message this one replies to: what a guest summon is usually about."""
    inline_message_id: str = ""
    """Names an inline answer so it can be edited: on a chosen result or a tap on its button."""
    chosen_result_id: str = ""
    via_bot: str = ""
    """The username of the inline bot a message was sent through, if any."""
    business_enabled: bool = True
    """BusinessConnection.is_enabled: False when the owner disconnected the bot."""
    sender_is_bot: bool = False
    sender_username: str = ""
    """The sender's @username when Telegram gave one; the bot-to-bot allowlist matches on it."""
    reply_to_message_id: int = 0
    message_id: int = 0
    """The message's own id: the bot-to-bot dedupe key, so a replay never answers twice."""
    bot_username: str = ""
    """The managed bot's @username when a managed_bot update carried one."""
    managed_bot_id: int = 0
    """The managed bot's own user id: the managed-bot token and access methods ask for it, not the
    owner's id (the owner's id earns "user is not a bot")."""


@dataclass
class _Draft:
    """One reply being written right now: what the person sees streaming, and whether to stop."""

    thread_id: str
    sent_at: float = 0.0
    supported: bool = True
    stop_requested: bool = False


class Handler:
    def __init__(
        self,
        *,
        bot: TelegramBot,
        airlie: AirlieClient,
        store: TelegramStore,
        voice: Any = None,
        provisioned: dict[str, str] | None = None,
        persistent: PersistentStore | None = None,
        telegram_cfg: TelegramSpec | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.bot = bot
        self.airlie = airlie
        self.store = store
        self.voice = voice
        self.provisioned = provisioned or {}
        self.persistent = persistent
        self.cfg = telegram_cfg or TelegramSpec()
        self._clock = clock
        # Rate windows are saved to disk, so they need a clock that survives a reboot.
        self._wall_clock = wall_clock
        self._username: str | None = None
        # Draft ids must be non-zero, and one per reply in flight — an id reused mid-stream would animate
        # over the other reply instead of opening its own.
        self._draft_ids = itertools.count(1)
        self._drafts: dict[tuple[str, int], _Draft] = {}

    # ---- entry ----
    async def handle(self, update: Update) -> None:
        topic = self._topic_thread(update)
        reset = REPLY_TOPIC.set((str(update.chat_id), topic) if topic else None)
        try:
            await self._route(update)
        finally:
            REPLY_TOPIC.reset(reset)

    async def _route(self, update: Update) -> None:
        account = self.store.account(update.telegram_user_id)
        if update.kind == "message" and not update.sender_is_bot:
            # A human speaking in a chat breaks any bot-to-bot chain running in it.
            await bot2bot.reset_for_human(self.store, update.chat_id)
        if update.stopped_draft_id:
            await self._stop_generation(update, account)
        elif update.kind == "message" and (update.topic_service or update.topic_name):
            # A forum service message is not a question. With topics enabled it updates the row;
            # with them disabled it is ignored rather than falling through to an empty-chat reply.
            if self.cfg.topics.enabled:
                await topics.handle_service(update, self.bot, self.store)
        elif update.kind == "business_connection":
            await business.handle_connection(update, self.bot, self.store, self.cfg.business)
        elif update.kind == "business_message":
            # The turn's actor is the connection's owner, resolved inside: a business message
            # arrives from the customer, who is never the person this adapter answers for.
            await business.handle_message(update, self.bot, self.airlie, self.store, self.cfg.business)
        elif update.kind == "edited_business_message":
            # An edit is not a new question; answering it would send the customer a second reply.
            log.info("business message %s edited; no reply", update.message_id)
        elif update.kind == "deleted_business_messages":
            await business.handle_deleted(update)
        elif update.kind == "guest_message":
            if self.cfg.guest.enabled:
                await summon.handle_guest(
                    update, self.bot, self.airlie, self.store, username=await self._bot_username()
                )
        elif update.kind == "inline_query":
            if self.cfg.inline.enabled:
                await summon.handle_inline(update, self.bot, self.store)
        elif update.kind == "chosen_inline_result":
            if self.cfg.inline.enabled:
                await summon.handle_chosen(update, self.bot, self.airlie, self.store)
        elif update.via_bot and update.via_bot == await self._bot_username():
            # This bot's own inline card, sent into its own chat: the inline path answers it.
            return
        elif update.kind == "message" and update.sender_is_bot:
            command = update.text.partition(" ")[0].partition("@")[0]
            if command == "/link" and self._allowed_bot(update):
                # The one command a peer bot may run: without it no bot could ever be linked. In a
                # group a bot has to address it, as /link@this_bot.
                await self._command(update, account)
            else:
                await bot2bot.handle(
                    update,
                    self.bot,
                    self.airlie,
                    self.store,
                    account,
                    self.cfg.bot2bot,
                    self._wall_clock(),
                    topics_enabled=self.cfg.topics.enabled,
                )
        elif update.kind in ("managed_bot", "managed_bot_created"):
            # A creation receipt is a service update, not a question: while the feature is off it is
            # dropped on the floor, because every fall-through path below would answer an empty chat
            # with "Send text, or /help."
            if self.cfg.managed.enabled:
                await managed.handle_created(update, self.bot, self.store)
        elif update.callback_data:
            if update.callback_data.startswith(f"{summon.ASK}:"):
                await summon.handle_ask(update, self.bot, self.airlie, self.store)
            else:
                await self._callback(update, account)
        elif update.text.startswith("/"):
            await self._command(update, account)
        elif account is None:
            await self._send(update, "This account is not linked yet. Send /link <code> first.")
        elif update.photo_file_id or update.voice_file_id or update.document_file_id:
            await self._attachment(update, account)
        elif update.text:
            await self._turn(update, account, update.text)
        else:
            await self._send(update, "Send text, or /help.")

    def _allowed_bot(self, update: Update) -> bool:
        allowed = {name.lower() for name in self.cfg.bot2bot.allowed_bots}
        return self.cfg.bot2bot.enabled and update.sender_username.lower() in allowed

    async def _bot_username(self) -> str:
        if self._username is None:
            try:
                self._username = str((await self.bot.get_me()).get("username", ""))
            except TelegramAPI as e:
                log.warning("getMe failed; mentions are not stripped: %s", e)
                return ""
        return self._username

    # ---- linking ----
    async def _command(self, update: Update, account: Any) -> None:
        parts = shlex.split(update.text)
        command = parts[0].split("@", 1)[0].lower()
        args = parts[1:]
        try:
            if command in ("/start", "/help"):
                await self._send(update, HELP)
            elif command == "/link":
                await self._link(update, args)
            elif command == "/unlink":
                await self._unlink(update, account)
            elif command == "/me":
                await self._me(update, account)
            elif command in ("/agents", "/agent"):
                await self._agents(update, account, args)
            elif command in ("/squads", "/squad"):
                await self._squads(update, account, args)
            elif command == "/topic":
                if not self.cfg.topics.enabled:
                    await self.bot.send_message(
                        update.chat_id,
                        "Topics are not enabled on this adapter (telegram.topics.enabled).",
                    )
                elif not await topics.command(update, account, args, self.bot, self.store):
                    await self.bot.send_message(
                        update.chat_id, "Unknown /topic subcommand. /help lists them."
                    )
            elif command == "/business":
                if not await business.command(update, account, args, self.bot, self.store, self.cfg.business):
                    await self.bot.send_message(update.chat_id, "Unknown /business subcommand.")
            elif command == "/managedbot":
                if not await managed.command(update, account, args, self.bot, self.store, self.cfg.managed):
                    await self.bot.send_message(update.chat_id, "Unknown /managedbot subcommand.")
            elif command == "/miniapp":
                if self.cfg.miniapp.enabled and self.cfg.miniapp.url and args[:1] == ["menu"]:
                    if account is None:
                        await self._send(update, "This account is not linked.")
                        return
                    await self.bot.set_chat_menu_button(
                        chat_id=int(update.chat_id), menu_button=miniapp.menu_button(self.cfg.miniapp.url)
                    )
                    await self.bot.send_message(update.chat_id, "Menu button set to the mini app.")
                else:
                    await self.bot.send_message(update.chat_id, "Mini app is not configured.")
            elif command == "/chat":
                await self._chat(update, account)
            elif command == "/model":
                await self._model(update, account, args)
            else:
                await self._send(update, f"Unknown command {command}. /help lists them.")
        except AirlieHTTP as e:
            await self._send(update, f"airlie said {e.status}: {e.body[:300]}")
        except TelegramAPI as e:
            # A command that calls the Bot API (/topic new, /managedbot send, /business delete) can be
            # refused by Telegram itself; the reason belongs to the person, not the daemon log.
            await self._send(update, f"Telegram said: {e}")
        except ValueError as e:
            await self._send(update, str(e))

    async def _link(self, update: Update, args: list[str]) -> None:
        if len(args) != 1:
            await self._send(update, "Usage: /link <code>")
            return
        # The provisioned map gates the first link; once an identity row exists the store
        # answers instead, so telegram.users can be dropped from the hot path.
        expected = self.provisioned.get(update.telegram_user_id)
        if expected is None and self.persistent is not None:
            try:
                expected = await asyncio.to_thread(
                    self.persistent.resolve, "telegram", update.telegram_user_id
                )
            except Exception:
                log.exception("persistent resolve failed for telegram %s", update.telegram_user_id)
        if expected is None:
            await self._send(
                update,
                "This Telegram account is not in telegram.users; ask the operator to provision it.",
            )
            return
        result = await self.airlie.request(
            "POST",
            "/v1/auth/telegram/link",
            token=None,  # the pairing route is unauthenticated: the code is the credential
            body={
                "code": args[0],
                "telegram_user_id": update.telegram_user_id,
                "airlie_user_id": expected,
            },
        )
        assert isinstance(result, dict)
        owner = str(result["user"]["id"])
        self.store.save_account(update.telegram_user_id, owner, str(result["token"]))
        await self._bind_persistent(update.telegram_user_id, owner)
        await self._send(
            update,
            f"Linked as {result['user']['name']}. Send a message to talk to your airlie chat.",
        )

    async def _bind_persistent(self, telegram_user_id: str, owner: str) -> None:
        """Record the identity in Postgres (off the event loop: the store is synchronous).

        A failure here must not undo a link serve already accepted — the SQLite account
        still works — it only logs, so the cutover waits for a logged successful bind."""
        if self.persistent is None:
            return
        try:
            await asyncio.to_thread(self.persistent.bind, "telegram", telegram_user_id, owner)
        except Exception:
            log.exception("persistent bind failed for telegram %s", telegram_user_id)
        else:
            log.info("persistent bind telegram=%s owner=%s", telegram_user_id, owner)

    async def _unbind_persistent(self, telegram_user_id: str) -> None:
        if self.persistent is None:
            return
        try:
            await asyncio.to_thread(self.persistent.unbind, "telegram", telegram_user_id)
        except Exception:
            log.exception("persistent unbind failed for telegram %s", telegram_user_id)
        else:
            log.info("persistent unbind telegram=%s", telegram_user_id)

    async def _unlink(self, update: Update, account: Any) -> None:
        if account is None:
            await self._send(update, "This account is not linked.")
            return
        token = uuid.uuid4().hex
        self.store.save_confirmation(token, update.telegram_user_id, "unlink")
        await self._send(
            update,
            "Revoke this account's airlie credential? The link dies and the token stops working.",
            reply_markup=self._markup([("Yes, unlink", f"confirm:{token}"), ("Keep it", "cancel:none")]),
        )

    async def _me(self, update: Update, account: Any) -> None:
        if account is None:
            await self._send(update, "This account is not linked.")
            return
        await self._send(update, f"Acting as {account.airlie_user_id} (Telegram {account.telegram_user_id}).")

    # ---- agents ----
    async def _agents(self, update: Update, account: Any, args: list[str]) -> None:
        if account is None:
            await self._send(update, "This account is not linked.")
            return
        if not args:
            rows = await self.airlie.request("GET", "/v1/agents", account.airlie_token)
            assert isinstance(rows, list)
            if not rows:
                await self._send(update, "No agents yet. /agent new <name> makes one.")
                return
            listing = "\n".join(f"{r['name']} — {r['description']}" for r in rows)
            await self._send(update, f"Agents:\n{listing}")
            return
        sub = args[0].lower()
        if sub == "new":
            if len(args) < 2:
                await self._send(update, "Usage: /agent new <name>")
                return
            made = await self.airlie.request(
                "POST", "/v1/agents", account.airlie_token, body={"name": args[1]}
            )
            assert isinstance(made, dict)
            await self._send(update, f"Agent {made['name']} created. /agent {made['name']}")
            return
        row = await self.airlie.request("GET", f"/v1/agents/{args[0]}", account.airlie_token)
        assert isinstance(row, dict)
        row_obj = self._chat_row(update, account)
        self.store.set_selection(row_obj, f"agent:{row['name']}")
        await self._send(
            update,
            f"Chatting with {row['name']}. Your next message goes to it as @{row['name']}.",
        )

    # ---- squads ----
    async def _squads(self, update: Update, account: Any, args: list[str]) -> None:
        if account is None:
            await self._send(update, "This account is not linked.")
            return
        if not args:
            rows = await self.airlie.request("GET", "/v1/squads", account.airlie_token)
            assert isinstance(rows, list)
            if not rows:
                await self._send(update, "No squads yet. /squad new <name> <leader> makes one.")
                return
            listing = "\n".join(f"{r['name']} — {r['description']}" for r in rows)
            await self._send(update, f"Squads:\n{listing}")
            return
        sub = args[0].lower()
        if sub == "new":
            if len(args) < 3:
                await self._send(update, "Usage: /squad new <name> <leader>")
                return
            made = await self.airlie.request(
                "POST", "/v1/squads", account.airlie_token, body={"name": args[1], "leader": args[2]}
            )
            assert isinstance(made, dict)
            await self._send(update, f"Squad {made['name']} created with leader {made['leader']}.")
            return
        if sub == "members":
            if len(args) < 2:
                await self._send(update, "Usage: /squad members <name>")
                return
            row = await self.airlie.request("GET", f"/v1/squads/{args[1]}", account.airlie_token)
            assert isinstance(row, dict)
            members = ", ".join(row["members"]) or "(none)"
            tasks = (
                "\n".join(f"{t['id']}. {t['subject']} [{t['status']}]" for t in row["tasks"]) or "(no tasks)"
            )
            await self._send(update, f"Members: {members}\nTasks:\n{tasks}")
            return
        if sub == "run":
            if len(args) < 3:
                await self._send(update, "Usage: /squad run <name> <brief>")
                return
            report = await self.airlie.request(
                "POST", f"/v1/squads/{args[1]}/run", account.airlie_token, body={"brief": " ".join(args[2:])}
            )
            assert isinstance(report, dict)
            await self._send(update, str(report.get("text", ""))[:MAX_MESSAGE])
            return
        if sub == "delete":
            if len(args) < 2:
                await self._send(update, "Usage: /squad delete <name>")
                return
            token = uuid.uuid4().hex
            self.store.save_confirmation(token, update.telegram_user_id, "squad", args[1])
            await self._send(
                update,
                f"Delete squad {args[1]}? Its tasks go with it.",
                reply_markup=self._markup([("Yes, delete", f"confirm:{token}"), ("Keep it", "cancel:none")]),
            )
            return
        row = await self.airlie.request("GET", f"/v1/squads/{args[0]}", account.airlie_token)
        assert isinstance(row, dict)
        row_obj = self._chat_row(update, account)
        self.store.set_selection(row_obj, f"squad:{row['name']}")
        await self._send(
            update,
            f"Squad {row['name']} selected. Your next message runs it with this as the brief.",
        )

    async def _chat(self, update: Update, account: Any) -> None:
        if account is None:
            await self._send(update, "This account is not linked.")
            return
        row = self._chat_row(update, account)
        self.store.set_selection(row, "")
        await self._send(update, "Back to plain chat. /agent <name> or /squad <name> picks one.")

    # ---- model ----
    async def _model(self, update: Update, account: Any, args: list[str]) -> None:
        if account is None:
            await self._send(update, "This account is not linked.")
            return
        row = self._chat_row(update, account)
        if args:
            self.store.set_model(row, args[0])
            await self._send(update, f"Model set to {args[0]}. Your next message runs on it.")
            return
        options = await self.airlie.request("GET", "/v1/airlie/chat/options", account.airlie_token)
        assert isinstance(options, dict)
        models = [str(m["id"]) for m in options.get("models", [])]
        current = row.model or "(chat role default)"
        listing = "\n".join(models) or "(none offered)"
        await self._send(update, f"Current model: {current}\nModels:\n{listing}\n/model <name> sets one.")

    # ---- outbound ----
    async def _send(self, update: Update, text: str, reply_markup: dict[str, Any] | None = None) -> None:
        """One reply to the chat, in the forum topic the person wrote in when topics are enabled."""
        await self.bot.send_message(
            update.chat_id,
            text,
            reply_markup,
            **topics.thread_target(update, enabled=self.cfg.topics.enabled),
        )

    # ---- the turn ----
    def _chat_row(self, update: Update, account: Any) -> ChatRow:
        existing = self.store.chat(update.telegram_user_id, update.chat_id)
        if existing is not None:
            return existing
        row = ChatRow(self.store.new_thread_id(), update.telegram_user_id, update.chat_id, "plain", "")
        self.store.save_chat(row)
        return row

    async def _row_for(self, update: Update, base: ChatRow) -> ChatRow | TopicChatRow:
        """The thread a turn runs on: the topic's own when the message landed in one, else the chat's.

        Agent/squad selection stays on the chat's row — picking an agent is a chat-level act — while the
        topic only decides which thread the turn's messages live in and where its reply lands. With
        telegram.topics.enabled off, a forum chat has no topic mapping at all: every message rides the
        chat's own thread.
        """
        if not update.message_thread_id or not self.cfg.topics.enabled:
            return base
        return await topics.resolve_thread(
            self.store,
            update.telegram_user_id,
            update.chat_id,
            update.message_thread_id,
            kind=base.kind,
        )

    def _topic_thread(self, update: Update) -> int:
        """The topic a streamed preview lives in: the message's own when topics are on, else none —
        with telegram.topics.enabled off a forum chat streams in General like any other chat."""
        return update.message_thread_id if self.cfg.topics.enabled else 0

    async def _final_send(self, update: Update, reply: str) -> None:
        """The copy the person keeps: a rich message when enabled (its plain fallback rides inside),
        else one sendMessage in the topic the question was asked in."""
        if self.cfg.rich.enabled:
            await rich.reply(self.bot, update, reply, thread_id=self._topic_thread(update))
            return
        await self.bot.send_message(
            update.chat_id,
            reply[:MAX_MESSAGE],
            **topics.thread_target(update, enabled=self.cfg.topics.enabled),
        )

    async def _turn(self, update: Update, account: Any, text: str) -> None:
        base = self._chat_row(update, account)
        row = await self._row_for(update, base)
        selection = base.selection
        if selection.startswith("squad:"):
            name = selection.split(":", 1)[1]
            report = await self.airlie.request(
                "POST", f"/v1/squads/{name}/run", account.airlie_token, body={"brief": text}
            )
            assert isinstance(report, dict)
            await self._final_send(update, str(report.get("text", ""))[:MAX_MESSAGE])
            self.store.set_selection(base, "")
            return
        prefix = f"@{selection.split(':', 1)[1]} " if selection.startswith("agent:") else ""
        await self._stream_turn(update, account, row, f"{prefix}{text}", model=base.model)

    async def _attachment(self, update: Update, account: Any) -> None:
        file_id = update.photo_file_id or update.voice_file_id or update.document_file_id
        name = update.document_name or ("voice.ogg" if update.voice_file_id else "photo.jpg")
        file_info = await self.bot.get_file(file_id)
        assert isinstance(file_info, dict)
        file_path = str(file_info["file_path"])
        data = await self.bot.download_file(file_path)
        if update.voice_file_id:
            # Engines read the format off the extension, so a name without one gives way to the name
            # Telegram stored the file under.
            named = PurePosixPath(update.voice_name).suffix
            voice_name = update.voice_name if named else PurePosixPath(file_path).name
            text = await self._transcribe_voice(data, update, voice_name)
            if text is None:
                return
            await self._turn(update, account, text)
            return
        base = self._chat_row(update, account)
        row = await self._row_for(update, base)
        uploaded = await self.airlie.request(
            "POST", f"/v1/airlie/uploads?name={name}", account.airlie_token, body=data
        )
        assert isinstance(uploaded, dict)
        await self._stream_turn(
            update,
            account,
            row,
            "",
            model=base.model,
            files=[
                {
                    "type": "file",
                    "mediaType": "application/octet-stream",
                    "filename": name,
                    "url": f"/v1/airlie/uploads/{uploaded['id']}",
                }
            ],
        )

    async def _transcribe_voice(self, data: bytes, update: Update, name: str) -> str | None:
        if self.voice is None or not self.voice.configured():
            await self._send(
                update,
                "Voice notes are not configured on this adapter (telegram.audio.provider). "
                "Send text, or a photo or document.",
            )
            return None
        try:
            transcript = await self.voice.transcribe(data, name=name)
        except RuntimeError as e:
            await self._send(update, str(e))
            return None
        await self._send(update, f"(voice) {transcript.text}")
        return str(transcript.text)

    async def _stream_turn(
        self,
        update: Update,
        account: Any,
        row: ChatRow | TopicChatRow,
        text: str,
        *,
        model: str = "",
        files: list[dict[str, Any]] | None = None,
    ) -> None:
        if self.store.turn_running(row.thread_id):
            await self._send(update, "That chat has a turn running; wait for its reply.")
            return
        self.store.start_turn(row.thread_id, update.telegram_user_id)
        message: dict[str, Any] = {
            "id": f"t-{uuid.uuid4().hex}",
            "role": "user",
            "parts": ([{"type": "text", "text": text}] if text else [])
            + [{"type": "file", **f} for f in (files or [])],
        }
        body: dict[str, Any] = {"id": row.thread_id, "kind": row.kind, "messages": [message]}
        if model:
            body["model"] = model
        draft_id = next(self._draft_ids)
        key = (str(update.chat_id), draft_id)
        draft = _Draft(thread_id=row.thread_id)
        self._drafts[key] = draft
        topic_thread = self._topic_thread(update)
        await self._open_draft(update.chat_id, draft_id, draft, topic_thread)
        typing = asyncio.create_task(self._keep_typing(update.chat_id, topic_thread))
        reply_parts: list[str] = []
        try:
            async for event in self.airlie.stream("/v1/airlie/chat/turn", account.airlie_token, body):
                if draft.stop_requested:
                    # The button already told serve to cancel. Leaving at the top of the loop — rather
                    # than after handling one more event — keeps text that arrived after the press out of
                    # the reply the person chose to end.
                    break
                kind = event.get("type", "")
                if kind == "text-delta":
                    # The stream's deltas carry `delta` (chat/stream.py `_delta`); `text` is the
                    # *message part's* field, not the event's, and reading it sent an empty reply.
                    reply_parts.append(str(event.get("delta", "")))
                    await self._push_draft(
                        update.chat_id, draft_id, draft, "".join(reply_parts), topic_thread
                    )
                elif kind == "tool-approval-request":
                    approval_id = str(event.get("approvalId", ""))
                    self.store.save_approval(approval_id, row.thread_id)
                    token = uuid.uuid4().hex
                    self.store.save_confirmation(token, update.telegram_user_id, "approve", approval_id)
                    await self._send(
                        update,
                        "A tool wants to run. Approve or deny:",
                        reply_markup=self._markup(
                            [("Approve", f"approve:{token}"), ("Deny", f"deny:{token}")]
                        ),
                    )
                elif kind == "error":
                    reply_parts.append(f"\n[error] {event.get('errorText', '')}")
        finally:
            typing.cancel()
            await asyncio.gather(typing, return_exceptions=True)
            self._drafts.pop(key, None)
            self.store.end_turn(row.thread_id)
        reply = "".join(reply_parts).strip()
        if draft.stop_requested:
            # The preview goes away when generation stops, so this send is the copy the person keeps —
            # and the only sign the press worked when nothing had been written yet.
            reply = f"{reply}\n\n(stopped)".strip()
        if reply:
            await self._final_send(update, reply)

    # ---- streamed previews ----
    async def _open_draft(self, chat_id: str, draft_id: int, draft: _Draft, thread_id: int = 0) -> None:
        """Open the preview before the first token arrives — an empty draft is Telegram's "Thinking…".

        The typing indicator runs alongside the draft, not only when a draft is refused: Telegram
        accepts drafts from clients that never render them, and the indicator is what those clients
        see instead. ``_keep_typing`` refreshes it while the turn streams.
        """
        await self._send_draft(chat_id, draft_id, "", draft, thread_id)
        await self._typing_indicator(chat_id, thread_id)

    async def _keep_typing(self, chat_id: str, thread_id: int = 0) -> None:
        """Refresh the typing indicator for as long as a turn streams; cancelled by ``_stream_turn``."""
        while True:
            await asyncio.sleep(TYPING_REFRESH_S)
            if not await self._typing_indicator(chat_id, thread_id):
                return  # a refusal means the indicator will not show; stop asking

    async def _typing_indicator(self, chat_id: str, thread_id: int = 0) -> bool:
        """One typing action; False when Telegram refuses it. Cosmetic by design: a refusal (a stale
        topic thread, for one) must never abort the turn before it starts."""
        try:
            if thread_id:
                await self.bot.send_chat_action(chat_id, message_thread_id=thread_id)
            else:
                await self.bot.send_chat_action(chat_id)
        except TelegramAPI as e:
            log.warning("typing indicator refused in chat %s: %s", chat_id, e)
            return False
        return True

    async def _push_draft(
        self, chat_id: str, draft_id: int, draft: _Draft, text: str, thread_id: int = 0
    ) -> None:
        """Refresh the preview with everything written so far, at most once per interval."""
        if not draft.supported:
            return
        now = self._clock()
        if now - draft.sent_at < DRAFT_MIN_INTERVAL_S:
            return
        draft.sent_at = now
        await self._send_draft(chat_id, draft_id, text, draft, thread_id)

    async def _send_draft(
        self, chat_id: str, draft_id: int, text: str, draft: _Draft, thread_id: int = 0
    ) -> bool:
        if not draft.supported:
            return False
        try:
            kwargs: dict[str, Any] = {
                "draft_id": draft_id,
                "text": text[:MAX_MESSAGE],
                "can_stop": True,
            }
            if thread_id:
                kwargs["message_thread_id"] = thread_id
            await self.bot.send_message_draft(chat_id, **kwargs)
        except TelegramAPI as e:
            # The preview is the first thing to give up. A refusal must not cost the person the answer,
            # which the final sendMessage carries whatever happens here.
            draft.supported = False
            log.warning("draft refused in chat %s, streaming off for this reply: %s", chat_id, e)
            return False
        return True

    async def _stop_generation(self, update: Update, account: Any) -> None:
        """The Stop button under a preview was pressed: tell serve, which cancels the generation and
        saves the partial reply as interrupted.

        The turn's own task sends what it collected and clears the preview. A Stop that lands after the
        reply finished names no draft in flight, so it is a no-op rather than an error.
        """
        draft = self._drafts.get((str(update.chat_id), update.stopped_draft_id))
        if draft is None:
            return
        draft.stop_requested = True
        if account is None:
            return
        try:
            await self.airlie.request(
                "POST", f"/v1/airlie/chat/threads/{draft.thread_id}/stop", account.airlie_token
            )
        except AirlieHTTP as e:
            await self._send(update, f"airlie said {e.status}: {e.body[:300]}")

    async def _callback(self, update: Update, account: Any) -> None:
        action, _, target = update.callback_data.partition(":")
        if action in ("approve", "deny"):
            await self._answer_approval(update, account, target, approved=action == "approve")
        elif action == "confirm":
            pending = self.store.confirmation(target)
            if pending is None:
                await self.bot.answer_callback(update.callback_id, "This confirmation is gone.")
                return
            if account is not None and pending.telegram_user_id != update.telegram_user_id:
                await self.bot.answer_callback(update.callback_id, "This confirmation is gone.")
                return
            self.store.drop_confirmation(target)
            await self._confirmed_action(update, account, pending)
            await self.bot.answer_callback(update.callback_id, "Done")
        elif action == "cancel":
            self.store.drop_confirmation(target)
            await self.bot.answer_callback(update.callback_id, "Cancelled")
        else:
            await self.bot.answer_callback(update.callback_id, "")

    async def _answer_approval(self, update: Update, account: Any, token: str, *, approved: bool) -> None:
        if account is None:
            await self.bot.answer_callback(update.callback_id, "Not linked.")
            return
        pending = self.store.confirmation(token)
        if pending is None or pending.telegram_user_id != update.telegram_user_id:
            await self.bot.answer_callback(update.callback_id, "This request is gone.")
            return
        approval = self.store.approval(pending.target)
        self.store.drop_confirmation(token)
        if approval is None:
            await self.bot.answer_callback(update.callback_id, "This request is gone.")
            return
        thread_id, _tool = approval
        self.store.drop_approvals(thread_id)
        row = await self._row_for(update, self._chat_row(update, account))
        if row.thread_id != thread_id:
            await self.bot.answer_callback(update.callback_id, "This request is gone.")
            return
        body = {
            "id": thread_id,
            "kind": row.kind,
            "messages": [],
            "approvals": [{"id": pending.target, "approved": approved}],
        }
        self.store.start_turn(thread_id, update.telegram_user_id)
        reply_parts: list[str] = []
        try:
            async for event in self.airlie.stream("/v1/airlie/chat/turn", account.airlie_token, body):
                if event.get("type") == "text-delta":
                    reply_parts.append(str(event.get("delta", "")))
        finally:
            self.store.end_turn(thread_id)
        await self.bot.answer_callback(update.callback_id, "Approved" if approved else "Denied")
        reply = "".join(reply_parts).strip()
        if reply:
            await self._final_send(update, reply)

    async def _confirmed_action(self, update: Update, account: Any, pending: Any) -> None:
        if account is None:
            return
        if pending.action == "unlink":
            await self.airlie.request("POST", "/v1/auth/telegram/unlink", account.airlie_token)
            self.store.drop_account(update.telegram_user_id)
            await self._unbind_persistent(update.telegram_user_id)
            await self._send(update, "Unlinked. Send /link <code> to bind again.")
        elif pending.action == "business_send":
            await business.send_draft(pending.target, self.bot, self.store, self.cfg.business)
        elif pending.action == "squad":
            await self.airlie.request("DELETE", f"/v1/squads/{pending.target}", account.airlie_token)
            await self._send(update, f"Squad {pending.target} deleted.")

    @staticmethod
    def _markup(buttons: list[tuple[str, str]]) -> dict[str, Any]:
        return {"inline_keyboard": [[{"text": label, "callback_data": data} for label, data in buttons]]}
