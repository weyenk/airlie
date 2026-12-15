"""A squad run: each member takes the next claimable task, works it, and reports back to the others. Per
turn — a member is started for the work it has and returns, the way the `task` tool already does."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from airlie.config import load_config
from airlie.engine.fake import FakeEngine, FakeReply
from airlie.squads.runner import SquadRunner
from airlie.squads.store import SquadStore, TaskStatus
from airlie.tools.protocol import ToolContext

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def store(tmp_path: Path) -> SquadStore:
    s = SquadStore(tmp_path / "squads.sqlite")
    s.create("noah", "ship-it", leader="architect", description="ship the release")
    s.add_member("noah", "ship-it", "reviewer")
    return s


@pytest.fixture
def cfg():
    cfg = load_config(ROOT / "airlie.yaml", ROOT / "no-such-local.yaml").model_copy(deep=True)
    return cfg


CTX = ToolContext(worktree=Path("/work"), output_cap_chars=1000)


def run(cfg, engine: FakeEngine, store: SquadStore, name: str = "ship-it", brief: str = "go") -> str:
    out = asyncio.run(SquadRunner(cfg, lambda role: engine, store).run(CTX, "noah", name, brief))
    assert out.ok, out.text
    return out.text


def test_every_task_is_done_and_each_member_is_reported(store, cfg) -> None:
    engine = FakeEngine(
        {"architect": [FakeReply(text="designed it")], "reviewer": [FakeReply(text="reviewed it")]}
    )
    store.add_task("noah", "ship-it", "build")

    text = run(cfg, engine, store)

    assert all(t.status is TaskStatus.done for t in store.get("noah", "ship-it").tasks)
    assert "architect" in text and "reviewer" in text


def test_a_member_takes_only_what_is_claimable(store, cfg) -> None:
    engine = FakeEngine({"architect": [FakeReply(text="a")]})
    store.add_task("noah", "ship-it", "one")
    store.update_task("noah", "ship-it", "1", assignee="somebody-else")

    run(cfg, engine, store)  # nothing claimable, so no generation at all

    assert engine.requests == []


def test_a_member_with_nothing_to_do_never_calls_the_engine(store, cfg) -> None:
    engine = FakeEngine({})

    assert run(cfg, engine, store)


def test_a_report_reaches_the_other_member_as_an_untrusted_peer_message(store, cfg) -> None:
    """The back and forth: the architect's report reaches the reviewer's own request, wrapped and marked as
    that member's claim rather than passed off as the person's words."""
    engine = FakeEngine(
        {"architect": [FakeReply(text="the schema is ready")], "reviewer": [FakeReply(text="noted")]}
    )
    store.add_task("noah", "ship-it", "design")
    store.add_task("noah", "ship-it", "review")

    asyncio.run(SquadRunner(cfg, lambda role: engine, store).run(CTX, "noah", "ship-it", "go"))

    reviewer = next(r for r in engine.requests if r.role == "reviewer")
    asked = "\n".join(str(m.content) for m in reviewer.messages)
    assert "the schema is ready" in asked  # the architect's work reached the reviewer
    assert "unverified text" in asked  # as a peer's claim, not as the person's own words


def test_a_blocked_task_waits_for_what_blocks_it(store, cfg) -> None:
    engine = FakeEngine({"architect": [FakeReply(text="first"), FakeReply(text="second")]})
    store.add_task("noah", "ship-it", "one")
    store.add_task("noah", "ship-it", "two")
    store.update_task("noah", "ship-it", "2", blocked_by=["1"])

    run(cfg, engine, store)

    assert [t.status for t in store.get("noah", "ship-it").tasks] == [TaskStatus.done, TaskStatus.done]


def test_a_squad_that_is_not_there_is_a_failed_result(store, cfg) -> None:
    out = asyncio.run(SquadRunner(cfg, lambda role: FakeEngine({}), store).run(CTX, "noah", "nope", "go"))

    assert not out.ok
    assert "no such squad" in out.text


def test_a_member_that_is_not_a_role_is_said_so_rather_than_skipped(store, cfg) -> None:
    engine = FakeEngine({"architect": [FakeReply(text="worked")]})
    store.add_member("noah", "ship-it", "nobody")
    store.add_task("noah", "ship-it", "one")

    text = run(cfg, engine, store)

    assert "nobody" in text and "not a role" in text
