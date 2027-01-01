"""A turn whose engine cannot be reached says so instead of going quiet.

serve used to open the SSE stream before it talked to the engine, so an unreachable engine left the browser
with a 200 and no frames at all: nothing on screen, and nothing in the server log pointing at the engine. The
turn now asks the engine for its model list first, on a client of its own, and refuses with 502 before it
takes a thread, a run slot, or a VM.

The refusals run through a failing transport at the app's own seam — no socket. httpx's client writes the
effective timeout into the request's extensions before the transport sees it, so the double records the bound
the prober actually applied: the probe's own 5 s, not the turn engine's 600 s. The failing transport answers
turns normally, so a turn that ran anyway lands in the scripted upstream's bodies — the ordering is pinned,
not assumed. What no double can pin is httpx's own timeout machinery firing against a genuinely hanging
connection: that is the library's contract, and under CI's network-off a dead engine fails its connect at
once, so the timeout path is not even the one CI runs.

The healthy case streams through the app's faked transport, which the default prober shares (create_app
wires its transport into EngineProber), so the probe asks /models through the same scripted upstream —
which answers that route itself and records it apart from the turns.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from airlie.auth.principal import SESSION_COOKIE
from airlie.auth.store import AuthStore
from airlie.chat.engine_probe import ENGINE_PROBE_TIMEOUT_S, EngineOffline, EngineProber
from airlie.serve.app import create_app
from tests.support.serve_chat import ScriptedUpstream, Text, chat_cfg
from tests.unit.serve_helpers import TestClient

ELSEWHERE = ("10.0.0.5", 40000)
ENGINE = "http://engine:8000/v1"


class ProbeFailingTransport(httpx.MockTransport):
    """The probe's /models fails with `fail`; the turn's own requests still answer through `up`, so a turn
    that ran anyway is visible in up.bodies. Each probe request records the timeout the client applied."""

    def __init__(self, fail: Exception, up: ScriptedUpstream) -> None:
        self.fail = fail
        self.up = up
        self.probe_timeouts: list[dict[str, Any]] = []
        super().__init__(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            self.probe_timeouts.append(dict(request.extensions.get("timeout", {})))
            raise self.fail
        return self.up(request)


def client(
    tmp_path: Path, up: ScriptedUpstream, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> TestClient:
    """A server whose engine lives at `base_url`. With no `transport` the probe shares the app's faked
    transport; a ProbeFailingTransport stands in for an engine that cannot be reached."""
    conf = chat_cfg(tmp_path)
    conf.engines["main"].base_url = base_url
    store = AuthStore(tmp_path / "auth.sqlite")
    pat = store.add_user("Pat", "member")
    app = create_app(conf, transport=transport or httpx.MockTransport(up), auth_store=store)
    cookie = {"Cookie": f"{SESSION_COOKIE}={store.make_session(pat.id, 30)}"}
    return TestClient(app, client=ELSEWHERE, headers=cookie)


def turn(c: TestClient) -> tuple[int, list[dict[str, Any]]]:
    """Send one turn and report its status and its SSE frames."""
    msg = {"id": "u1", "role": "user", "parts": [{"type": "text", "text": "hello"}]}
    body = {"id": "t1", "kind": "plain", "messages": [msg]}
    frames: list[dict[str, Any]] = []
    with c.stream("POST", "/v1/airlie/chat/turn", json=body) as r:
        if r.status_code != 200:
            r.read()
            return r.status_code, []
        for line in r.iter_lines():
            if not line.startswith("data:"):
                continue
            payload = line[len("data:") :].strip()
            if not payload or payload == "[DONE]":
                continue
            frames.append(json.loads(payload))
    return r.status_code, frames


def refused(tmp_path: Path, fail: Exception) -> tuple[TestClient, ProbeFailingTransport]:
    """A turn against an engine whose probe fails with `fail`; the upstream answers turns, so anything the
    turn still sent is recorded there."""
    up = ScriptedUpstream(Text("hi there"))
    failing = ProbeFailingTransport(fail, up)
    return client(tmp_path, up, ENGINE, transport=failing), failing


def test_an_unreachable_engine_is_refused_with_502_before_it_takes_anything(tmp_path: Path) -> None:
    c, failing = refused(tmp_path, httpx.ConnectError("connection refused"))
    status, frames = turn(c)

    assert status == 502, f"a dead engine answered {status} with frames {frames}"
    assert failing.up.bodies == [], "an unreachable engine must not also be sent the turn"
    # the probe asked on its own bound, not the turn engine's 600 s
    assert failing.probe_timeouts, "the probe never ran"
    for t in failing.probe_timeouts:
        assert t.get("connect") == ENGINE_PROBE_TIMEOUT_S and t.get("read") == ENGINE_PROBE_TIMEOUT_S
    # nothing was taken for a turn that never ran: no thread row, so the next one is still fresh
    assert c.get("/v1/airlie/chat/threads").json() == []


def test_a_probe_that_ends_in_a_timeout_is_refused_too(tmp_path: Path) -> None:
    """A refused connect and a timed-out one are the same EngineOffline to the turn; which exception the
    real client ends a hang with is httpx's contract, not this test's (see the module docstring)."""
    c, _failing = refused(tmp_path, httpx.ConnectTimeout("the probe held its own bound"))
    status, _frames = turn(c)

    assert status == 502
    assert c.get("/v1/airlie/chat/threads").json() == []


def test_a_reachable_engine_streams_and_its_probe_is_not_the_turns_call(tmp_path: Path) -> None:
    scripted = ScriptedUpstream(Text("hi there"))
    c = client(tmp_path, scripted, ENGINE)
    status, frames = turn(c)

    assert status == 200
    kinds = [f["type"] for f in frames]
    assert "error" not in kinds
    assert kinds[0] == "start" and "finish" in kinds
    assert "".join(f.get("delta", "") for f in frames if f["type"] == "text-delta") == "hi there"
    assert len(scripted.bodies) == 1, "the pre-flight spent no scripted turn reply"
    assert len(scripted.probes) == 1, "the pre-flight asked the engine for its model list"


def test_the_prober_treats_an_answer_with_a_status_as_reachable() -> None:
    """A server that answers 401 or 404 is up; only the transport failing means the turn cannot run."""

    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "api key required"})

    async def ask() -> None:
        await EngineProber(httpx.MockTransport(refuse))("http://engine:8000/v1")

    asyncio.run(ask())  # no EngineOffline


def test_the_prober_reports_no_engine_at_all() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    async def ask() -> None:
        await EngineProber(httpx.MockTransport(down))("http://engine:8000/v1")

    with pytest.raises(EngineOffline) as raised:
        asyncio.run(ask())
    assert "http://engine:8000/v1/models" in str(raised.value)
