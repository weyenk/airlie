"""The digest end to end through the real app: a plain chat turn completes, the background pass
distills its messages into the owner's knowledge, and the rows land in the store. The trigger, the
engine seam and the store are the real ones; only the wire is scripted. Phase 6 extends this with
the recall side of the same loop."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import httpx

from airlie.auth.principal import SESSION_COOKIE
from airlie.auth.store import AuthStore
from airlie.companion.store import CompanionStore
from airlie.serve.app import create_app
from tests.support.serve_chat import ScriptedUpstream, Text, chat_cfg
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
    """Answers the statements a digest pass issues: the DDL, the watermark read, the inserts."""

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
        raise AssertionError(f"unexpected SQL: {sql}")

    def close(self) -> None:
        pass


def world(tmp_path: Path) -> dict[str, Any]:
    cfg = chat_cfg(tmp_path, distiller=True)
    auth = AuthStore(tmp_path / "auth.sqlite")
    noah = auth.add_user("Noah", "member")
    conn = FakeConnection()
    store = CompanionStore(connect=lambda: conn)
    # the turn's reply first, the distiller's points second: ScriptedUpstream answers in order
    up = ScriptedUpstream(Text("hi there"), DISTILLER_REPLY)
    app = create_app(cfg, transport=httpx.MockTransport(up), auth_store=auth, companion=store)
    return {
        "app": app,
        "conn": conn,
        "store": store,
        "noah": noah,
        "cookie": {SESSION_COOKIE: auth.make_session(noah.id, 30)},
    }


def test_a_completed_plain_turn_distills_into_the_owners_knowledge(tmp_path: Path) -> None:
    w = world(tmp_path)
    # `with` keeps the app's loop alive between requests: the digest rides the turn's end as a
    # background task, and a loop that stops with the request would never run it.
    with TestClient(w["app"], client=("10.0.0.5", 40000)) as client:
        client.cookies.update(w["cookie"])
        made = client.post("/v1/airlie/chat/threads", json={"kind": "plain"}).json()
        msg = {
            "id": "u1",
            "role": "user",
            "parts": [{"type": "text", "text": "I love swimming in the morning"}],
        }
        r = client.post("/v1/airlie/chat/turn", json={"id": made["id"], "kind": "plain", "messages": [msg]})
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
