"""Tests for the xAI (Grok) provider adapter (PR 5)."""

from airlie.engine.providers import get_adapter


def test_xai_adapter_registered():
    adapter = get_adapter("xai")
    assert adapter is not None
    assert adapter.name == "xai"


def test_xai_augment_body_thinking_enabled():
    adapter = get_adapter("xai")
    assert adapter is not None

    body = {"model": "grok-beta", "messages": []}
    result = adapter.augment_body(body, thinking=True, budget=4096, model="grok-beta")

    assert result["enable_thinking"] is True
    assert result["thinking_budget"] == 4096
    assert result["return_reasoning"] is True


def test_xai_augment_body_thinking_disabled():
    adapter = get_adapter("xai")
    assert adapter is not None

    body = {"model": "grok-beta", "messages": []}
    result = adapter.augment_body(body, thinking=False, budget=None, model="grok-beta")

    assert result["enable_thinking"] is False
    assert "thinking_budget" not in result


def test_xai_augment_body_search_default():
    adapter = get_adapter("xai")
    assert adapter is not None

    body = {"model": "grok-beta", "messages": []}
    result = adapter.augment_body(body, thinking=False, budget=None, model="grok-beta")

    # Search disabled by default
    assert result["search_parameters"] is None


def test_xai_augment_body_preserves_existing_fields():
    adapter = get_adapter("xai")
    assert adapter is not None

    body = {
        "model": "grok-beta",
        "messages": [],
        "temperature": 0.7,
        "max_tokens": 1000,
    }
    result = adapter.augment_body(body, thinking=True, budget=2048, model="grok-beta")

    # Original fields preserved
    assert result["model"] == "grok-beta"
    assert result["temperature"] == 0.7
    assert result["max_tokens"] == 1000

    # xAI fields added
    assert result["enable_thinking"] is True
    assert result["thinking_budget"] == 2048


def test_xai_extract_response_empty():
    adapter = get_adapter("xai")
    assert adapter is not None

    result = adapter.extract_response({"id": "123", "choices": []})
    assert result == {}
