"""The AI SDK UI message stream (v1) as a pure encoder: each call returns the SSE strings to send.

One part (text or reasoning) is open at a time; a tool call, a step boundary and the finish close it."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

STREAM_HEADERS: dict[str, str] = {
    "content-type": "text/event-stream",
    "cache-control": "no-cache",
    "x-vercel-ai-ui-message-stream": "v1",
    "x-accel-buffering": "no",
}
DONE = "data: [DONE]\n\n"


def sse(chunk: Mapping[str, Any]) -> str:
    """One event: compact JSON never holds a raw newline, so it stays on one `data:` line."""
    return "data: " + json.dumps(chunk, separators=(",", ":")) + "\n\n"


class StreamWriter:
    def __init__(self, message_id: str) -> None:
        self._message_id = message_id
        self._open: tuple[str, str] | None = None  # (kind, part id)
        self._parts = 0

    def start(self) -> list[str]:
        return [sse({"type": "start", "messageId": self._message_id}), sse({"type": "start-step"})]

    def text(self, delta: str) -> list[str]:
        return self._delta("text", delta)

    def reasoning(self, delta: str) -> list[str]:
        return self._delta("reasoning", delta)

    def tool_call(self, call_id: str, name: str, arguments: str) -> list[str]:
        try:
            parsed: Any = json.loads(arguments)
        except ValueError:
            parsed = {"_raw": arguments}
        return [
            *self._close(),
            sse({"type": "tool-input-start", "toolCallId": call_id, "toolName": name}),
            sse({"type": "tool-input-available", "toolCallId": call_id, "toolName": name, "input": parsed}),
        ]

    def tool_input_error(self, call_id: str, name: str, raw: str, error: str) -> list[str]:
        """A call whose arguments did not parse: the tool never runs, and the SDK shows the error on it."""
        return [
            *self._close(),
            sse({"type": "tool-input-start", "toolCallId": call_id, "toolName": name}),
            sse(
                {
                    "type": "tool-input-error",
                    "toolCallId": call_id,
                    "toolName": name,
                    "input": raw,
                    "errorText": error,
                }
            ),
        ]

    def tool_result(self, call_id: str, output: str, ok: bool) -> list[str]:
        if ok:
            return [sse({"type": "tool-output-available", "toolCallId": call_id, "output": output})]
        return [sse({"type": "tool-output-error", "toolCallId": call_id, "errorText": output})]

    def tool_approval_request(self, approval_id: str, call_id: str) -> list[str]:
        """The tool call at `call_id` waits for a person's yes: the client shows the request and answers it in
        its next turn's `approvals`. Sent after the call's own result so the part ends as requested."""
        return [sse({"type": "tool-approval-request", "approvalId": approval_id, "toolCallId": call_id})]

    def data(
        self, name: str, payload: Any, *, transient: bool = False, part_id: str | None = None
    ) -> list[str]:
        """A data part; one with `part_id` replaces the client's part of the same type and id."""
        chunk: dict[str, Any] = {"type": f"data-{name}"}
        if part_id is not None:
            chunk["id"] = part_id
        chunk["data"] = payload
        if transient:
            chunk["transient"] = True
        return [sse(chunk)]

    def tool_approval_response(self, approval_id: str, approved: bool) -> list[str]:
        """The person's answer to that request, on the call that waited for it."""
        return [sse({"type": "tool-approval-response", "approvalId": approval_id, "approved": approved})]

    def saved(self, parts: Sequence[Mapping[str, Any]]) -> list[str]:
        """The stored `parts` of a message this stream goes on with, as the chunks that rebuild them, then a
        new step. Only a reader that starts from nothing needs them; who sent the turn has the parts."""
        out: list[str] = []
        for i, part in enumerate(parts):
            kind = str(part.get("type") or "")
            if kind in ("text", "reasoning"):
                part_id = f"{self._message_id}-saved-{i}"
                out.append(sse({"type": f"{kind}-start", "id": part_id}))
                out.append(
                    sse({"type": f"{kind}-delta", "id": part_id, "delta": str(part.get("text") or "")})
                )
                out.append(sse({"type": f"{kind}-end", "id": part_id}))
            elif kind == "step-start":
                out.extend(self.next_step())
            elif kind.startswith("data-"):
                out.extend(self.data(kind.removeprefix("data-"), part.get("data"), part_id=part.get("id")))
            elif kind.startswith("tool-"):
                out.extend(self._saved_call(kind.removeprefix("tool-"), part))
        return [*out, *self.next_step()] if out else []

    def _saved_call(self, name: str, part: Mapping[str, Any]) -> list[str]:
        call_id, error = str(part["toolCallId"]), part.get("errorText")
        if "input" not in part:  # its arguments did not parse: it never ran
            return self.tool_input_error(call_id, name, str(part.get("rawInput") or ""), str(error or ""))
        out = self.tool_call(call_id, name, json.dumps(part["input"]))
        if error is not None:
            out.extend(self.tool_result(call_id, str(error), False))
        elif "output" in part:
            out.extend(self.tool_result(call_id, part["output"], True))
        approval = part.get("approval")
        if isinstance(approval, Mapping):  # after the result, as it was first sent: the call ends as asked
            out.extend(self.tool_approval_request(str(approval["id"]), call_id))
            if "approved" in approval:
                out.extend(self.tool_approval_response(str(approval["id"]), bool(approval["approved"])))
        return out

    def next_step(self) -> list[str]:
        return [*self._close(), sse({"type": "finish-step"}), sse({"type": "start-step"})]

    def error(self, text: str) -> list[str]:
        return [sse({"type": "error", "errorText": text})]

    def finish(self, usage: Mapping[str, Any]) -> list[str]:
        return [
            *self._close(),
            sse({"type": "finish-step"}),
            sse({"type": "finish", "messageMetadata": {"usage": dict(usage)}}),
            DONE,
        ]

    def _delta(self, kind: str, delta: str) -> list[str]:
        out: list[str] = []
        if self._open is None or self._open[0] != kind:
            out.extend(self._close())
            self._parts += 1
            self._open = (kind, f"{self._message_id}-{kind}-{self._parts}")
            out.append(sse({"type": f"{kind}-start", "id": self._open[1]}))
        out.append(sse({"type": f"{kind}-delta", "id": self._open[1], "delta": delta}))
        return out

    def _close(self) -> list[str]:
        if self._open is None:
            return []
        kind, part_id = self._open
        self._open = None
        return [sse({"type": f"{kind}-end", "id": part_id})]
