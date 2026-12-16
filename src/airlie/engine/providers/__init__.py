"""Provider adapters: per-provider field translation layered on top of the base dialect.

Each provider in airlie.config.schema.KNOWN_PROVIDERS gets an adapter here. Adapters are pure
functions over dicts — no I/O, no state. They add provider-specific fields (Alibaba's
``enable_thinking``, Zai's ``tool_stream``, etc.) that the base dialect doesn't know about.

The registry maps provider name → adapter instance. HTTPEngine looks up the adapter by the
``provider`` field in EngineSpec and calls ``augment_body`` before sending.
"""

from __future__ import annotations

from airlie.engine.protocol import ProviderAdapter

# Registry: provider name → adapter instance.
# Providers are added as they are implemented (PR 1-8, 18-19).
_ADAPTERS: dict[str, ProviderAdapter] = {}


def register(adapter: ProviderAdapter) -> None:
    """Register a provider adapter. Called by each provider module at import time."""
    _ADAPTERS[adapter.name] = adapter


def get_adapter(name: str) -> ProviderAdapter | None:
    """Look up a provider adapter by name. Returns None if not yet implemented."""
    return _ADAPTERS.get(name)


def available_providers() -> frozenset[str]:
    """The set of provider names that have adapters implemented."""
    return frozenset(_ADAPTERS.keys())


# Import provider modules to trigger registration. Each module calls register() at import.
# As providers are implemented, their imports are added here.
# Example:
#   from airlie.engine.providers import alibaba  # noqa: F401
