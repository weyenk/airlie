"""A squad is a leader and the agents it hands work to. The store keeps one per person, with its task list
beside it: a task moves pending -> in_progress -> done and may block another. Mirrors the shape Qwen Code's
agent teams persist (`~/.qwen/teams/<name>/config.json` plus a task list), held in airlie's sqlite."""

from __future__ import annotations

from pathlib import Path

import pytest

from airlie.squads.store import SquadNotFound, SquadStore, TaskNotFound, TaskStatus

DONE = TaskStatus("done")
PENDING = TaskStatus("pending")
RUNNING = TaskStatus("in_progress")


@pytest.fixture
def store(tmp_path: Path) -> SquadStore:
    s = SquadStore(tmp_path / "squads.sqlite")
    yield s
    s.close()


def test_a_new_squad_has_its_leader_and_no_members_and_no_tasks(store: SquadStore) -> None:
    squad = store.create("noah", "ship-it", leader="architect", description="the first one")

    assert (squad.name, squad.leader, squad.description) == ("ship-it", "architect", "the first one")
    assert (squad.members, squad.tasks) == ([], [])


def test_a_person_sees_only_their_own_squads(store: SquadStore) -> None:
    store.create("noah", "mine", leader="architect")

    assert [s.name for s in store.all("sam")] == []
    assert [s.name for s in store.all("noah")] == ["mine"]


def test_a_squad_name_is_unique_per_person_but_reusable_by_another(store: SquadStore) -> None:
    store.create("noah", "ship-it", leader="architect")
    store.create("sam", "ship-it", leader="reviewer")

    assert sorted(s.name for s in store.all("sam")) == ["ship-it"]


def test_a_second_squad_of_one_name_is_refused(store: SquadStore) -> None:
    store.create("noah", "ship-it", leader="architect")

    with pytest.raises(ValueError):
        store.create("noah", "ship-it", leader="reviewer")


def test_a_member_joins_and_the_squad_keeps_them(store: SquadStore) -> None:
    store.create("noah", "ship-it", leader="architect")

    store.add_member("noah", "ship-it", "reviewer")

    assert store.get("noah", "ship-it").members == ["reviewer"]


def test_the_same_member_twice_is_not_a_second_member(store: SquadStore) -> None:
    store.create("noah", "ship-it", leader="architect")

    store.add_member("noah", "ship-it", "reviewer")
    store.add_member("noah", "ship-it", "reviewer")

    assert store.get("noah", "ship-it").members == ["reviewer"]


def test_a_squad_that_is_not_there_is_a_miss(store: SquadStore) -> None:
    with pytest.raises(SquadNotFound):
        store.get("noah", "nope")


def test_a_task_starts_pending_and_carries_what_it_is(store: SquadStore) -> None:
    store.create("noah", "ship-it", leader="architect")

    task = store.add_task("noah", "ship-it", "fix the gate", active_form="fixing the gate")

    assert task.status is PENDING
    assert (task.subject, task.active_form, task.owner) == ("fix the gate", "fixing the gate", None)


def test_a_task_moves_through_its_statuses(store: SquadStore) -> None:
    store.create("noah", "ship-it", leader="architect")
    task = store.add_task("noah", "ship-it", "fix the gate")

    assert store.update_task("noah", "ship-it", task.id, status=RUNNING).status is RUNNING
    assert store.update_task("noah", "ship-it", task.id, status=DONE).status is DONE


def test_a_task_is_given_to_a_member(store: SquadStore) -> None:
    store.create("noah", "ship-it", leader="architect")
    store.add_member("noah", "ship-it", "reviewer")
    task = store.add_task("noah", "ship-it", "review this")

    assert store.update_task("noah", "ship-it", task.id, assignee="reviewer").owner == "reviewer"


def test_a_task_blocks_and_is_blocked_by_another(store: SquadStore) -> None:
    store.create("noah", "ship-it", leader="architect")
    first = store.add_task("noah", "ship-it", "schema")
    second = store.add_task("noah", "ship-it", "migration")

    updated = store.update_task("noah", "ship-it", second.id, blocked_by=[first.id])

    assert list(updated.blocked_by) == [first.id]
    assert list(store.get("noah", "ship-it").tasks[1].blocked_by) == [first.id]


def test_the_squad_lists_its_tasks_in_the_order_they_were_added(store: SquadStore) -> None:
    store.create("noah", "ship-it", leader="architect")
    store.add_task("noah", "ship-it", "one")
    store.add_task("noah", "ship-it", "two")

    assert [t.subject for t in store.get("noah", "ship-it").tasks] == ["one", "two"]


def test_a_task_that_is_not_there_is_a_miss(store: SquadStore) -> None:
    store.create("noah", "ship-it", leader="architect")

    with pytest.raises(TaskNotFound):
        store.update_task("noah", "ship-it", "99", status=DONE)


def test_deleting_a_squad_takes_its_tasks_with_it(store: SquadStore) -> None:
    store.create("noah", "ship-it", leader="architect")
    store.add_task("noah", "ship-it", "one")

    store.delete("noah", "ship-it")

    assert store.all("noah") == []
