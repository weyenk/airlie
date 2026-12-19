"""An agent is a person's own specialist: a name, instructions and the role it starts from. The store keeps
one per person, beside the squads'. Mirrors the shape Qwen Code's agent definitions persist
(`~/.qwen/agents/<name>.md`: name, description, model, tools, then the instructions), held in airlie's
sqlite."""

from __future__ import annotations

from pathlib import Path

import pytest

from airlie.agents.store import AgentNotFound, AgentStore


@pytest.fixture
def store(tmp_path: Path) -> AgentStore:
    s = AgentStore(tmp_path / "agents.sqlite")
    yield s
    s.close()


def test_a_new_agent_has_its_name_and_nothing_else(store: AgentStore) -> None:
    agent = store.create("noah", "reviewer", description="finds bugs", role="reviewer")

    assert agent.name == "reviewer"
    assert agent.description == "finds bugs"
    assert agent.role == "reviewer"
    assert (agent.instructions, agent.model) == ("", "")


def test_a_person_sees_only_their_own_agents(store: AgentStore) -> None:
    store.create("noah", "mine")

    assert [a.name for a in store.all("sam")] == []
    assert [a.name for a in store.all("noah")] == ["mine"]


def test_an_agent_name_is_unique_per_person_but_reusable_by_another(store: AgentStore) -> None:
    store.create("noah", "writer")
    store.create("sam", "writer")

    assert [a.name for a in store.all("noah")] == ["writer"]
    assert [a.name for a in store.all("sam")] == ["writer"]


def test_a_second_agent_of_one_name_is_refused(store: AgentStore) -> None:
    store.create("noah", "writer")

    with pytest.raises(ValueError, match="already exists"):
        store.create("noah", "writer")


def test_a_name_is_stored_lower_cased(store: AgentStore) -> None:
    """The composer reads an `@name` back lower cased, so a name kept with a capital in it would match
    nothing and the agent could never be addressed however it was typed."""
    made = store.create("noah", "CodeReviewer")

    assert made.name == "codereviewer"
    assert store.names("noah") == ["codereviewer"]


def test_an_agent_is_found_under_either_case(store: AgentStore) -> None:
    store.create("noah", "CodeReviewer")

    assert store.get("noah", "CodeReviewer").name == "codereviewer"
    assert store.get("noah", "CODEREVIEWER").name == "codereviewer"
    assert store.get("noah", "codereviewer").name == "codereviewer"


def test_a_name_differing_only_in_case_is_the_same_agent(store: AgentStore) -> None:
    store.create("noah", "writer")

    with pytest.raises(ValueError, match="already exists"):
        store.create("noah", "WRITER")


def test_delete_finds_it_under_either_case(store: AgentStore) -> None:
    store.create("noah", "CodeReviewer")

    store.delete("noah", "CODEREVIEWER")

    assert store.all("noah") == []


def test_get_of_one_that_is_not_there_raises(store: AgentStore) -> None:
    with pytest.raises(AgentNotFound):
        store.get("noah", "ghost")


def test_update_changes_what_is_given_and_keeps_the_rest(store: AgentStore) -> None:
    store.create("noah", "writer", description="drafts", instructions="be terse", role="chat")

    updated = store.update("noah", "writer", description="polishes", model="Qwen3.5-9B-MLX-4bit")

    assert updated.description == "polishes"
    assert updated.instructions == "be terse"  # kept
    assert updated.role == "chat"  # kept
    assert updated.model == "Qwen3.5-9B-MLX-4bit"


def test_update_of_one_that_is_not_there_raises(store: AgentStore) -> None:
    with pytest.raises(AgentNotFound):
        store.update("noah", "ghost", description="x")


def test_delete_removes_it_and_a_second_delete_raises(store: AgentStore) -> None:
    store.create("noah", "writer")
    store.delete("noah", "writer")

    assert store.all("noah") == []
    with pytest.raises(AgentNotFound):
        store.delete("noah", "writer")


def test_names_lists_the_person_s_agents_in_order(store: AgentStore) -> None:
    store.create("noah", "first")
    store.create("noah", "second")

    assert store.names("noah") == ["first", "second"]
    assert store.names("sam") == []


def test_max_conversations_defaults_to_one_and_is_stored(store: AgentStore) -> None:
    agent = store.create("noah", "worker", max_conversations=3)

    assert agent.max_conversations == 3
    assert store.get("noah", "worker").max_conversations == 3
