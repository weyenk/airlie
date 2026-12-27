"""Operations the Mac runs: dedicated file and command work, confined to the chosen checkout."""

from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from airlie.devices.journal import Journal
from airlie.devices.policy import decide
from airlie.tools import confine

Send = Callable[[dict[str, Any]], Awaitable[None]]

CREDENTIALS = (
    ".ssh",
    ".gnupg",
    ".config/gh",
    "Library/Keychains",
    ".aws",
    ".config/gcloud",
)
SKIP = {".git", "node_modules", ".venv", "__pycache__"}


def _home() -> Path:
    from airlie.devices.daemon import home

    return home()


def credential_roots() -> list[Path]:
    root = Path.home()
    return [root / name for name in CREDENTIALS]


def inside(root: Path, path: str) -> Path:
    """A path inside `root`, or PermissionError. Credential folders stay refused through a symlink."""
    base = root.resolve()
    candidate = (base / path).resolve()
    if candidate != base and base not in candidate.parents:
        raise PermissionError(f"path escapes the repository: {path}")
    for secret in credential_roots():
        real = secret.resolve() if secret.exists() else secret
        if candidate == real or real in candidate.parents:
            raise PermissionError(f"refusing a credential path: {path}")
    return candidate


def repo_name(path: Path) -> str:
    """The GitHub owner/name of this checkout's remote, or local/<folder> when it has none."""
    found = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=path,
        capture_output=True,
        text=True,
        check=False,
    )
    url = found.stdout.strip()
    if found.returncode == 0 and url:
        cleaned = url.removesuffix(".git")
        if "github.com" in cleaned:
            tail = cleaned.split("github.com", 1)[1].lstrip(":/")
            if tail.count("/") == 1:
                return tail
    return f"local/{path.name}"


def _git(path: Path, *args: str) -> str:
    found = subprocess.run(["git", *args], cwd=path, capture_output=True, text=True, check=False)
    return found.stdout if found.returncode == 0 else ""


def push_detail(work: Path, repo: str, chat: str, kind: str, title: str = "") -> dict[str, Any]:
    """The exact push or pull request a passkey must sign: repo, branch, head, commits and files."""
    branch = current_branch(work)
    head = _git(work, "rev-parse", "HEAD").strip()
    upstream = _git(work, "rev-parse", "--abbrev-ref", "@{upstream}").strip()
    span = f"{upstream}..HEAD" if upstream else "HEAD"
    commits = [line for line in _git(work, "log", "--oneline", span).splitlines() if line]
    files = [line for line in _git(work, "diff", "--name-only", span).splitlines() if line]
    detail: dict[str, Any] = {
        "kind": kind,
        "chat": chat,
        "repo": repo,
        "branch": branch,
        "head": head,
        "commits": commits,
        "files": files,
    }
    if title:
        detail["title"] = title
    return detail


def _saved_trust() -> tuple[str, str, str]:
    from airlie.devices.daemon import _keychain_get

    return (
        _keychain_get("passkey") or "",
        _keychain_get("rp-id") or "",
        _keychain_get("origin") or "",
    )


def _remember_push(data: dict[str, Any], push_id: str, detail: dict[str, Any]) -> None:
    waiting = dict(data.get("pushes") or {})
    waiting[push_id] = detail
    data["pushes"] = waiting
    from airlie.devices.daemon import save_state

    save_state(data)


def _finish_push(work: Path, detail: dict[str, Any]) -> dict[str, Any]:
    if not confine.available():
        return {"ok": False, "error": "the sandbox is unavailable, so the push did not run", "output": ""}
    branch = str(detail.get("branch") or "")
    head = str(detail.get("head") or "")
    now = _git(work, "rev-parse", "HEAD").strip()
    if head and now != head:
        return {"ok": False, "error": "the branch moved after this push was signed", "output": ""}
    if str(detail.get("kind") or "push") == "pr":
        title = str(detail.get("title") or "")
        made = subprocess.run(
            ["gh", "pr", "create", "--draft", "--title", title, "--head", branch],
            cwd=work,
            capture_output=True,
            text=True,
            check=False,
        )
    else:
        made = subprocess.run(
            ["git", "push", "origin", f"HEAD:refs/heads/{branch}"],
            cwd=work,
            capture_output=True,
            text=True,
            check=False,
        )
    output = made.stdout + made.stderr
    return {
        "ok": made.returncode == 0,
        "output": output,
        "error": "" if made.returncode == 0 else "the push did not finish",
    }


def approve_waiting(push_id: str) -> dict[str, Any]:
    """A person at the Mac approves one waiting push. The server cannot call this."""
    from airlie.devices.daemon import state

    data = state()
    detail = (data.get("pushes") or {}).get(push_id)
    if not isinstance(detail, dict):
        return {"ok": False, "error": "no push is waiting with that id", "output": ""}
    chat = str(detail.get("chat") or "")
    work = Path((data.get("workdirs") or {}).get(chat) or "")
    if not work.is_dir():
        return {"ok": False, "error": "this chat has no checkout on this Mac", "output": ""}
    result = _finish_push(work, detail)
    if result["ok"]:
        waiting = dict(data.get("pushes") or {})
        waiting.pop(push_id, None)
        data["pushes"] = waiting
        from airlie.devices.daemon import save_state

        save_state(data)
    return result


def current_branch(path: Path) -> str:
    found = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=path,
        capture_output=True,
        text=True,
        check=False,
    )
    return found.stdout.strip() if found.returncode == 0 else ""


def inventory(repos: list[str]) -> list[dict[str, str]]:
    out = []
    for raw in repos:
        path = Path(raw)
        if path.is_dir():
            out.append({"path": str(path), "name": repo_name(path), "branch": current_branch(path)})
    return out


def _checkout(data: dict[str, Any], repo: str) -> Path | None:
    for row in inventory(list(data.get("repos") or [])):
        if row["name"] == repo:
            return Path(row["path"])
    return None


def _workdir(data: dict[str, Any], message: dict[str, Any]) -> Path:
    chat = str(message.get("chat") or "")
    saved = (data.get("workdirs") or {}).get(chat)
    if not saved:
        raise PermissionError("this chat has no checkout on this Mac")
    return Path(saved)


def prepare(data: dict[str, Any], message: dict[str, Any]) -> dict[str, Any]:
    """Open the worktree or the live checkout. Live keeps the branch already checked out."""
    repo = str(message.get("repo") or "")
    mode = str(message.get("mode") or "worktree")
    chat = str(message.get("chat") or "")
    root = _checkout(data, repo)
    if root is None:
        return {"ok": False, "error": f"{repo} is not a repository on this Mac", "output": ""}
    if mode == "live":
        locks = dict(data.get("locks") or {})
        holder = locks.get(str(root))
        if holder and holder != chat:
            return {"ok": False, "error": "another task is using this checkout", "output": ""}
        locks[str(root)] = chat
        data["locks"] = locks
        work = root
        branch = current_branch(root)
    else:
        work = _home() / "worktrees" / chat
        branch = f"airlie/chat-{chat[-12:]}"
        if not work.exists():
            work.parent.mkdir(parents=True, exist_ok=True)
            base = str(message.get("base_ref") or "HEAD")
            made = subprocess.run(
                ["git", "worktree", "add", "-b", branch, str(work), base],
                cwd=root,
                capture_output=True,
                text=True,
                check=False,
            )
            if made.returncode != 0:
                return {"ok": False, "error": made.stderr.strip() or "could not add a worktree", "output": ""}
    dirs = dict(data.get("workdirs") or {})
    dirs[chat] = str(work)
    data["workdirs"] = dirs
    from airlie.devices.daemon import save_state

    save_state(data)
    return {"ok": True, "output": str(work), "branch": branch, "error": ""}


def release(data: dict[str, Any], message: dict[str, Any]) -> dict[str, Any]:
    chat = str(message.get("chat") or "")
    locks = {path: holder for path, holder in dict(data.get("locks") or {}).items() if holder != chat}
    data["locks"] = locks
    dirs = dict(data.get("workdirs") or {})
    dirs.pop(chat, None)
    data["workdirs"] = dirs
    from airlie.devices.daemon import save_state

    save_state(data)
    return {"ok": True, "output": "", "error": ""}


async def run_command(work: Path, command: str | list[str], send: Send, op_id: str) -> dict[str, Any]:
    if not confine.available():
        return {"ok": False, "error": "the sandbox is unavailable, so the command did not run", "output": ""}
    if isinstance(command, list):
        argv = [str(p) for p in command]
        shell = False
    else:
        argv = ["/bin/sh", "-c", command]
        shell = True
    roots = confine.writable_roots(work)
    denied = [str(p) for p in credential_roots()]
    wrapped = confine.argv(argv if not shell else argv, roots, deny_read=denied)
    env = {k: v for k, v in os.environ.items() if k in {"PATH", "HOME", "USER", "TMPDIR", "LANG", "TERM"}}
    proc = await asyncio.create_subprocess_exec(
        *wrapped,
        cwd=work,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    chunks: list[str] = []
    assert proc.stdout is not None
    while True:
        piece = await proc.stdout.read(1024)
        if not piece:
            break
        text = piece.decode(errors="replace")
        chunks.append(text)
        await send({"type": "chunk", "id": op_id, "text": text})
    rc = await proc.wait()
    output = "".join(chunks)
    return {"ok": rc == 0, "output": output, "error": "" if rc == 0 else f"exit {rc}", "rc": rc}


def file_op(work: Path, message: dict[str, Any]) -> dict[str, Any]:
    op = message.get("op")
    try:
        if op == "list":
            target = inside(work, str(message.get("path") or "."))
            names = sorted(p.name for p in target.iterdir() if p.name not in SKIP)
            return {"ok": True, "output": "\n".join(names), "error": ""}
        if op == "read":
            target = inside(work, str(message["path"]))
            return {"ok": True, "output": target.read_text(), "error": ""}
        if op == "write":
            target = inside(work, str(message["path"]))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(message.get("content") or ""))
            return {"ok": True, "output": "", "error": ""}
        if op == "edit":
            target = inside(work, str(message["path"]))
            text = target.read_text()
            old, new = str(message.get("old") or ""), str(message.get("new") or "")
            if text.count(old) != 1:
                return {"ok": False, "error": "the text to replace was not found once", "output": ""}
            target.write_text(text.replace(old, new, 1))
            return {"ok": True, "output": "", "error": ""}
        if op == "search":
            needle = str(message.get("query") or "")
            hits = []
            for path in work.rglob("*"):
                if not path.is_file() or any(part in SKIP for part in path.parts):
                    continue
                try:
                    inside(work, str(path.relative_to(work)))
                    body = path.read_text(errors="replace")
                except (OSError, PermissionError, ValueError):
                    continue
                for n, line in enumerate(body.splitlines(), 1):
                    if needle in line:
                        hits.append(f"{path.relative_to(work)}:{n}:{line}")
            return {"ok": True, "output": "\n".join(hits[:200]), "error": ""}
    except (OSError, PermissionError, KeyError) as e:
        return {"ok": False, "error": str(e), "output": ""}
    return {"ok": False, "error": "unknown file operation", "output": ""}


async def handle(
    message: dict[str, Any],
    data: dict[str, Any],
    send: Send | None = None,
    journal: Journal | None = None,
) -> dict[str, Any] | None:
    async def emit(payload: dict[str, Any]) -> None:
        if send is not None:
            await send(payload)

    kind = message.get("type")
    if kind == "ping":
        return {"type": "pong"}
    if kind == "status":
        return {
            "type": "status",
            "paused": bool(data.get("paused")),
            "repos": inventory(list(data.get("repos") or [])),
        }
    if kind == "add_rule":
        return {"type": "error", "id": message.get("id"), "error": "standing rules are added only on the Mac"}
    if kind != "op":
        return {"type": "error", "id": message.get("id"), "error": "this Mac does not run that"}
    op_id = str(message.get("id") or "")
    book = journal or Journal(_home() / "journal.sqlite")
    stored = book.begin(op_id) if op_id else None
    if stored is not None:
        return {"type": "result", "id": op_id, **stored}
    if data.get("paused"):
        result = {"ok": False, "error": "this Mac is paused", "output": ""}
        book.finish(op_id, result)
        return {"type": "result", "id": op_id, **result}
    op = message.get("op")
    if op in {"push", "pr"}:
        from airlie.devices.push import verify_push

        raw_detail = message.get("detail")
        detail: dict[str, Any] = raw_detail if isinstance(raw_detail, dict) else {}
        raw_assertion = message.get("assertion")
        assertion: dict[str, Any] = raw_assertion if isinstance(raw_assertion, dict) else {}
        push_id = str(message.get("push_id") or op_id)
        saved, rp_id, origin = _saved_trust()
        # The server's claim, and any rp or origin it sends, are ignored. Only the saved trust counts.
        if not verify_push(assertion, detail, saved, rp_id, origin):
            _remember_push(data, push_id, detail)
            result = {"ok": False, "error": "the push is waiting at the Mac", "output": ""}
        else:
            try:
                result = _finish_push(_workdir(data, message), detail)
            except PermissionError as e:
                result = {"ok": False, "error": str(e), "output": ""}
    elif op == "push_subject":
        try:
            work = _workdir(data, message)
        except PermissionError as e:
            result = {"ok": False, "error": str(e), "output": ""}
        else:
            kind = "pr" if message.get("kind") == "pr" else "push"
            detail = push_detail(
                work,
                str(message.get("repo") or ""),
                str(message.get("chat") or ""),
                kind,
                str(message.get("title") or ""),
            )
            result = {"ok": True, "output": "", "error": "", "detail": detail}
    elif op == "prepare":
        result = prepare(data, message)
    elif op == "release":
        result = release(data, message)
    elif op == "probe":
        repo = str(message.get("repo") or "")
        command = message.get("command") or ""
        verdict, why = decide(command, repo, home=_home(), approved=False)
        result = {"ok": verdict == "allow", "verdict": verdict, "output": why, "error": ""}
    elif op in {"read", "write", "edit", "list", "search"}:
        result = file_op(_workdir(data, message), message)
    elif op == "run":
        repo = str(message.get("repo") or "")
        command = message.get("command") or ""
        verdict, why = decide(
            command,
            repo,
            home=_home(),
            approved=bool(message.get("approved")),
            approved_command=message.get("approved_command"),
        )
        if verdict == "deny":
            result = {"ok": False, "error": why, "output": ""}
        elif verdict == "ask":
            result = {"ok": False, "error": "needs approval", "verdict": "ask", "output": why}
        else:
            result = await run_command(_workdir(data, message), command, emit, op_id)
    else:
        result = {"ok": False, "error": "unknown operation", "output": ""}
    if op_id:
        book.finish(op_id, result)
    return {"type": "result", "id": op_id, **result}
