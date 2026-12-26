"""A dependency-free OpenAI-compatible stub engine for verifying the Telegram adapter end to end.

Airlie never hosts a model; `task doctor` and the chat turn only need `GET <base>/models` and
`POST <base>/chat/completions`. This stub answers both, streaming the completion in small deltas so
streaming replies can be observed without a real inference server. The model ids mirror the catalog
in `config/models.yaml`; when the catalog changes, update `MODELS` here.

    uv run python scripts/telegram_stub_engine.py [--port 8097]

Point `AIRLIE_WORKFLOW_BASE_URL` at `http://127.0.0.1:<port>` and run serve against it.
"""

from __future__ import annotations

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MODELS = [
    "Qwen4-35B-A3B-oQ4e-mtp",
    "Qwen3.8-Flash-Next-oQ3h-mtp",
    "Inkling-2-Mini-oQ3h-mtp",
    "NemoChonk-Nano-95B-A7B-Preview-oQ4e-mtp",
    "Qwen3-4B-Instruct-2507-4bit",
]
CHUNK_S = 0.15
"""Seconds between streamed deltas: slow enough that a 2s draft refresh shows real movement."""


def _completion(body: dict[str, Any]) -> str:
    text = ""
    for message in body.get("messages") or []:
        if message.get("role") == "user":
            parts = message.get("content")
            if isinstance(parts, str):
                text = parts
            elif isinstance(parts, list):
                text = " ".join(p.get("text", "") for p in parts if isinstance(p, dict))
            break
    excerpt = text.strip().splitlines()[0][:80] if text.strip() else "(empty message)"
    return f"stub engine reply to: {excerpt}"


def _chunks(reply: str) -> list[str]:
    words = reply.split(" ")
    out: list[str] = []
    for i in range(0, len(words), 3):
        piece = " ".join(words[i : i + 3])
        out.append(piece if not out else " " + piece)
    return out or [reply]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:  # silence per-line access logs
        return

    def _json(self, payload: Any, status: int = 200) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        if self.path.rstrip("/").endswith("/models"):
            self._json(
                {
                    "object": "list",
                    "data": [{"id": m, "object": "model", "owned_by": "stub"} for m in MODELS],
                }
            )
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:  # noqa: N802 - stdlib naming
        length = int(self.headers.get("Content-Length", "0"))
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._json({"error": "bad json"}, 400)
            return
        if not self.path.rstrip("/").endswith("/chat/completions"):
            self._json({"error": "not found"}, 404)
            return
        reply = _completion(body)
        if not body.get("stream"):
            self._json(
                {
                    "id": "chatcmpl-stub",
                    "object": "chat.completion",
                    "created": int(time.time()),
                    "model": body.get("model", MODELS[0]),
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": reply},
                            "finish_reason": "stop",
                        }
                    ],
                }
            )
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        for piece in _chunks(reply):
            # The wire shape is choices[0].delta.content; wrapping it one more level reads as empty.
            self._sse({"content": piece})
        self._sse({}, finish_reason="stop")
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def _sse(self, delta: dict[str, Any], *, finish_reason: str | None = None) -> None:
        chunk = {
            "id": "chatcmpl-stub",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": MODELS[0],
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
        }
        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.flush()
        time.sleep(CHUNK_S)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8097)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"stub engine on http://127.0.0.1:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
