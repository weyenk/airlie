"""Tests for the OpenRouter provider adapter (PR 4)."""

from airlie.engine.providers import get_adapter


def test_openrouter_adapter_registered():
    adapter = get_adapter("openrouter")
    assert adapter is not None
    assert adapter.name == "openrouter"


def test_openrouter_augment_body_thinking_enabled():
    adapter = get_adapter("openrouter")
    assert adapter is not None

    body = {"model": "openai/gpt-4", "messages": []}
    result = adapter.augment_body(body, thinking=True, budget=4096, model="openai/gpt-4")

    assert result["reasoning"] == {"enabled": True, "max_tokens": 4096}
    assert result["transforms"] == []


def test_openrouter_augment_body_thinking_disabled():
    adapter = get_adapter("openrouter")
    assert adapter is not None

    body = {"model": "openai/gpt-4", "messages": []}
    result = adapter.augment_body(body, thinking=False, budget=None, model="openai/gpt-4")

    assert "reasoning" not in result
    assert result["transforms"] == []


def test_openrouter_augment_body_thinking_no_budget():
    adapter = get_adapter("openrouter")
    assert adapter is not None

    body = {"model": "openai/gpt-4", "messages": []}
    result = adapter.augment_body(body, thinking=True, budget=None, model="openai/gpt-4")

    assert result["reasoning"] == {"enabled": True}


def test_openrouter_extract_response_with_cost():
    adapter = get_adapter("openrouter")
    assert adapter is not None

    response = {
        "id": "123",
        "choices": [],
        "usage": {"cost": 0.002, "prompt_tokens": 100, "completion_tokens": 50},
    }
    result = adapter.extract_response(response)

    assert result["cost"] == 0.002


def test_openrouter_extract_response_with_reasoning():
    adapter = get_adapter("openrouter")
    assert adapter is not None

    response = {
        "id": "123",
        "choices": [],
        "reasoning": {"text": "thinking...", "summary": "brief thought"},
    }
    result = adapter.extract_response(response)

    assert result["reasoning_detail"] == {"text": "thinking...", "summary": "brief thought"}


def test_openrouter_extract_response_empty():
    adapter = get_adapter("openrouter")
    assert adapter is not None

    result = adapter.extract_response({"id": "123", "choices": []})
    assert result == {}


def test_openrouter_augment_body_preserves_existing_fields():
    adapter = get_adapter("openrouter")
    assert adapter is not None

    body = {
        "model": "openai/gpt-4",
        "messages": [],
        "temperature": 0.7,
        "max_tokens": 1000,
    }
    result = adapter.augment_body(body, thinking=True, budget=2048, model="openai/gpt-4")

    # Original fields preserved
    assert result["model"] == "openai/gpt-4"
    assert result["temperature"] == 0.7
    assert result["max_tokens"] == 1000

    # OpenRouter fields added
    assert result["reasoning"] == {"enabled": True, "max_tokens": 2048}
