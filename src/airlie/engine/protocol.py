"""The one seam between the orchestrator and any inference engine (spec 01 §2: HTTP/SSE OpenAI link)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from airlie.engine.types import (
    EngineCapabilities,
    EngineHealth,
    EngineStats,
    GenRequest,
    GenResult,
    Message,
    TokenEvent,
)

OnToken = Callable[[TokenEvent], None]


class Engine(Protocol):
    capabilities: EngineCapabilities

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def health(self) -> EngineHealth: ...
    async def generate(self, req: GenRequest, on_token: OnToken | None = None) -> GenResult: ...
    async def cancel(self, request_id: str) -> None: ...
    async def yes_no(self, role: str, messages: list[Message]) -> tuple[float, float]:
        """(p_yes, p_no) for a one-word YES/NO answer from `role`; used by the judge admission controller."""
        ...

    def stats(self) -> EngineStats: ...


class ProviderAdapter(Protocol):
    """Provider-specific field translation layered on top of a base dialect (openai or anthropic).

    A provider adapter knows the extra fields a provider accepts beyond what the base dialect
    already handles. It does NOT replace the dialect — it augments it. For example, Alibaba
    speaks OpenAI Chat Completions but adds ``enable_thinking``, ``thinking_budget``,
    ``enable_search``, etc. The adapter translates airlie's internal representation into
    those provider-specific fields before the request goes on the wire.

    Adapters are pure functions over dicts — no I/O, no state. They are selected by the
    ``provider`` field in EngineSpec and applied by HTTPEngine before sending.
    """

    name: str
    """The provider identifier (e.g. "alibaba", "zai", "venice")."""

    def augment_body(
        self,
        body: dict[str, Any],
        *,
        thinking: bool,
        budget: int | None,
        model: str,
    ) -> dict[str, Any]:
        """Add provider-specific fields to a request body.

        Args:
            body: The request body in the base dialect's format (OpenAI or Anthropic).
            thinking: Whether extended thinking/reasoning is enabled for this request.
            budget: The thinking token budget, if any.
            model: The model name (some providers gate features by model version).

        Returns:
            The body with provider-specific fields added. May be the same dict mutated
            in place, or a new dict.
        """
        ...

    def extract_response(
        self,
        response: dict[str, Any],
    ) -> dict[str, Any]:
        """Extract provider-specific fields from a response.

        Some providers add fields to their responses (e.g. cost reporting, reasoning details).
        This adapter extracts those into a normalized form that airlie can use.

        Args:
            response: The raw response from the provider.

        Returns:
            A dict with normalized provider-specific data. Empty dict if nothing to extract.
        """
        ...
