"""xAI (Grok) provider adapter.

xAI speaks OpenAI Chat Completions but adds provider-specific fields:
- ``enable_thinking``: enable extended thinking/reasoning
- ``thinking_budget``: token budget for thinking
- ``search_parameters``: configure web search (Grok-specific)
- ``return_reasoning``: return reasoning in the response

Source: OpenCode ``xai-responses.ts``.
"""

from __future__ import annotations

from typing import Any

from airlie.engine.providers import register


class XaiAdapter:
    """xAI (Grok) provider adapter."""

    name = "xai"

    def augment_body(
        self,
        body: dict[str, Any],
        *,
        thinking: bool,
        budget: int | None,
        model: str,
    ) -> dict[str, Any]:
        """Add xAI-specific fields to a Chat Completions request body.

        xAI's API accepts these fields on top of the OpenAI Chat Completions schema.
        """
        # Thinking/reasoning fields
        if thinking:
            body["enable_thinking"] = True
            if budget is not None:
                body["thinking_budget"] = budget
            # Return reasoning in the response
            body["return_reasoning"] = True
        else:
            body["enable_thinking"] = False

        # Search parameters (Grok-specific)
        # Disabled by default; the orchestrator can enable if needed
        body.setdefault("search_parameters", None)

        return body

    def extract_response(self, response: dict[str, Any]) -> dict[str, Any]:
        """Extract xAI-specific fields from a response.

        xAI may add reasoning details or search citations.
        For now, return empty — the base response parsing handles the rest.
        """
        return {}


# Register the adapter at import time
register(XaiAdapter())
