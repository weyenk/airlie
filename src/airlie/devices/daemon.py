"""The Mac daemon: pair with a one-time code, keep the device token in the Keychain, dial the server.

Commands run only after the daemon's own rules allow them (see `policy`). A request the server calls
approved is still checked here.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx

SERVICE = "airlie-device"


def home() -> Path:
    return Path(os.environ.get("AIRLIE_DEVICE_HOME", "~/.local/state/airlie/device")).expanduser()


def _keychain_get(account: str) -> str | None:
    if sys.platform != "darwin" or os.environ.get("AIRLIE_DEVICE_HOME"):
        path = home() / account
        return path.read_text().strip() if path.exists() else None
    found = subprocess.run(
        ["security", "find-generic-password", "-s", SERVICE, "-a", account, "-w"],
        capture_output=True,
        text=True,
        check=False,
    )
    return found.stdout.strip() if found.returncode == 0 else None


def _keychain_set(account: str, secret: str) -> None:
    if sys.platform != "darwin" or os.environ.get("AIRLIE_DEVICE_HOME"):
        home().mkdir(parents=True, exist_ok=True)
        path = home() / account
        path.write_text(secret)
        path.chmod(0o600)
        return
    subprocess.run(
        ["security", "add-generic-password", "-U", "-s", SERVICE, "-a", account, "-w", secret],
        check=True,
        capture_output=True,
    )


def state() -> dict[str, Any]:
    path = home() / "state.json"
    if not path.exists():
        return {"repos": [], "paused": False}
    loaded = json.loads(path.read_text())
    return loaded if isinstance(loaded, dict) else {"repos": [], "paused": False}


def save_state(data: dict[str, Any]) -> None:
    home().mkdir(parents=True, exist_ok=True)
    path = home() / "state.json"
    path.write_text(json.dumps(data, indent=2) + "\n")
    path.chmod(0o600)


def pair(url: str, code: str, name: str) -> None:
    public_key = secrets.token_urlsafe(32)
    response = httpx.post(
        url.rstrip("/") + "/v1/airlie/devices/claim",
        json={"code": code, "name": name, "public_key": public_key},
        timeout=30,
    )
    response.raise_for_status()
    body = response.json()
    _keychain_set("token", body["token"])
    _keychain_set("device-id", body["id"])
    if body.get("passkey"):
        _keychain_set("passkey", str(body["passkey"]))
    # Trust the address the person typed, not a relying party the claim response names.
    from urllib.parse import urlparse

    paired = url.rstrip("/")
    host = urlparse(paired).hostname or "localhost"
    _keychain_set("rp-id", host)
    _keychain_set("origin", paired)
    data = state()
    data.update({"url": paired, "name": name, "device_id": body["id"]})
    save_state(data)
    print(f"paired {body['id']}")


def add_repo(path: str) -> None:
    root = Path(path).expanduser().resolve()
    if not (root / ".git").exists():
        raise SystemExit(f"{root} is not a git checkout")
    data = state()
    repos = list(data.get("repos") or [])
    if str(root) not in repos:
        repos.append(str(root))
    data["repos"] = repos
    save_state(data)
    print(root)


def set_paused(paused: bool) -> None:
    data = state()
    data["paused"] = paused
    save_state(data)
    print("paused" if paused else "running")


def show_status() -> None:
    data = state()
    print(json.dumps({**data, "paired": bool(_keychain_get("token"))}, indent=2))


async def run(url: str | None = None) -> None:
    import websockets

    token = _keychain_get("token")
    data = state()
    base = (url or data.get("url") or "").rstrip("/")
    if not token or not base:
        raise SystemExit("pair this Mac first: airlie device pair --url URL --code CODE")
    ws_url = base.replace("https://", "wss://").replace("http://", "ws://") + "/v1/airlie/devices/ws"
    from airlie.devices.journal import Journal
    from airlie.devices.ops import handle, inventory

    book = Journal(home() / "journal.sqlite")
    inflight: asyncio.Task[None] | None = None
    while True:
        try:
            headers = {"Authorization": f"Bearer {token}"}
            async with websockets.connect(ws_url, additional_headers=headers) as ws:
                current = state()
                await ws.send(
                    json.dumps(
                        {
                            "type": "status",
                            "paused": bool(current.get("paused")),
                            "repos": inventory(list(current.get("repos") or [])),
                        }
                    )
                )

                async def send(payload: dict[str, Any], socket: Any = ws) -> None:
                    await socket.send(json.dumps(payload))

                async for raw in ws:
                    message = json.loads(raw)
                    if message.get("type") == "hello":
                        continue
                    if inflight is not None and not inflight.done():
                        await inflight

                    async def work(msg: dict[str, Any] = message) -> None:
                        reply = await handle(msg, state(), send, book)
                        if reply is not None:
                            with contextlib.suppress(Exception):
                                await send(reply)  # the journal holds the result for the reconnect

                    inflight = asyncio.create_task(work())
                    await inflight
        except Exception as e:
            print(f"disconnected: {e}", file=sys.stderr)
            if inflight is not None and not inflight.done():
                await inflight  # finish the current command; start nothing new
            await asyncio.sleep(2)


def write_launch_agent() -> Path:
    """Write the per-user LaunchAgent that runs the daemon. It is not loaded until the person loads it."""
    agents = Path.home() / "Library" / "LaunchAgents"
    agents.mkdir(parents=True, exist_ok=True)
    path = agents / "com.airlie.device.plist"
    exe = sys.executable
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<plist version="1.0"><dict>\n'
        "  <key>Label</key><string>com.airlie.device</string>\n"
        "  <key>ProgramArguments</key><array>\n"
        f"    <string>{exe}</string><string>-m</string>"
        "<string>airlie.devices.daemon</string><string>run</string>\n"
        "  </array>\n"
        "  <key>RunAtLoad</key><true/>\n"
        "  <key>KeepAlive</key><true/>\n"
        "</dict></plist>\n"
    )
    return path


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="airlie device")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pair")
    p.add_argument("--url", required=True)
    p.add_argument("--code", required=True)
    p.add_argument("--name", default=os.uname().nodename)
    add = sub.add_parser("add-repo")
    add.add_argument("path")
    sub.add_parser("pause")
    sub.add_parser("resume")
    sub.add_parser("status")
    allow = sub.add_parser("allow")
    allow.add_argument("--repo", required=True)
    allow.add_argument("command", nargs="+")
    sub.add_parser("activity")
    sub.add_parser("pushes")
    approve = sub.add_parser("approve-push")
    approve.add_argument("push_id")
    sub.add_parser("launch-agent")
    run_p = sub.add_parser("run")
    run_p.add_argument("--url")
    args = parser.parse_args(argv)
    if args.cmd == "pair":
        pair(args.url, args.code, args.name)
    elif args.cmd == "add-repo":
        add_repo(args.path)
    elif args.cmd == "pause":
        set_paused(True)
    elif args.cmd == "resume":
        set_paused(False)
    elif args.cmd == "status":
        show_status()
    elif args.cmd == "allow":
        from airlie.devices.ops import repo_name
        from airlie.devices.policy import save_rule

        root = Path(args.repo).expanduser().resolve()
        save_rule(home(), args.command[0], list(args.command[1:]), repo_name(root))
        print("saved")
    elif args.cmd == "activity":
        from airlie.devices.journal import Journal

        book = Journal(home() / "journal.sqlite")
        for line in book.recent():
            print(line)
    elif args.cmd == "pushes":
        print(json.dumps(state().get("pushes") or {}, indent=2))
    elif args.cmd == "approve-push":
        from airlie.devices.ops import approve_waiting

        result = approve_waiting(args.push_id)
        print(result.get("output") or result.get("error") or "")
        if not result.get("ok"):
            raise SystemExit(1)
    elif args.cmd == "launch-agent":
        print(write_launch_agent())
    elif args.cmd == "run":
        asyncio.run(run(args.url))


if __name__ == "__main__":
    main()
