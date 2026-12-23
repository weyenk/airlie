"""Live evidence via agent-browser, agent-device, and agent-tui (adapt from qwen-code)."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

LiveTool = Literal["agent-browser", "agent-device", "agent-tui"]

LIVE_TOOLS: tuple[LiveTool, ...] = ("agent-browser", "agent-device", "agent-tui")


@dataclass(frozen=True)
class LiveToolStatus:
    tool: LiveTool
    installed: bool
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "installed": self.installed,
            "status": "available" if self.installed else "missing",
            "detail": self.detail,
        }


def check_live_tools() -> list[LiveToolStatus]:
    """Whether each live-evidence CLI is on PATH. Airlie copies/adapts these from qwen-code."""
    out: list[LiveToolStatus] = []
    for name in LIVE_TOOLS:
        path = shutil.which(name)
        if path:
            out.append(LiveToolStatus(name, True, path))
        else:
            out.append(
                LiveToolStatus(
                    name,
                    False,
                    "not on PATH; install or copy/adapt from qwen-code — skip live checks that need it",
                )
            )
    return out


def should_run_live(
    *,
    effort: str,
    tool: LiveTool,
    surface_in_scope: bool,
    finding_needs_ui: bool,
) -> bool:
    """When a live session is appropriate. Low never. Medium: browser only. High: all three when in scope."""
    if effort == "low":
        return False
    if not (surface_in_scope or finding_needs_ui):
        return False
    if effort == "medium":
        return tool == "agent-browser"
    return True


def skip_record(tool: LiveTool, reason: str) -> dict[str, Any]:
    return {"tool": tool, "status": "skipped", "detail": reason}


def studio_url(requested: str, serve_url: str) -> str:
    """The Studio this server is on. A loopback guess such as :8080 is replaced by `serve_url`."""
    serve = (serve_url or "http://127.0.0.1:8090").rstrip("/")
    asked = requested.strip()
    if not asked:
        return serve
    parsed = urlparse(asked)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return serve
    host = (parsed.hostname or "").lower()
    if host in ("127.0.0.1", "localhost", "::1"):
        return serve
    return asked


def _run_live(argv: list[str], *, env: dict[str, str], timeout_s: float) -> tuple[int, str]:
    try:
        done = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout_s,
            env=env,
        )
    except subprocess.TimeoutExpired as e:
        partial = e.stdout or ""
        if isinstance(partial, bytes):
            partial = partial.decode("utf-8", "replace")
        return 124, (partial + f"\ntimed out after {timeout_s:g}s").strip()
    except OSError as e:
        return 127, str(e)
    text = ((done.stdout or "") + (done.stderr or "")).strip()
    return done.returncode, text


def _clip(text: str, limit: int = 2500) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + f"\n… [{len(text) - limit} more chars]"


def run_live_evidence(*, serve_url: str, effort: str = "high") -> list[dict[str, Any]]:
    """Run the installed live-evidence CLIs and return records that carry their snapshot text."""
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "USER", "LOGNAME", "TMPDIR", "LANG")}
    socket_dir = Path("/tmp/ab")
    socket_dir.mkdir(parents=True, exist_ok=True)
    browser_env = {**env, "AGENT_BROWSER_SOCKET_DIR": str(socket_dir)}
    records: list[dict[str, Any]] = []
    statuses = {t.tool: t for t in check_live_tools()}
    url = studio_url("", serve_url)
    tools: tuple[LiveTool, ...] = ("agent-browser",) if effort == "medium" else LIVE_TOOLS
    if effort == "low":
        return [skip_record(tool, "low effort does not run live evidence") for tool in LIVE_TOOLS]

    browser = statuses["agent-browser"]
    if not browser.installed:
        records.append(skip_record("agent-browser", browser.detail))
    else:
        rc, opened = _run_live(
            ["agent-browser", "--session", "r", "open", url], env=browser_env, timeout_s=60
        )
        src, snap = _run_live(["agent-browser", "--session", "r", "snapshot"], env=browser_env, timeout_s=60)
        _run_live(["agent-browser", "--session", "r", "close"], env=browser_env, timeout_s=20)
        ok = rc == 0 and src == 0 and "ERR_CONNECTION_REFUSED" not in opened
        records.append(
            {
                "tool": "agent-browser",
                "status": "captured" if ok else "failed",
                "target": url,
                "detail": _clip(f"{opened}\n{snap}"),
            }
        )
    if "agent-device" in tools:
        device = statuses["agent-device"]
        if not device.installed:
            records.append(skip_record("agent-device", device.detail))
        else:
            if sys.platform == "darwin":
                argv = [
                    "agent-device",
                    "open",
                    "com.apple.Safari",
                    "--platform",
                    "macos",
                    "--foreground",
                    "--session",
                    "r",
                ]
            else:
                argv = ["agent-device", "open", "Safari", "--foreground", "--session", "r"]
            rc, opened = _run_live(argv, env=env, timeout_s=120)
            _run_live(["agent-device", "close", "--session", "r"], env=env, timeout_s=30)
            ok = rc == 0 and "Opened:" in opened and "Snapshot:" in opened
            records.append(
                {
                    "tool": "agent-device",
                    "status": "captured" if ok else "failed",
                    "detail": _clip(opened),
                }
            )
    if "agent-tui" in tools:
        tui = statuses["agent-tui"]
        if not tui.installed:
            records.append(skip_record("agent-tui", tui.detail))
        else:
            rc, ran = _run_live(
                ["agent-tui", "run", "--session", "r", "--", "/bin/echo", "airlie-review-tui"],
                env=env,
                timeout_s=30,
            )
            src, snap = _run_live(["agent-tui", "snapshot", "--session", "r"], env=env, timeout_s=30)
            _run_live(["agent-tui", "close", "--session", "r"], env=env, timeout_s=20)
            ok = rc == 0 and "airlie-review-tui" in ran
            records.append(
                {
                    "tool": "agent-tui",
                    "status": "captured" if ok else "failed",
                    "detail": _clip(f"{ran}\n{snap}" if src == 0 else ran),
                }
            )
    return records


def browser_session_hint(*, session: str, url: str) -> str:
    """Shell hints reusing Airlie's visual_signin / agent-browser habit (not a new CLI)."""
    session_q = shlex.quote(session)
    url_q = shlex.quote(url)
    return (
        f"# Live browser check (agent-browser; same CLI as task visual)\n"
        f"mkdir -p /tmp/ab\n"
        f"AGENT_BROWSER_SOCKET_DIR=/tmp/ab agent-browser --session {session_q} open {url_q}\n"
        f"# optional sign-in for Studio: scripts/visual_signin.sh --session {session_q} --url {url_q}\n"
        f"AGENT_BROWSER_SOCKET_DIR=/tmp/ab agent-browser --session {session_q} snapshot\n"
    )


def device_session_hint(*, app: str, session: str = "r") -> str:
    session_q = shlex.quote(session)
    if sys.platform == "darwin":
        target = "com.apple.Safari" if app in ("", "Safari", "safari") else app
        app_q = shlex.quote(target)
        return (
            f"# Live device check (agent-device; adapt from qwen-code — do not invent a new CLI)\n"
            f"# `open` starts the session and returns the interactive snapshot. Keep that text.\n"
            f"agent-device open {app_q} --platform macos --foreground --session {session_q}\n"
            f"agent-device close --session {session_q}\n"
        )
    app_q = shlex.quote(app)
    return (
        f"# Live device check (agent-device; adapt from qwen-code — do not invent a new CLI)\n"
        f"# `open` starts the session and returns the interactive snapshot. Keep that text.\n"
        f"agent-device open {app_q} --foreground --session {session_q}\n"
        f"agent-device snapshot -i --session {session_q}\n"
        f"agent-device close --session {session_q}\n"
    )


def tui_session_hint(*, command: str, session: str = "r") -> str:
    session_q = shlex.quote(session)
    try:
        argv = shlex.split(command)
    except ValueError:
        argv = [command]
    command_q = " ".join(shlex.quote(part) for part in argv) or shlex.quote(command)
    return (
        f"# Live TUI check (agent-tui; adapt from qwen-code — do not invent a new CLI)\n"
        f"agent-tui run --session {session_q} -- {command_q}\n"
        f"agent-tui snapshot --session {session_q}\n"
    )
