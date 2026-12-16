"""OpenRouter provider adapter.

OpenRouter speaks OpenAI Chat Completions but adds provider-specific fields:
- ``reasoning.*``: reasoning detail replay (text, summary, encrypted)
- Provider routing headers: ``HTTP-Referer``, ``X-Title``
- Cost reporting via ``ReportedBilling``
- ``transforms``: request transformations

Source: OpenCode ``open-responses.ts`` + OpenRouter bits in ``shared.ts``.
"""

from __future__ import annotations

from typing import Any

from airlie.engine.providers import register


class OpenRouterAdapter:
    """OpenRouter provider adapter."""

    name = "openrouter"

    def augment_body(
        self,
        body: dict[str, Any],
        *,
        thinking: bool,
        budget: int | None,
        model: str,
    ) -> dict[str, Any]:
        """Add OpenRouter-specific fields to a Chat Completions request body.

        OpenRouter's API accepts these fields on top of the OpenAI Chat Completions schema.
        """
        # Reasoning detail: OpenRouter supports reasoning.* entries
        # Enable reasoning detail replay when thinking is enabled
        if thinking:
            body["reasoning"] = {"enabled": True}
            if budget is not None:
                body["reasoning"]["max_tokens"] = budget

        # Transforms: OpenRouter can apply request transformations
        # Empty by default; the orchestrator can configure if needed
        body.setdefault("transforms", [])

        return body

    def extract_response(self, response: dict[str, Any]) -> dict[str, Any]:
        """Extract OpenRouter-specific fields from a response.

        OpenRouter adds cost reporting via ``ReportedBilling`` and may include
        reasoning details in ``reasoning.*`` entries.

        Returns:
            A dict with normalized provider-specific data.
        """
        result: dict[str, Any] = {}

        # Cost reporting
        usage = response.get("usage")
        if isinstance(usage, dict):
            cost = usage.get("cost")
            if cost is not None:
                result["cost"] = float(cost)

        # Reasoning details (OpenRouter's reasoning.* entries)
        reasoning = response.get("reasoning")
        if isinstance(reasoning, dict):
            result["reasoning_detail"] = reasoning

        return result


# Register the adapter at import time
register(OpenRouterAdapter())
