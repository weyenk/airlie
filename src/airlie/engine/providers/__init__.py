"""Provider adapters: per-provider field translation layered on top of the base dialect.

Each provider in airlie.config.schema.KNOWN_PROVIDERS gets an adapter here. Adapters are pure
functions over dicts — no I/O, no state. They add provider-specific fields (Alibaba's
``enable_thinking``, Zai's ``tool_stream``, etc.) that the base dialect doesn't know about.

The registry maps provider name → adapter instance. HTTPEngine looks up the adapter by the
``provider`` field in EngineSpec and calls ``augment_body`` before sending.

Provider modules register themselves at import time. To ensure all providers are loaded,
import this module or call ``load_all_providers()`` explicitly.
"""

from __future__ import annotations

from airlie.engine.protocol import ProviderAdapter

# Registry: provider name → adapter instance.
_ADAPTERS: dict[str, ProviderAdapter] = {}
_loaded = False


def register(adapter: ProviderAdapter) -> None:
    """Register a provider adapter. Called by each provider module at import time."""
    _ADAPTERS[adapter.name] = adapter


def get_adapter(name: str) -> ProviderAdapter | None:
    """Look up a provider adapter by name. Returns None if not yet implemented."""
    load_all_providers()
    return _ADAPTERS.get(name)


def available_providers() -> frozenset[str]:
    """The set of provider names that have adapters implemented."""
    load_all_providers()
    return frozenset(_ADAPTERS.keys())


def load_all_providers() -> None:
    """Load all provider adapters. Called automatically on first get_adapter() call."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    # Import provider modules to trigger registration.
    # Each module calls register() at import time.
    from airlie.engine.providers import (  # noqa: F401
        alibaba,
        bedrock,
        cloudflare_decisions,
        cohere,
        gemini,
        google_decisions,
        mistral,
        openrouter,
        venice,
        xai,
        zai,
    )
    # Phase 7 complete: all chat and decision providers implemented.
    # Phase 8 (integration) will add:
    # - Provider catalog (config/providers.yaml)
    # - task doctor integration
    # - End-to-end tests
