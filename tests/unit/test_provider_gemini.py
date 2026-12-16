"""Tests for the Google Gemini provider adapter (PR 6)."""

from airlie.engine.providers import get_adapter


def test_gemini_adapter_registered():
    adapter = get_adapter("gemini")
    assert adapter is not None
    assert adapter.name == "gemini"


def test_gemini_augment_body_thinking_high():
    adapter = get_adapter("gemini")
    assert adapter is not None

    body = {"model": "gemini-1.5-pro", "messages": []}
    result = adapter.augment_body(body, thinking=True, budget=16384, model="gemini-1.5-pro")

    assert result["thinkingConfig"] == {"thinkingLevel": "high"}


def test_gemini_augment_body_thinking_medium():
    adapter = get_adapter("gemini")
    assert adapter is not None

    body = {"model": "gemini-1.5-pro", "messages": []}
    result = adapter.augment_body(body, thinking=True, budget=5000, model="gemini-1.5-pro")

    assert result["thinkingConfig"] == {"thinkingLevel": "medium"}


def test_gemini_augment_body_thinking_disabled():
    adapter = get_adapter("gemini")
    assert adapter is not None

    body = {"model": "gemini-1.5-pro", "messages": []}
    result = adapter.augment_body(body, thinking=False, budget=None, model="gemini-1.5-pro")

    assert result["thinkingConfig"] == {"thinkingLevel": "none"}


def test_gemini_augment_body_preserves_existing_fields():
    adapter = get_adapter("gemini")
    assert adapter is not None

    body = {
        "model": "gemini-1.5-pro",
        "messages": [],
        "temperature": 0.7,
        "max_tokens": 1000,
    }
    result = adapter.augment_body(body, thinking=True, budget=16384, model="gemini-1.5-pro")

    # Original fields preserved
    assert result["model"] == "gemini-1.5-pro"
    assert result["temperature"] == 0.7
    assert result["max_tokens"] == 1000

    # Gemini fields added (budget 16384 > 8192, so "high")
    assert result["thinkingConfig"] == {"thinkingLevel": "high"}


def test_gemini_extract_response_empty():
    adapter = get_adapter("gemini")
    assert adapter is not None

    result = adapter.extract_response({"id": "123", "candidates": []})
    assert result == {}
