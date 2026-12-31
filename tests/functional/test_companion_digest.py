"""The memory loop end to end through the real app: a plain chat turn completes, the background
pass distills its messages into the owner's knowledge, and `recall`/`remember` read and write the
same store on a later turn. The trigger, the tools, the engine seam and the store are the real
ones; only the wire is scripted."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx

from airlie.auth.principal import SESSION_COOKIE
from airlie.auth.store import AuthStore
from airlie.companion.store import CompanionStore
from airlie.serve.app import create_app
from tests.support.serve_chat import Call, ScriptedUpstream, Text, chat_cfg
from tests.unit.serve_helpers import TestClient

DISTILLER_REPLY = Text(
    '{"kind": "preference", "text": "Prefers the morning swim."}\n'
    '{"kind": "fact", "text": "Lives in Atlanta."}'
)


class FakeCursor:
    def __init__(self, rows: list[tuple] | None = None, rowcount: int = 0) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    def fetchone(self) -> tuple | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple]:
        return list(self._rows)


class FakeConnection:
    """Answers the statements the loop issues: the DDL, the watermark read, the inserts, the search."""

    def __init__(self) -> None:
        self.knowledge: list[dict[str, object]] = []
        self.statements: list[str] = []

    def execute(self, sql: str, params: tuple = ()) -> FakeCursor:
        self.statements.append(sql)
        if sql.startswith("create"):
            return FakeCursor()
        if sql.startswith("insert into knowledge"):
            names = (
                "id",
                "owner",
                "text",
                "kind",
                "source",
                "trust",
                "source_thread",
                "source_seq",
                "origin_chat",
                "origin_thread",
                "embedding",
            )
            self.knowledge.append(dict(zip(names, params, strict=True)))
            return FakeCursor(rowcount=1)
        if sql.startswith("select coalesce(max(source_seq)"):
            no_seq, owner, thread = params
            seqs = [
                int(r["source_seq"])
                for r in self.knowledge
                if r["owner"] == owner and r["source_thread"] == thread
            ]
            return FakeCursor([(max(seqs) if seqs else int(no_seq),)])
        if sql.startswith("select id, text, kind, source, trust, coalesce"):
            owner, limit, query = params[1], params[-1], str(params[0]).lower()
            words = query.split()
            scored = []
            for row in self.knowledge:
                if row["owner"] != owner:
                    continue
                text = str(row["text"]).lower()
                score = float(query in text) + 0.5 * float(any(w in text for w in words))
                scored.append((row, score))
            scored.sort(key=lambda pair: (-pair[1], str(pair[0]["id"])))
            return FakeCursor(
                [(r["id"], r["text"], r["kind"], r["source"], r["trust"], s) for r, s in scored[:limit]]
            )
        raise AssertionError(f"unexpected SQL: {sql}")

    def close(self) -> None:
        pass


def world(tmp_path: Path, *replies: Any) -> dict[str, Any]:
    cfg = chat_cfg(tmp_path, distiller=True)
    auth = AuthStore(tmp_path / "auth.sqlite")
    noah = auth.add_user("Noah", "member")
    conn = FakeConnection()
    store = CompanionStore(connect=lambda: conn)
    # ScriptedUpstream answers in order: by default the turn's reply, then the distiller's points
    up = ScriptedUpstream(*(replies or (Text("hi there"), DISTILLER_REPLY)))
    app = create_app(cfg, transport=httpx.MockTransport(up), auth_store=auth, companion=store)
    return {
        "app": app,
        "conn": conn,
        "store": store,
        "up": up,
        "noah": noah,
        "cookie": {SESSION_COOKIE: auth.make_session(noah.id, 30)},
    }


def turn(client: TestClient, thread_id: str, message_id: str, text: str) -> Any:
    msg = {"id": message_id, "role": "user", "parts": [{"type": "text", "text": text}]}
    return client.post("/v1/airlie/chat/turn", json={"id": thread_id, "kind": "plain", "messages": [msg]})


def test_a_completed_plain_turn_distills_into_the_owners_knowledge(tmp_path: Path) -> None:
    w = world(tmp_path)
    # `with` keeps the app's loop alive between requests: the digest rides the turn's end as a
    # background task, and a loop that stops with the request would never run it.
    with TestClient(w["app"], client=("10.0.0.5", 40000)) as client:
        client.cookies.update(w["cookie"])
        made = client.post("/v1/airlie/chat/threads", json={"kind": "plain"}).json()
        r = turn(client, made["id"], "u1", "I love swimming in the morning")
        assert r.status_code == 200, r.text
        # Wait for the background pass, then read the store.
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not w["conn"].knowledge:
            time.sleep(0.02)
    rows = w["conn"].knowledge
    assert [row["text"] for row in rows] == ["Prefers the morning swim.", "Lives in Atlanta."]
    assert rows[0]["source"] == "digest" and rows[0]["trust"] == 2  # F4: trust comes from the source
    assert rows[0]["owner"] == w["noah"].id  # the owner is the principal's, never a request field
    assert rows[0]["source_thread"] == made["id"]
    assert rows[0]["source_seq"] == 1  # the user message and the assistant reply are both covered
    # The background set drains when the pass completes: a done-callback that fails to discard
    # would leave every finished task in the set serve's shutdown waits on, and throw per turn.
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and w["app"].state.chat_prewarms:
        time.sleep(0.02)
    assert not w["app"].state.chat_prewarms, "the digest task never left the background set"


def test_recall_returns_what_the_digest_stored(tmp_path: Path) -> None:
    w = world(
        tmp_path,
        Text("hi there"),
        DISTILLER_REPLY,
        Call("recall", {"query": "morning swim"}),
        Text("Yes — you prefer the morning swim."),
    )
    with TestClient(w["app"], client=("10.0.0.5", 40000)) as client:
        client.cookies.update(w["cookie"])
        made = client.post("/v1/airlie/chat/threads", json={"kind": "plain"}).json()
        assert turn(client, made["id"], "u1", "I love swimming in the morning").status_code == 200
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not w["conn"].knowledge:
            time.sleep(0.02)
        assert w["conn"].knowledge, "the digest never wrote; recall would have nothing to find"
        r = turn(client, made["id"], "u2", "what do you know about my swimming?")
        assert r.status_code == 200, r.text
    # The tool ran and its rendered points rode back to the engine as the tool result: the
    # follow-up request carries what recall returned.
    assert any("Prefers the morning swim." in json.dumps(body) for body in w["up"].bodies)


def test_recall_stays_out_of_a_shared_room(tmp_path: Path) -> None:
    """The leak fix: a turn that marks itself a shared room — a Telegram group, a business
    conversation — is not offered recall at all, so the person's private memory cannot be spoken
    into a room other people hear. remember stays offered: it only writes the actor's own memory."""
    w = world(tmp_path, Text("hi there"), DISTILLER_REPLY, Text("No memory access here."))
    with TestClient(w["app"], client=("10.0.0.5", 40000)) as client:
        client.cookies.update(w["cookie"])
        made = client.post("/v1/airlie/chat/threads", json={"kind": "plain"}).json()
        msg = {"id": "u1", "role": "user", "parts": [{"type": "text", "text": "what do you know about me?"}]}
        r = client.post(
            "/v1/airlie/chat/turn",
            json={"id": made["id"], "kind": "plain", "messages": [msg], "private": False},
        )
        assert r.status_code == 200, r.text
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not w["conn"].knowledge:
            time.sleep(0.02)
    tools = {t["function"]["name"] for t in w["up"].bodies[0].get("tools") or []}
    assert "remember" in tools
    assert "recall" not in tools


def test_remember_stores_a_user_stated_point(tmp_path: Path) -> None:
    w = world(
        tmp_path,
        Text("hi there"),
        DISTILLER_REPLY,
        Call("remember", {"text": "Noah is vegetarian", "kind": "preference"}),
        Text("Noted — I'll remember that."),
    )
    with TestClient(w["app"], client=("10.0.0.5", 40000)) as client:
        client.cookies.update(w["cookie"])
        made = client.post("/v1/airlie/chat/threads", json={"kind": "plain"}).json()
        assert turn(client, made["id"], "u1", "I love swimming in the morning").status_code == 200
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not w["conn"].knowledge:
            time.sleep(0.02)
        r = turn(client, made["id"], "u2", "please remember that I am vegetarian")
        assert r.status_code == 200, r.text
    stated = [row for row in w["conn"].knowledge if row["source"] == "user-stated"]
    assert [row["text"] for row in stated] == ["Noah is vegetarian"]
    assert stated[0]["trust"] == 3 and stated[0]["kind"] == "preference"
    assert stated[0]["owner"] == w["noah"].id
