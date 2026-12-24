"""The adapter's commands: the state machine over what a Telegram chat does next.

One chat carries one airlie thread. A message is one of four things, and this module is the only place
that decides which: a command, a callback tap (approve / deny / confirm / cancel), an attachment
(photo, voice, document), or plain text for the turn. Every route acts as the chat's own linked
person, never as the shared admin key: the bearer is the account's own per-user credential.
"""

from __future__ import annotations

import json
import logging
import shlex
import uuid
from dataclasses import dataclass
from typing import Any

from airlie.serve.telegram.clients import AirlieClient, AirlieHTTP, TelegramBot
from airlie.serve.telegram.store import ChatRow, TelegramStore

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
    "/chat — go back to plain chat\n"
    "/repos — repositories you can use\n"
    "/repo <owner/name> — work in that repository\n"
    "/where — where a repository chat may run\n"
    "/where <name> — run on that Mac or on airlie\n"
    "/help — this text"
)

MAX_MESSAGE = 4096


@dataclass(frozen=True)
class Update:
    """One Telegram update, parsed at the boundary into what the handler branches on."""

    telegram_user_id: str
    chat_id: str
    chat_type: str = "private"
    text: str = ""
    callback_id: str = ""
    callback_data: str = ""
    photo_file_id: str = ""
    voice_file_id: str = ""
    document_file_id: str = ""
    document_name: str = ""


PRIVATE_ONLY = "Airlie only talks in a private chat with the bot."


def _repo_names(listed: Any) -> list[str]:
    names: list[str] = []
    if isinstance(listed, dict):
        for source in listed.get("sources") or []:
            for repo in source.get("repositories") or []:
                name = str(repo.get("repo") or repo.get("name") or "")
                if name and name not in names:
                    names.append(name)
    return names


def approval_text(tool: str, arguments: Any, *, repo: str | None, machine: str | None) -> str:
    """What the person is asked to approve: the tool, the exact call, the repository and the machine."""
    command = arguments.get("command") if isinstance(arguments, dict) else None
    if isinstance(command, str) and command.strip():
        call = arguments["command"]
    elif arguments:
        call = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
    else:
        call = "(no arguments)"
    lines = [f"Approve {tool}?", f"Command: {call}"]
    if repo:
        lines.append(f"Repository: {repo}")
    if machine:
        lines.append(f"Machine: {machine}")
    return "\n".join(lines)


class Handler:
    def __init__(
        self,
        *,
        bot: TelegramBot,
        airlie: AirlieClient,
        store: TelegramStore,
        voice: Any = None,
        provisioned: dict[str, str] | None = None,
    ) -> None:
        self.bot = bot
        self.airlie = airlie
        self.store = store
        self.voice = voice
        self.provisioned = provisioned or {}

    # ---- entry ----
    async def handle(self, update: Update) -> None:
        if update.chat_type != "private":
            if update.callback_data:
                await self.bot.answer_callback(update.callback_id, PRIVATE_ONLY)
            elif update.chat_id:
                await self.bot.send_message(update.chat_id, PRIVATE_ONLY)
            return
        account = self.store.account(update.telegram_user_id)
        if update.callback_data:
            await self._callback(update, account)
        elif update.text.startswith("/"):
            await self._command(update, account)
        elif account is None:
            await self.bot.send_message(
                update.chat_id, "This account is not linked yet. Send /link <code> first."
            )
        elif update.photo_file_id or update.voice_file_id or update.document_file_id:
            await self._attachment(update, account)
        elif update.text:
            await self._turn(update, account, update.text)
        else:
            await self.bot.send_message(update.chat_id, "Send text, or /help.")

    # ---- linking ----
    async def _command(self, update: Update, account: Any) -> None:
        parts = shlex.split(update.text)
        command = parts[0].split("@", 1)[0].lower()
        args = parts[1:]
        try:
            if command in ("/start", "/help"):
                await self.bot.send_message(update.chat_id, HELP)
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
            elif command == "/chat":
                await self._chat(update, account)
            elif command in ("/repos", "/repo", "/where"):
                await self._place(update, account, command, args)
            else:
                await self.bot.send_message(update.chat_id, f"Unknown command {command}. /help lists them.")
        except AirlieHTTP as e:
            await self.bot.send_message(update.chat_id, f"airlie said {e.status}: {e.body[:300]}")
        except ValueError as e:
            await self.bot.send_message(update.chat_id, str(e))

    async def _link(self, update: Update, args: list[str]) -> None:
        if len(args) != 1:
            await self.bot.send_message(update.chat_id, "Usage: /link <code>")
            return
        expected = self.provisioned.get(update.telegram_user_id)
        if expected is None:
            await self.bot.send_message(
                update.chat_id,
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
        self.store.save_account(update.telegram_user_id, str(result["user"]["id"]), str(result["token"]))
        await self.bot.send_message(
            update.chat_id,
            f"Linked as {result['user']['name']}. Send a message to talk to your airlie chat.",
        )

    async def _unlink(self, update: Update, account: Any) -> None:
        if account is None:
            await self.bot.send_message(update.chat_id, "This account is not linked.")
            return
        token = uuid.uuid4().hex
        self.store.save_confirmation(token, update.telegram_user_id, "unlink")
        await self.bot.send_message(
            update.chat_id,
            "Revoke this account's airlie credential? The link dies and the token stops working.",
            reply_markup=self._markup([("Yes, unlink", f"confirm:{token}"), ("Keep it", "cancel:none")]),
        )

    async def _me(self, update: Update, account: Any) -> None:
        if account is None:
            await self.bot.send_message(update.chat_id, "This account is not linked.")
            return
        await self.bot.send_message(
            update.chat_id, f"Acting as {account.airlie_user_id} (Telegram {account.telegram_user_id})."
        )

    # ---- agents ----
    async def _agents(self, update: Update, account: Any, args: list[str]) -> None:
        if account is None:
            await self.bot.send_message(update.chat_id, "This account is not linked.")
            return
        if not args:
            rows = await self.airlie.request("GET", "/v1/agents", account.airlie_token)
            assert isinstance(rows, list)
            if not rows:
                await self.bot.send_message(update.chat_id, "No agents yet. /agent new <name> makes one.")
                return
            listing = "\n".join(f"{r['name']} — {r['description']}" for r in rows)
            await self.bot.send_message(update.chat_id, f"Agents:\n{listing}")
            return
        sub = args[0].lower()
        if sub == "new":
            if len(args) < 2:
                await self.bot.send_message(update.chat_id, "Usage: /agent new <name>")
                return
            made = await self.airlie.request(
                "POST", "/v1/agents", account.airlie_token, body={"name": args[1]}
            )
            assert isinstance(made, dict)
            await self.bot.send_message(
                update.chat_id, f"Agent {made['name']} created. /agent {made['name']}"
            )
            return
        row = await self.airlie.request("GET", f"/v1/agents/{args[0]}", account.airlie_token)
        assert isinstance(row, dict)
        row_obj = self._chat_row(update, account)
        self.store.set_selection(row_obj, f"agent:{row['name']}")
        await self.bot.send_message(
            update.chat_id,
            f"Chatting with {row['name']}. Your next message goes to it as @{row['name']}.",
        )

    # ---- squads ----
    async def _squads(self, update: Update, account: Any, args: list[str]) -> None:
        if account is None:
            await self.bot.send_message(update.chat_id, "This account is not linked.")
            return
        if not args:
            rows = await self.airlie.request("GET", "/v1/squads", account.airlie_token)
            assert isinstance(rows, list)
            if not rows:
                await self.bot.send_message(
                    update.chat_id, "No squads yet. /squad new <name> <leader> makes one."
                )
                return
            listing = "\n".join(f"{r['name']} — {r['description']}" for r in rows)
            await self.bot.send_message(update.chat_id, f"Squads:\n{listing}")
            return
        sub = args[0].lower()
        if sub == "new":
            if len(args) < 3:
                await self.bot.send_message(update.chat_id, "Usage: /squad new <name> <leader>")
                return
            made = await self.airlie.request(
                "POST", "/v1/squads", account.airlie_token, body={"name": args[1], "leader": args[2]}
            )
            assert isinstance(made, dict)
            await self.bot.send_message(
                update.chat_id, f"Squad {made['name']} created with leader {made['leader']}."
            )
            return
        if sub == "members":
            if len(args) < 2:
                await self.bot.send_message(update.chat_id, "Usage: /squad members <name>")
                return
            row = await self.airlie.request("GET", f"/v1/squads/{args[1]}", account.airlie_token)
            assert isinstance(row, dict)
            members = ", ".join(row["members"]) or "(none)"
            tasks = (
                "\n".join(f"{t['id']}. {t['subject']} [{t['status']}]" for t in row["tasks"]) or "(no tasks)"
            )
            await self.bot.send_message(update.chat_id, f"Members: {members}\nTasks:\n{tasks}")
            return
        if sub == "run":
            if len(args) < 3:
                await self.bot.send_message(update.chat_id, "Usage: /squad run <name> <brief>")
                return
            report = await self.airlie.request(
                "POST", f"/v1/squads/{args[1]}/run", account.airlie_token, body={"brief": " ".join(args[2:])}
            )
            assert isinstance(report, dict)
            await self.bot.send_message(update.chat_id, str(report.get("text", ""))[:MAX_MESSAGE])
            return
        if sub == "delete":
            if len(args) < 2:
                await self.bot.send_message(update.chat_id, "Usage: /squad delete <name>")
                return
            token = uuid.uuid4().hex
            self.store.save_confirmation(token, update.telegram_user_id, "squad", args[1])
            await self.bot.send_message(
                update.chat_id,
                f"Delete squad {args[1]}? Its tasks go with it.",
                reply_markup=self._markup([("Yes, delete", f"confirm:{token}"), ("Keep it", "cancel:none")]),
            )
            return
        row = await self.airlie.request("GET", f"/v1/squads/{args[0]}", account.airlie_token)
        assert isinstance(row, dict)
        row_obj = self._chat_row(update, account)
        self.store.set_selection(row_obj, f"squad:{row['name']}")
        await self.bot.send_message(
            update.chat_id,
            f"Squad {row['name']} selected. Your next message runs it with this as the brief.",
        )

    async def _place(self, update: Update, account: Any, command: str, args: list[str]) -> None:
        if account is None:
            await self.bot.send_message(update.chat_id, "This account is not linked.")
            return
        row = self._chat_row(update, account)
        if command == "/repos":
            listed = await self.airlie.request("GET", "/v1/airlie/chat/repositories", account.airlie_token)
            names = _repo_names(listed)
            locations = await self.airlie.request("GET", "/v1/airlie/chat/locations", account.airlie_token)
            if isinstance(locations, dict):
                for loc in locations.get("locations") or []:
                    for repo in loc.get("repos") or []:
                        name = str(repo.get("name") or "")
                        if name.startswith("local/") and name not in names:
                            names.append(name)
            await self.bot.send_message(update.chat_id, "\n".join(names) or "No repositories.")
            return
        if command == "/repo":
            if len(args) != 1:
                await self.bot.send_message(update.chat_id, "Usage: /repo <owner/name>")
                return
            self.store.set_selection(row, f"repo:{args[0]}")
            await self._ask_where(update, account, args[0])
            return
        locations = await self._locations(account)
        if not args:
            lines = [f"{loc['name']} ({loc['id']})" for loc in locations]
            await self.bot.send_message(update.chat_id, "\n".join(lines) or "No locations.")
            return
        chosen = next((loc for loc in locations if args[0] in (loc["id"], loc["name"])), None)
        if chosen is None:
            await self.bot.send_message(update.chat_id, "That location is not one you can use.")
            return
        repo = row.selection.split(":", 1)[1].split("|", 1)[0] if row.selection.startswith("repo:") else ""
        if not repo:
            await self.bot.send_message(update.chat_id, "Choose a repository first: /repo <owner/name>")
            return
        mode = "worktree" if chosen.get("type") == "mac" else ""
        self.store.set_selection(row, f"repo:{repo}|{chosen['id']}|{mode}")
        await self.bot.send_message(update.chat_id, f"{repo} will run on {chosen['name']}.")

    async def _locations(self, account: Any) -> list[dict[str, Any]]:
        listed = await self.airlie.request("GET", "/v1/airlie/chat/locations", account.airlie_token)
        if not isinstance(listed, dict):
            return []
        return [loc for loc in listed.get("locations") or [] if isinstance(loc, dict)]

    async def _ask_where(self, update: Update, account: Any, repo: str) -> None:
        locations = [
            loc for loc in await self._locations(account) if loc.get("status") in ("available", "online")
        ]
        if len(locations) == 1:
            mode = "worktree" if locations[0].get("type") == "mac" else ""
            row = self._chat_row(update, account)
            self.store.set_selection(row, f"repo:{repo}|{locations[0]['id']}|{mode}")
            await self.bot.send_message(
                update.chat_id, f"{repo} will run on {locations[0]['name']}. Send the task."
            )
            return
        buttons = [(str(loc["name"])[:40], f"where:{loc['id']}") for loc in locations[:8]]
        await self.bot.send_message(
            update.chat_id,
            f"Where should {repo} run?",
            reply_markup=self._markup(buttons) if buttons else None,
        )

    async def _chat(self, update: Update, account: Any) -> None:
        if account is None:
            await self.bot.send_message(update.chat_id, "This account is not linked.")
            return
        row = self._chat_row(update, account)
        self.store.set_selection(row, "")
        await self.bot.send_message(
            update.chat_id, "Back to plain chat. /agent <name> or /squad <name> picks one."
        )

    # ---- the turn ----
    def _chat_row(self, update: Update, account: Any) -> ChatRow:
        existing = self.store.chat(update.telegram_user_id, update.chat_id)
        if existing is not None:
            return existing
        row = ChatRow(self.store.new_thread_id(), update.telegram_user_id, update.chat_id, "plain", "")
        self.store.save_chat(row)
        return row

    async def _turn(self, update: Update, account: Any, text: str) -> None:
        row = self._chat_row(update, account)
        if row.selection.startswith("repo:") and row.selection.count("|") < 2:
            await self.bot.send_message(update.chat_id, "Where should this run? Send /where.")
            return
        if row.selection.startswith("repo:") and not row.thread_id.startswith("chat-"):
            row = await self._open_repo_chat(update, account, row)
        selection = row.selection
        if selection.startswith("squad:"):
            name = selection.split(":", 1)[1]
            report = await self.airlie.request(
                "POST", f"/v1/squads/{name}/run", account.airlie_token, body={"brief": text}
            )
            assert isinstance(report, dict)
            await self.bot.send_message(update.chat_id, str(report.get("text", ""))[:MAX_MESSAGE])
            self.store.set_selection(row, "")
            return
        prefix = f"@{selection.split(':', 1)[1]} " if selection.startswith("agent:") else ""
        await self._stream_turn(update, account, row, f"{prefix}{text}")

    async def _open_repo_chat(self, update: Update, account: Any, row: ChatRow) -> ChatRow:
        _kind, rest = row.selection.split(":", 1)
        repo, backend, mode = rest.split("|", 2)
        body: dict[str, Any] = {"kind": "repository", "repo": repo, "backend": backend}
        if mode:
            body["working_mode"] = mode
        made = await self.airlie.request("POST", "/v1/airlie/chat/threads", account.airlie_token, body=body)
        assert isinstance(made, dict)
        return self.store.replace_thread(row, str(made["id"]), "repository", row.selection)

    async def _attachment(self, update: Update, account: Any) -> None:
        file_id = update.photo_file_id or update.voice_file_id or update.document_file_id
        name = update.document_name or ("voice.ogg" if update.voice_file_id else "photo.jpg")
        file_info = await self.bot.get_file(file_id)
        assert isinstance(file_info, dict)
        data = await self.bot.download_file(str(file_info["file_path"]))
        if update.voice_file_id:
            text = await self._transcribe_voice(data, update)
            if text is None:
                return
            await self._turn(update, account, text)
            return
        row = self._chat_row(update, account)
        uploaded = await self.airlie.request(
            "POST", f"/v1/airlie/uploads?name={name}", account.airlie_token, body=data
        )
        assert isinstance(uploaded, dict)
        await self._stream_turn(
            update,
            account,
            row,
            "",
            files=[
                {
                    "type": "file",
                    "mediaType": "application/octet-stream",
                    "filename": name,
                    "url": f"/v1/airlie/uploads/{uploaded['id']}",
                }
            ],
        )

    async def _transcribe_voice(self, data: bytes, update: Update) -> str | None:
        if self.voice is None or not self.voice.configured():
            await self.bot.send_message(
                update.chat_id,
                "Voice notes are not configured on this adapter (telegram.audio.provider). "
                "Send text, or a photo or document.",
            )
            return None
        try:
            transcript = await self.voice.transcribe(data, name="voice.ogg")
        except RuntimeError as e:
            await self.bot.send_message(update.chat_id, str(e))
            return None
        await self.bot.send_message(update.chat_id, f"(voice) {transcript.text}")
        return str(transcript.text)

    async def _stream_turn(
        self,
        update: Update,
        account: Any,
        row: ChatRow,
        text: str,
        *,
        files: list[dict[str, Any]] | None = None,
    ) -> None:
        if self.store.turn_running(row.thread_id):
            await self.bot.send_message(update.chat_id, "That chat has a turn running; wait for its reply.")
            return
        self.store.start_turn(row.thread_id, update.telegram_user_id)
        message: dict[str, Any] = {
            "id": f"t-{uuid.uuid4().hex}",
            "role": "user",
            "parts": ([{"type": "text", "text": text}] if text else [])
            + [{"type": "file", **f} for f in (files or [])],
        }
        body = {"id": row.thread_id, "kind": row.kind, "messages": [message]}
        await self.bot.send_chat_action(update.chat_id)
        if row.kind == "repository":
            await self.bot.send_message(update.chat_id, "Task started.")
        try:
            reply = await self._follow(update, account, row, body)
        finally:
            self.store.end_turn(row.thread_id)
        if row.kind == "repository":
            lowered = reply.lower()
            if "not connected" in lowered or "paused" in lowered:
                await self.bot.send_message(update.chat_id, "Task paused.")
            else:
                await self.bot.send_message(update.chat_id, "Task finished.")
            return
        if reply:
            await self.bot.send_message(update.chat_id, reply[:MAX_MESSAGE])

    async def _follow(self, update: Update, account: Any, row: ChatRow, body: dict[str, Any]) -> str:
        """Read one turn stream: collect the reply, and ask about each approval the stream raises."""
        reply_parts: list[str] = []
        # The request arrives before the data part that names the tool and the command
        # (chat/turn.py). Keep both until the pair is complete, and ask once.
        inputs: dict[str, dict[str, Any]] = {}
        waiting: tuple[str, str] | None = None
        details: dict[str, dict[str, Any]] = {}

        async def ask_if_ready() -> None:
            nonlocal waiting
            if waiting is None:
                return
            approval_id, call_id = waiting
            detail = details.pop(approval_id, None)
            if detail is None:
                return
            waiting = None
            if not detail.get("tool") and call_id in inputs:
                detail = {**detail, **inputs[call_id]}
            await self._ask(update, account, row, approval_id, detail)

        async for event in self.airlie.stream("/v1/airlie/chat/turn", account.airlie_token, body):
            kind = event.get("type", "")
            if kind == "text-delta":
                # The stream's deltas carry `delta` (chat/stream.py `_delta`); `text` is the
                # *message part's* field, not the event's, and reading it sent an empty reply.
                reply_parts.append(str(event.get("delta", "")))
            elif kind == "tool-input-available":
                inputs[str(event.get("toolCallId", ""))] = {
                    "tool": event.get("toolName"),
                    "arguments": event.get("input"),
                }
            elif kind == "data-approval":
                raw = event.get("data")
                data = raw if isinstance(raw, dict) else {}
                details[str(data.get("id", ""))] = data
                await ask_if_ready()
            elif kind == "tool-approval-request":
                waiting = (str(event.get("approvalId", "")), str(event.get("toolCallId", "")))
                await ask_if_ready()
            elif kind == "error":
                reply_parts.append(f"\n[error] {event.get('errorText', '')}")
        if waiting is not None:
            approval_id, call_id = waiting
            detail = details.get(approval_id) or inputs.get(call_id) or {}
            await self._ask(update, account, row, approval_id, detail)
        return "".join(reply_parts).strip()

    async def _ask(
        self, update: Update, account: Any, row: ChatRow, approval_id: str, detail: dict[str, Any]
    ) -> None:
        self.store.save_approval(approval_id, row.thread_id, str(detail.get("tool") or ""))
        token = uuid.uuid4().hex
        self.store.save_confirmation(token, update.telegram_user_id, "approve", approval_id)
        repo, machine = await self._where(account, row)
        tool = str(detail.get("tool") or "a tool")
        raw_arguments = detail.get("arguments")
        arguments: dict[str, Any] = raw_arguments if isinstance(raw_arguments, dict) else {}
        path = str(arguments.get("approval_path") or "")
        if path.startswith("/approve-push/"):
            # A push or a pull request is signed on the approval page. A tap here cannot stand in for that.
            link = self.airlie.base_url + path
            text = approval_text(tool, arguments, repo=repo, machine=machine)
            await self.bot.send_message(
                update.chat_id,
                f"{text}\nSign this request: {link}\n"
                "If that page cannot be opened, the push waits at the Mac.",
                reply_markup=self._markup([("Deny", f"deny:{token}")]),
            )
            return
        await self.bot.send_message(
            update.chat_id,
            approval_text(tool, detail.get("arguments"), repo=repo, machine=machine),
            reply_markup=self._markup([("Approve", f"approve:{token}"), ("Deny", f"deny:{token}")]),
        )

    async def _where(self, account: Any, row: ChatRow) -> tuple[str | None, str | None]:
        """The repository and the machine this chat runs on, when the thread says."""
        try:
            thread = await self.airlie.request(
                "GET", f"/v1/airlie/chat/threads/{row.thread_id}", account.airlie_token
            )
        except AirlieHTTP:
            return None, None
        if not isinstance(thread, dict):
            return None, None
        repo = thread.get("repo")
        backend = thread.get("backend")
        machine = None
        if isinstance(backend, str) and backend:
            names = {
                "tart": "a VM on airlie",
                "docker": "a Docker container on airlie",
                "local": "the airlie server",
            }
            machine = names.get(backend, backend)
        return (str(repo) if repo else None), machine

    async def _callback(self, update: Update, account: Any) -> None:
        action, _, target = update.callback_data.partition(":")
        if action in ("approve", "deny"):
            await self._answer_approval(update, account, target, approved=action == "approve")
        elif action == "where" and account is not None:
            await self._place(update, account, "/where", [target])
            await self.bot.answer_callback(update.callback_id, "Chosen")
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
        row = self._chat_row(update, account)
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
        try:
            reply = await self._follow(update, account, row, body)
        finally:
            self.store.end_turn(thread_id)
        await self.bot.answer_callback(update.callback_id, "Approved" if approved else "Denied")
        if row.kind == "repository":
            await self.bot.send_message(update.chat_id, "Task finished." if approved else "Denied.")
        elif reply:
            await self.bot.send_message(update.chat_id, reply[:MAX_MESSAGE])

    async def _confirmed_action(self, update: Update, account: Any, pending: Any) -> None:
        if account is None:
            return
        if pending.action == "unlink":
            await self.airlie.request("POST", "/v1/auth/telegram/unlink", account.airlie_token)
            self.store.drop_account(update.telegram_user_id)
            await self.bot.send_message(update.chat_id, "Unlinked. Send /link <code> to bind again.")
        elif pending.action == "squad":
            await self.airlie.request("DELETE", f"/v1/squads/{pending.target}", account.airlie_token)
            await self.bot.send_message(update.chat_id, f"Squad {pending.target} deleted.")

    @staticmethod
    def _markup(buttons: list[tuple[str, str]]) -> dict[str, Any]:
        return {"inline_keyboard": [[{"text": label, "callback_data": data} for label, data in buttons]]}
