"""Repository tools that run on a paired Mac. File edits are their own operations, not a shell."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from airlie.chat.repo_tools import RepoChat
from airlie.devices.hub import DeviceHub
from airlie.tools.protocol import ToolContext, ToolResult
from airlie.tools.registry import ToolRegistry
from airlie.tools.sandbox import cap

ASK = frozenset({"shell", "git", "run_tests"})


class DeviceTool:
    def __init__(
        self,
        chat: RepoChat,
        hub: DeviceHub,
        name: str,
        description: str,
        parameters: dict[str, Any],
        approved: Any = None,
    ):
        self._chat = chat
        self._hub = hub
        self.name = name
        self.description = description
        self.parameters = parameters
        self._approved = approved

    async def _call(self, payload: dict[str, Any], ctx: ToolContext) -> ToolResult:
        assert self._chat.device_id
        chunks: list[str] = []

        async def on_chunk(text: str) -> None:
            chunks.append(text)

        result = await self._hub.call(
            self._chat.device_id,
            {
                **payload,
                "chat": self._chat.session_id,
                "repo": self._chat.repo,
                "mode": self._chat.working_mode,
                "id": uuid.uuid4().hex,
            },
            on_chunk=on_chunk,
            timeout_s=max(ctx.shell_timeout_s, 30) + 60,
        )
        output = str(result.get("output") or "") or "".join(chunks)
        if result.get("error") == "needs approval":
            return ToolResult(False, "error: this command needs the person's approval")
        if not result.get("ok"):
            return ToolResult(False, f"error: {result.get('error') or output}")
        return ToolResult(True, cap(output, ctx.output_cap_chars))

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if self.name == "read_file":
            return await self._call({"op": "read", "path": args["path"]}, ctx)
        if self.name == "write_file":
            payload = {"op": "write", "path": args["path"], "content": args.get("content")}
            return await self._call(payload, ctx)
        if self.name == "edit_file":
            return await self._call(
                {"op": "edit", "path": args["path"], "old": args.get("old"), "new": args.get("new")}, ctx
            )
        if self.name == "list_dir":
            return await self._call({"op": "list", "path": args.get("path") or "."}, ctx)
        if self.name == "grep":
            return await self._call({"op": "search", "query": args.get("pattern") or args.get("query")}, ctx)
        if self.name == "git":
            command: str | list[str] = ["git", *[str(a) for a in (args.get("args") or [])]]
        elif self.name == "run_tests":
            command = ctx.test_cmd or " ".join(ctx.test_steps)
            if not command:
                return ToolResult(False, "error: no test command configured for this repository")
        else:
            command = str(args.get("cmd") or "")
        yes = bool(self._approved and self._approved(self._chat.session_id, self.name, args))
        return await self._call(
            {"op": "run", "command": command, "approved": yes, "approved_command": command if yes else None},
            ctx,
        )


def device_registry(chat: RepoChat, ctx: ToolContext, names: Iterable[str]) -> ToolRegistry:
    from airlie.tools.fs import EditFile, Grep, ListDir, ReadFile, WriteFile
    from airlie.tools.shell import Git, RunTests, Shell

    linked = getattr(chat.box, "hub", None)
    if linked is None:
        raise ValueError("a Mac chat needs its device connection")
    specs: dict[str, Any] = {
        "read_file": ReadFile,
        "write_file": WriteFile,
        "edit_file": EditFile,
        "list_dir": ListDir,
        "grep": Grep,
        "shell": Shell,
        "git": Git,
        "run_tests": RunTests,
    }
    tools = []
    for name in names:
        spec = specs.get(name)
        if spec is None:
            continue
        said = getattr(chat.box, "said_yes", None)
        tools.append(DeviceTool(chat, linked, name, spec.description, spec.parameters, said))
    return ToolRegistry(tools, ctx)
