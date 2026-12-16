"""Tests for the Cohere provider adapter (PR 7)."""

from airlie.engine.providers import get_adapter


def test_cohere_adapter_registered():
    adapter = get_adapter("cohere")
    assert adapter is not None
    assert adapter.name == "cohere"


def test_cohere_augment_body_thinking_enabled():
    adapter = get_adapter("cohere")
    assert adapter is not None

    body = {"model": "command-r-plus", "messages": []}
    result = adapter.augment_body(body, thinking=True, budget=4096, model="command-r-plus")

    assert result["thinking"] == {"type": "enabled", "budget": 4096}


def test_cohere_augment_body_thinking_disabled():
    adapter = get_adapter("cohere")
    assert adapter is not None

    body = {"model": "command-r-plus", "messages": []}
    result = adapter.augment_body(body, thinking=False, budget=None, model="command-r-plus")

    assert result["thinking"] == {"type": "disabled"}


def test_cohere_augment_body_thinking_no_budget():
    adapter = get_adapter("cohere")
    assert adapter is not None

    body = {"model": "command-r-plus", "messages": []}
    result = adapter.augment_body(body, thinking=True, budget=None, model="command-r-plus")

    assert result["thinking"] == {"type": "enabled"}


def test_cohere_augment_body_preserves_existing_fields():
    adapter = get_adapter("cohere")
    assert adapter is not None

    body = {
        "model": "command-r-plus",
        "messages": [],
        "temperature": 0.7,
        "max_tokens": 1000,
    }
    result = adapter.augment_body(body, thinking=True, budget=2048, model="command-r-plus")

    # Original fields preserved
    assert result["model"] == "command-r-plus"
    assert result["temperature"] == 0.7
    assert result["max_tokens"] == 1000

    # Cohere fields added
    assert result["thinking"] == {"type": "enabled", "budget": 2048}


def test_cohere_extract_response_empty():
    adapter = get_adapter("cohere")
    assert adapter is not None

    result = adapter.extract_response({"id": "123", "text": ""})
    assert result == {}
