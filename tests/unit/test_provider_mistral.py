"""Tests for the Mistral provider adapter (PR 8)."""

from airlie.engine.providers import get_adapter


def test_mistral_adapter_registered():
    adapter = get_adapter("mistral")
    assert adapter is not None
    assert adapter.name == "mistral"


def test_mistral_augment_body_safe_prompt_default():
    adapter = get_adapter("mistral")
    assert adapter is not None

    body = {"model": "mistral-large-latest", "messages": []}
    result = adapter.augment_body(body, thinking=True, budget=4096, model="mistral-large-latest")

    # Safe prompt disabled by default
    assert result["safe_prompt"] is False


def test_mistral_augment_body_preserves_existing_fields():
    adapter = get_adapter("mistral")
    assert adapter is not None

    body = {
        "model": "mistral-large-latest",
        "messages": [],
        "temperature": 0.7,
        "max_tokens": 1000,
    }
    result = adapter.augment_body(body, thinking=True, budget=2048, model="mistral-large-latest")

    # Original fields preserved
    assert result["model"] == "mistral-large-latest"
    assert result["temperature"] == 0.7
    assert result["max_tokens"] == 1000

    # Mistral fields added
    assert result["safe_prompt"] is False


def test_mistral_extract_response_empty():
    adapter = get_adapter("mistral")
    assert adapter is not None

    result = adapter.extract_response({"id": "123", "choices": []})
    assert result == {}
