"""resolve_model: the exact allowed id a requested model names, case-tolerant when it names exactly one."""

from __future__ import annotations

from airlie.models.resolve import resolve_model


def test_an_exact_id_wins() -> None:
    assert resolve_model("Qwen4", ["Qwen4", "Uncensored"]) == "Qwen4"


def test_case_alone_resolves_to_the_allowed_id() -> None:
    assert resolve_model("uncensored", ["Qwen4", "Uncensored"]) == "Uncensored"


def test_whitespace_around_a_pick_resolves() -> None:
    assert resolve_model(" Qwen4 ", ["Qwen4", "Uncensored"]) == "Qwen4"


def test_ambiguous_case_is_not_guessed() -> None:
    assert resolve_model("qwen4", ["Qwen4", "QWEN4"]) is None


def test_a_model_not_offered_is_none() -> None:
    assert resolve_model("klingon", ["Qwen4", "Uncensored"]) is None


def test_an_empty_request_is_none() -> None:
    assert resolve_model("", ["Qwen4"]) is None
