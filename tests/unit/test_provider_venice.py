"""Tests for the Venice provider adapter (PR 3)."""

from airlie.engine.providers import get_adapter


def test_venice_adapter_registered():
    adapter = get_adapter("venice")
    assert adapter is not None
    assert adapter.name == "venice"


def test_venice_augment_body_thinking_enabled():
    adapter = get_adapter("venice")
    assert adapter is not None

    body = {"model": "venice-uncensored", "messages": []}
    result = adapter.augment_body(body, thinking=True, budget=4096, model="venice-uncensored")

    assert result["enable_thinking"] is True
    assert result["thinking_budget"] == 4096
    assert result["preserve_thinking"] is True


def test_venice_augment_body_thinking_disabled():
    adapter = get_adapter("venice")
    assert adapter is not None

    body = {"model": "venice-uncensored", "messages": []}
    result = adapter.augment_body(body, thinking=False, budget=None, model="venice-uncensored")

    assert result["enable_thinking"] is False
    assert "thinking_budget" not in result


def test_venice_augment_body_citations_default():
    adapter = get_adapter("venice")
    assert adapter is not None

    body = {"model": "venice-uncensored", "messages": []}
    result = adapter.augment_body(body, thinking=False, budget=None, model="venice-uncensored")

    # Citations disabled by default
    assert result["enable_citations"] is False
    assert result["web_search_options"] is None


def test_venice_augment_body_preserves_existing_fields():
    adapter = get_adapter("venice")
    assert adapter is not None

    body = {
        "model": "venice-uncensored",
        "messages": [],
        "temperature": 0.7,
        "max_tokens": 1000,
    }
    result = adapter.augment_body(body, thinking=True, budget=2048, model="venice-uncensored")

    # Original fields preserved
    assert result["model"] == "venice-uncensored"
    assert result["temperature"] == 0.7
    assert result["max_tokens"] == 1000

    # Venice fields added
    assert result["enable_thinking"] is True
    assert result["thinking_budget"] == 2048


def test_venice_extract_response_empty():
    adapter = get_adapter("venice")
    assert adapter is not None

    result = adapter.extract_response({"id": "123", "choices": []})
    assert result == {}
