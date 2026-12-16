"""Tests for the provider adapter seam (PR 0).

Verifies the registry, the ProviderAdapter protocol, and that HTTPEngine
accepts and uses a provider adapter.
"""

from typing import Any

from airlie.engine.protocol import ProviderAdapter
from airlie.engine.providers import available_providers, get_adapter, register


class _FakeAdapter:
    """A minimal ProviderAdapter for testing."""

    name = "fake"

    def augment_body(
        self,
        body: dict[str, Any],
        *,
        thinking: bool,
        budget: int | None,
        model: str,
    ) -> dict[str, Any]:
        body["fake_field"] = True
        if thinking:
            body["fake_thinking"] = True
        return body

    def extract_response(self, response: dict[str, Any]) -> dict[str, Any]:
        return {"fake_extracted": True}


def test_register_and_get_adapter():
    adapter = _FakeAdapter()
    register(adapter)
    assert get_adapter("fake") is adapter
    assert "fake" in available_providers()


def test_get_adapter_returns_none_for_unknown():
    assert get_adapter("nonexistent") is None


def test_adapter_implements_protocol():
    adapter = _FakeAdapter()
    # Verify it satisfies the ProviderAdapter protocol
    protocol: ProviderAdapter = adapter
    assert protocol.name == "fake"
    body = protocol.augment_body({}, thinking=True, budget=100, model="test")
    assert body["fake_field"] is True
    assert body["fake_thinking"] is True
    result = protocol.extract_response({})
    assert result["fake_extracted"] is True


def test_httpengine_accepts_provider_kwarg():
    """HTTPEngine should accept a provider kwarg and look up the adapter."""
    from pathlib import Path

    from airlie.config.schema import RoleSpec, Sampling
    from airlie.engine.http_engine import HTTPEngine

    # Register the fake adapter
    register(_FakeAdapter())

    role_spec = RoleSpec(prompt=Path("/tmp/fake.md"), model="test", sampling=Sampling())

    engine = HTTPEngine(
        base_url="http://127.0.0.1:8080/v1",
        passthru_name_for_role=lambda role: "test-model",
        role_spec_for=lambda role: role_spec,
        provider="fake",
    )

    # The adapter should be resolved
    assert engine._adapter is not None
    assert engine._adapter.name == "fake"
