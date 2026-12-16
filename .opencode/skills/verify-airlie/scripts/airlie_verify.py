"""airlie-verify: launch an isolated airlie serve with a scripted fake engine, so an agent can drive the
real app (HTTP API and Vue UI) and prove behavior without models, secrets or the user's state."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROLES = ("architect", "summarizer", "judge", "aggregator", "coder", "product", "tester")
API_KEY = "verify-admin-key"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


FAKE_ENGINE = r'''
"""A tiny OpenAI-compatible engine on 127.0.0.1: answers /v1/models and every chat completion with REPLY."""
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

REPLY = sys.argv[2] if len(sys.argv) > 2 else "ok"
PORT = int(sys.argv[1])

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, body, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        if self.path.endswith("/models"):
            self._send(200, json.dumps({"data": [{"id": "base"}]}).encode())
        else:
            self._send(404, b"{}")
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        if body.get("stream"):
            frames = [
                {"choices": [{"index": 0, "delta": {"content": REPLY}, "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            ]
            sse = "".join(f"data: {json.dumps(f)}\n\n" for f in frames) + "data: [DONE]\n\n"
            self._send(200, sse.encode(), "text/event-stream")
        else:
            self._send(200, json.dumps({"choices": [{"message": {"role": "assistant", "content": REPLY},
                                                     "finish_reason": "stop"}]}).encode())

HTTPServer(("127.0.0.1", PORT), H).serve_forever()
'''


def _write_config(root: Path) -> None:
    """The least airlie.yaml the app starts with (mirrors tests/e2e/conftest._config): one http engine at
    127.0.0.1:<eport> (the fake engine, written into the config by `up`), the required roles, state under
    root. No real engine is reached."""
    import hashlib

    import yaml

    for r in ROLES:
        (root / f"{r}.md").write_text("x")
    (root / "chat.md").write_text("---\nroutable: false\n---\nYou are the chat role.\n")

    # a tiny vendored-superpowers tree (tests.support.serve_chat.superpowers_tree's shape): the turn route
    # refuses with 503 without a readable library + MANIFEST.sha256
    sp = root / "superpowers"
    for name, desc in (
        ("using-superpowers", "Use when starting any conversation"),
        ("brainstorming", "Use before any creative work"),
    ):
        d = sp / "skills" / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n---\nBODY\n")
    (sp / "airlie-tools.md").write_text("TOOLS MAPPING\n")
    files = sorted(p for p in sp.rglob("*") if p.is_file())
    lines = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(sp).as_posix()}" for p in files]
    (sp / "MANIFEST.sha256").write_text("\n".join(lines) + "\n")

    data = {
        "version": 1,
        "engines": {"main": {"kind": "http", "base_url": "http://127.0.0.1:9/v1", "models": ["base"]}},
        "models": {"base": {}},
        "roles": {
            **{r: {"prompt": f"{r}.md", "model": "base"} for r in ROLES},
            "chat": {"prompt": "chat.md", "model": "base"},
        },
        "chat": {"superpowers": {"path": str(sp)}},
        "observability": {"state_dir": str(root / "state")},
    }
    for name, summary in (
        ("coder", "writes the code"),
        ("architect", "designs the change"),
        ("product", "speaks for the user"),
        ("tester", "proves it works"),
    ):
        data["roles"][name]["summary"] = summary
    (root / "airlie.yaml").write_text(yaml.safe_dump(data))


def cmd_up(args: argparse.Namespace) -> None:
    root = Path(tempfile.mkdtemp(prefix="airlie-verify-")) if args.state is None else Path(args.state)
    root.mkdir(parents=True, exist_ok=True)
    port = args.port or _free_port()
    eport = _free_port()
    (root / "fake_engine.py").write_text(FAKE_ENGINE)
    _write_config(root)

    engine = subprocess.Popen(
        [sys.executable, str(root / "fake_engine.py"), str(eport), args.reply],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    # point the config's engine at the fake engine just started
    import yaml

    cfg_path = root / "airlie.yaml"
    cfg = yaml.safe_load(cfg_path.read_text())
    cfg["engines"]["main"]["base_url"] = f"http://127.0.0.1:{eport}/v1"
    cfg_path.write_text(yaml.safe_dump(cfg))

    with open(root / "serve.log", "w") as serve_log:
        serve = subprocess.Popen(
            [
                "uv",
                "run",
                "--quiet",
                "airlie",
                "serve",
                "-c",
                str(cfg_path),
                "--port",
                str(port),
                "--api-key",
                API_KEY,
            ],
            stdout=serve_log,
            stderr=subprocess.STDOUT,
        )
    deadline = time.time() + 90
    up = False
    while time.time() < deadline:
        try:
            import urllib.request

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                if r.status == 200:
                    up = True
                    break
        except Exception:
            time.sleep(0.5)
    if not up:
        print(f"serve did not come up; log:\n{(root / 'serve.log').read_text()[-2000:]}", file=sys.stderr)
        serve.kill()
        engine.kill()
        sys.exit(1)

    print(
        json.dumps(
            {
                "url": f"http://127.0.0.1:{port}",
                "state_dir": str(root / "state"),
                "root": str(root),
                "api_key": API_KEY,
                "serve_pid": serve.pid,
                "engine_pid": engine.pid,
                "log": str(root / "serve.log"),
            },
            indent=2,
        )
    )


def cmd_doctor(args: argparse.Namespace) -> None:
    import urllib.request

    url = args.url.rstrip("/")
    try:
        with urllib.request.urlopen(f"{url}/health", timeout=5) as r:
            body = json.loads(r.read())
        print(
            f"{url}: {r.status} status={body.get('status')} commit={body.get('commit', '?')[:8]} "
            f"roles={len(body.get('roles', []))} — instance is up and answering"
        )
    except Exception as exc:
        print(f"{url}: DOWN ({exc})")
        sys.exit(1)


def cmd_down(args: argparse.Namespace) -> None:
    for pid in (args.serve_pid, args.engine_pid):
        if pid:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGTERM)
    print("stopped what this run started")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    up = sub.add_parser("up", help="launch an isolated serve + fake engine; prints JSON with url/pids")
    up.add_argument("--port", type=int, default=0)
    up.add_argument("--state", help="reuse a state dir instead of a fresh temp one")
    up.add_argument("--reply", default="ok", help="what the fake engine answers every completion with")
    up.set_defaults(fn=cmd_up)

    doc = sub.add_parser("doctor", help="is this instance worth driving?")
    doc.add_argument("--url", required=True)
    doc.add_argument("--api-key", default=API_KEY)
    doc.set_defaults(fn=cmd_doctor)

    down = sub.add_parser("down", help="stop the pids `up` printed")
    down.add_argument("--serve-pid", type=int, required=True)
    down.add_argument("--engine-pid", type=int, required=True)
    down.set_defaults(fn=cmd_down)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
