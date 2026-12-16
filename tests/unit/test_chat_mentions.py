"""`@name` mentions: what a message addresses, the agents the composer may offer, and how a pick ranks.
The ranking and the cap are Qwen Code's own (a prefix match beats a substring match, then alphabetical,
at most eight), so an airlie menu behaves like the one people already use."""

from __future__ import annotations

from pathlib import Path

import pytest

from airlie.chat.mentions import MAX_SUGGESTIONS, Mention
from airlie.config import AirlieConfig, load_config

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def cfg() -> AirlieConfig:
    conf = load_config(ROOT / "airlie.yaml", ROOT / "no-such-local.yaml").model_copy(deep=True)
    conf.chat.agents = ["architect", "reviewer", "product", "docs", "security", "research"]
    return conf


def names(mentions: list[Mention]) -> list[str]:
    return [m.name for m in mentions]


def test_a_message_naming_agents_reports_them_in_the_order_they_were_written(cfg: AirlieConfig) -> None:
    mentions = cfg.mentions("review this @architect, then @product weigh in, and @architect again")

    assert names(mentions) == ["architect", "product"]


def test_a_name_that_is_not_an_agent_is_not_a_mention(cfg: AirlieConfig) -> None:
    assert cfg.mentions("email me@example.com and ping @nobody") == []


def test_a_mention_must_be_written_as_its_own_word_so_a_path_is_not_one(cfg: AirlieConfig) -> None:
    assert names(cfg.mentions("see src/@architect/x.py and @docs")) == ["docs"]


def test_a_case_does_not_matter(cfg: AirlieConfig) -> None:
    assert names(cfg.mentions("ask @Architect")) == ["architect"]


def test_a_mention_ends_at_the_first_character_that_is_not_a_name(cfg: AirlieConfig) -> None:
    assert names(cfg.mentions("@architect, @reviewer.")) == ["architect", "reviewer"]


def test_the_offered_agents_are_the_configured_ones(cfg: AirlieConfig) -> None:
    assert cfg.agent_suggestions("") == [
        "architect",
        "docs",
        "product",
        "research",
        "reviewer",
        "security",
    ]


def test_a_typed_prefix_comes_first_and_the_rest_follow_alphabetically(cfg: AirlieConfig) -> None:
    assert cfg.agent_suggestions("p") == ["product"]
    assert cfg.agent_suggestions("r") == ["research", "reviewer", "architect", "product", "security"]


def test_a_substring_still_matches_but_ranks_below_a_prefix(cfg: AirlieConfig) -> None:
    assert cfg.agent_suggestions("arch") == ["architect", "research"]
    assert cfg.agent_suggestions("e")[0] == "architect"  # a prefix match, before the substring matches


def test_the_menu_is_capped(cfg: AirlieConfig) -> None:
    conf = cfg.model_copy(deep=True)
    conf.chat.agents = [f"a{i:02d}" for i in range(30)]
    for i in range(30):
        conf.roles[f"a{i:02d}"] = conf.roles["chat"].model_copy()
    assert len(conf.agent_suggestions("")) == MAX_SUGGESTIONS


def test_an_empty_agent_list_offers_nothing(cfg: AirlieConfig) -> None:
    conf = cfg.model_copy(deep=True)
    conf.chat.agents = []

    assert (conf.mentions("@architect hi"), conf.agent_suggestions("")) == ([], [])
