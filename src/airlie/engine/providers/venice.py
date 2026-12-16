"""Venice provider adapter.

Venice speaks OpenAI Chat Completions but adds provider-specific fields:
- ``enable_thinking``: enable extended thinking/reasoning
- ``thinking_budget``: token budget for thinking
- ``preserve_thinking``: keep thinking in the response
- ``enable_citations``: enable citation support
- ``citation_options``: configure citation behavior
- ``web_search_options``: configure web search

Source: OpenCode ``venice-chat.ts`` (12.7 KB — larger adapter with more quirks).
"""

from __future__ import annotations

from typing import Any

from airlie.engine.providers import register


class VeniceAdapter:
    """Venice provider adapter."""

    name = "venice"

    def augment_body(
        self,
        body: dict[str, Any],
        *,
        thinking: bool,
        budget: int | None,
        model: str,
    ) -> dict[str, Any]:
        """Add Venice-specific fields to a Chat Completions request body.

        Venice's API accepts these fields on top of the OpenAI Chat Completions schema.
        """
        # Thinking/reasoning fields
        if thinking:
            body["enable_thinking"] = True
            if budget is not None:
                body["thinking_budget"] = budget
            # Preserve thinking in the response
            body["preserve_thinking"] = True
        else:
            body["enable_thinking"] = False

        # Citations: Venice supports citation tracking
        # Enable by default; the orchestrator can disable if needed
        body.setdefault("enable_citations", False)

        # Web search options (Venice-specific)
        # Disabled by default
        body.setdefault("web_search_options", None)

        return body

    def extract_response(self, response: dict[str, Any]) -> dict[str, Any]:
        """Extract Venice-specific fields from a response.

        Venice may add citation data or reasoning details.
        For now, return empty — the base response parsing handles the rest.
        """
        return {}


# Register the adapter at import time
register(VeniceAdapter())
