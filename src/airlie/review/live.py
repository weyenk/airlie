"""Live evidence via agent-browser, agent-device, and agent-tui (adapt from qwen-code)."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import Any, Literal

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


def browser_session_hint(*, session: str, url: str) -> str:
    """Shell hints reusing Airlie's visual_signin / agent-browser habit (not a new CLI)."""
    return (
        f"# Live browser check (agent-browser; same CLI as task visual)\n"
        f"agent-browser --session {session} open {url}\n"
        f"# optional sign-in for Studio: scripts/visual_signin.sh --session {session} --url {url}\n"
        f"agent-browser --session {session} snapshot\n"
    )


def device_session_hint(*, app: str) -> str:
    return (
        f"# Live device check (agent-device; adapt from qwen-code — do not invent a new CLI)\n"
        f"agent-device open {app}\n"
        f"agent-device snapshot\n"
    )


def tui_session_hint(*, command: str) -> str:
    return (
        f"# Live TUI check (agent-tui; adapt from qwen-code — do not invent a new CLI)\n"
        f"agent-tui run -- {command}\n"
        f"agent-tui snapshot\n"
    )
