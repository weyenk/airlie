"""A message that @names an agent: the roster reaches the chat model's system prompt so it can route the
question. The `task` tool is the delegation path and is reachable in every plain chat, named agent or not.
The engine is scripted."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from airlie.auth.principal import SESSION_COOKIE
from airlie.auth.store import AuthStore
from airlie.config.schema import ModelSpec
from airlie.serve.app import create_app
from tests.support.serve_chat import Call, ScriptedUpstream, Text, chat_cfg
from tests.unit.serve_helpers import TestClient

ELSEWHERE = ("10.0.0.5", 40000)


def make(tmp_path: Path) -> tuple[TestClient, ScriptedUpstream]:
    conf = chat_cfg(tmp_path, agents=["architect", "judge"])
    conf.models["other"] = ModelSpec(label="Other model")
    conf.engines["main"].models.append("other")
    up = ScriptedUpstream()

    async def live_ids() -> list[str]:
        return ["base", "other"]

    store = AuthStore(tmp_path / "auth.sqlite")
    pat = store.add_user("Pat", "member")
    app = create_app(conf, transport=httpx.MockTransport(up), auth_store=store, model_live_ids=live_ids)
    cookie = {"Cookie": f"{SESSION_COOKIE}={store.make_session(pat.id, 30)}"}
    return TestClient(app, client=ELSEWHERE, headers=cookie), up


def body(text: str, **extra: Any) -> dict[str, Any]:
    msg = {"id": "u1", "role": "user", "parts": [{"type": "text", "text": text}]}
    return {"id": "t1", "kind": "plain", "messages": [msg], **extra}


def system_of(req: dict[str, Any]) -> str:
    return next(m["content"] for m in req["messages"] if m["role"] == "system")


def tool_names(req: dict[str, Any]) -> list[str]:
    return [t["function"]["name"] for t in req.get("tools") or []]


def test_options_offers_the_agents_and_no_longer_a_persona_list(tmp_path: Path) -> None:
    c, _ = make(tmp_path)

    got = c.get("/v1/airlie/chat/options").json()

    assert {a["id"] for a in got["agents"]} == {"architect", "judge"}
    assert "personas" not in got


def test_a_message_naming_an_agent_puts_them_in_the_roster(tmp_path: Path) -> None:
    c, up = make(tmp_path)

    assert c.post("/v1/airlie/chat/turn", json=body("@architect review this")).status_code == 200

    system = system_of(up.bodies[0])
    assert "@architect" in system
    assert "@judge" not in system  # only who was addressed, so the prefix stays shared


def test_a_message_naming_an_agent_makes_task_reachable(tmp_path: Path) -> None:
    c, up = make(tmp_path)

    c.post("/v1/airlie/chat/turn", json=body("@architect review this"))

    assert "task" in tool_names(up.bodies[0])


def test_an_ordinary_message_has_no_roster_but_still_has_the_task_tool(tmp_path: Path) -> None:
    c, up = make(tmp_path)

    c.post("/v1/airlie/chat/turn", json=body("hello"))

    assert "## Agents" not in system_of(up.bodies[0])
    # the task tool is the chat's delegation path: a role or any allowed model, not only @named agents
    assert "task" in tool_names(up.bodies[0])


def test_an_email_address_or_a_path_namesnobody(tmp_path: Path) -> None:
    c, up = make(tmp_path)

    c.post("/v1/airlie/chat/turn", json=body("mail me@example.com, see src/@architect/x.py"))

    assert "## Agents" not in system_of(up.bodies[0])


def test_a_patch_sets_only_the_model(tmp_path: Path) -> None:
    c, up = make(tmp_path)
    t = c.post("/v1/airlie/chat/threads", json={"kind": "plain"}).json()

    assert c.patch(f"/v1/airlie/chat/threads/{t['id']}", json={"model": "other"}).status_code == 200
    assert c.patch(f"/v1/airlie/chat/threads/{t['id']}", json={"persona": "chief"}).status_code == 422

    assert c.post("/v1/airlie/chat/turn", json=body("hi", id=t["id"])).status_code == 200
    assert up.bodies[-1]["model"] == "other"


def test_a_thread_carries_no_persona(tmp_path: Path) -> None:
    c, _ = make(tmp_path)

    got = c.get("/v1/airlie/chat/threads/t1").json()

    assert "persona" not in got


def test_the_agents_answer_reaches_the_chat_model_which_may_ask_it_again(tmp_path: Path) -> None:
    """The round trip: the chat model routes the question to @architect with `task`, the agent answers on its
    own prompt, and that answer comes back as the tool's result so it can route another round."""
    up = ScriptedUpstream(
        Call("task", {"role": "architect", "prompt": "review this"}),  # the chat model routes it
        Text("it looks fine to me"),  # the agent answers
        Text("agreed, shipping it"),  # the chat model answers the person
    )
    conf = chat_cfg(tmp_path, agents=["architect", "judge"])
    store = AuthStore(tmp_path / "auth.sqlite")
    pat = store.add_user("Pat", "member")
    app = create_app(conf, transport=httpx.MockTransport(up), auth_store=store)
    cookie = {"Cookie": f"{SESSION_COOKIE}={store.make_session(pat.id, 30)}"}
    c = TestClient(app, client=ELSEWHERE, headers=cookie)

    assert c.post("/v1/airlie/chat/turn", json=body("@architect review this")).status_code == 200

    assert len(up.bodies) == 3
    asked = up.bodies[1]
    assert asked["messages"][0]["content"].strip() == "x"  # the architect's own prompt, not the chat's
    returned = up.bodies[2]["messages"]
    assert any(m["role"] == "tool" and "looks fine" in str(m.get("content")) for m in returned)
