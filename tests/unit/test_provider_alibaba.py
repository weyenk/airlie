"""Tests for the Alibaba (Qwen/DashScope) provider adapter (PR 1)."""

from airlie.engine.providers import get_adapter


def test_alibaba_adapter_registered():
    adapter = get_adapter("alibaba")
    assert adapter is not None
    assert adapter.name == "alibaba"


def test_alibaba_augment_body_thinking_enabled():
    adapter = get_adapter("alibaba")
    assert adapter is not None

    body = {"model": "qwen-max", "messages": []}
    result = adapter.augment_body(body, thinking=True, budget=4096, model="qwen-max")

    assert result["enable_thinking"] is True
    assert result["thinking_budget"] == 4096
    assert result["preserve_thinking"] is True
    assert result["parallel_tool_calls"] is True


def test_alibaba_augment_body_thinking_disabled():
    adapter = get_adapter("alibaba")
    assert adapter is not None

    body = {"model": "qwen-max", "messages": []}
    result = adapter.augment_body(body, thinking=False, budget=None, model="qwen-max")

    assert result["enable_thinking"] is False
    assert result["clear_thinking"] is True
    assert "thinking_budget" not in result


def test_alibaba_augment_body_thinking_no_budget():
    adapter = get_adapter("alibaba")
    assert adapter is not None

    body = {"model": "qwen-max", "messages": []}
    result = adapter.augment_body(body, thinking=True, budget=None, model="qwen-max")

    assert result["enable_thinking"] is True
    assert "thinking_budget" not in result
    assert result["preserve_thinking"] is True


def test_alibaba_augment_body_preserves_existing_fields():
    adapter = get_adapter("alibaba")
    assert adapter is not None

    body = {
        "model": "qwen-max",
        "messages": [],
        "temperature": 0.7,
        "max_tokens": 1000,
    }
    result = adapter.augment_body(body, thinking=True, budget=2048, model="qwen-max")

    # Original fields preserved
    assert result["model"] == "qwen-max"
    assert result["temperature"] == 0.7
    assert result["max_tokens"] == 1000

    # Alibaba fields added
    assert result["enable_thinking"] is True
    assert result["thinking_budget"] == 2048


def test_alibaba_augment_body_search_default():
    adapter = get_adapter("alibaba")
    assert adapter is not None

    body = {"model": "qwen-max", "messages": []}
    result = adapter.augment_body(body, thinking=False, budget=None, model="qwen-max")

    # Search is disabled by default
    assert result["enable_search"] is False


def test_alibaba_extract_response_empty():
    adapter = get_adapter("alibaba")
    assert adapter is not None

    result = adapter.extract_response({"id": "123", "choices": []})
    assert result == {}
