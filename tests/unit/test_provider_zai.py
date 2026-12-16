"""Tests for the Zai (GLM) provider adapter (PR 2)."""

from airlie.engine.providers import get_adapter


def test_zai_adapter_registered():
    adapter = get_adapter("zai")
    assert adapter is not None
    assert adapter.name == "zai"


def test_zai_augment_body_thinking_enabled():
    adapter = get_adapter("zai")
    assert adapter is not None

    body = {"model": "glm-4", "messages": []}
    result = adapter.augment_body(body, thinking=True, budget=4096, model="glm-4")

    assert result["thinking"] == {"type": "enabled"}
    assert result["tool_stream"] is True
    assert result["do_sample"] is True


def test_zai_augment_body_thinking_disabled():
    adapter = get_adapter("zai")
    assert adapter is not None

    body = {"model": "glm-4", "messages": []}
    result = adapter.augment_body(body, thinking=False, budget=None, model="glm-4")

    assert result["thinking"] == {"type": "disabled"}
    assert result["tool_stream"] is True
    assert result["do_sample"] is True


def test_zai_augment_body_preserves_existing_fields():
    adapter = get_adapter("zai")
    assert adapter is not None

    body = {
        "model": "glm-4",
        "messages": [],
        "temperature": 0.7,
        "max_tokens": 1000,
    }
    result = adapter.augment_body(body, thinking=True, budget=None, model="glm-4")

    # Original fields preserved
    assert result["model"] == "glm-4"
    assert result["temperature"] == 0.7
    assert result["max_tokens"] == 1000

    # Zai fields added
    assert result["thinking"] == {"type": "enabled"}
    assert result["tool_stream"] is True
    assert result["do_sample"] is True


def test_zai_extract_response_empty():
    adapter = get_adapter("zai")
    assert adapter is not None

    result = adapter.extract_response({"id": "123", "choices": []})
    assert result == {}
