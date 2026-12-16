"""Cohere provider adapter.

Cohere uses a completely different wire format from OpenAI Chat Completions:
- Different SSE events: ``message-start``, ``content-start``, ``content-delta``
- Different message shapes with ``tool_plan``
- Thinking blocks in the response
- ``TokenCounts`` for usage tracking

This adapter translates airlie's internal representation into Cohere's format.

Source: OpenCode ``cohere-chat.ts`` (13.8 KB).
"""

from __future__ import annotations

from typing import Any

from airlie.engine.providers import register


class CohereAdapter:
    """Cohere provider adapter."""

    name = "cohere"

    def augment_body(
        self,
        body: dict[str, Any],
        *,
        thinking: bool,
        budget: int | None,
        model: str,
    ) -> dict[str, Any]:
        """Add Cohere-specific fields to a request body.

        Note: This is a placeholder. Full Cohere translation requires a new dialect
        implementation (see engine/cohere.py in the plan). For now, we add the
        thinking configuration that Cohere supports.
        """
        # Cohere uses a different thinking mechanism
        if thinking:
            body["thinking"] = {"type": "enabled"}
            if budget is not None:
                body["thinking"]["budget"] = budget
        else:
            body["thinking"] = {"type": "disabled"}

        return body

    def extract_response(self, response: dict[str, Any]) -> dict[str, Any]:
        """Extract Cohere-specific fields from a response.

        Cohere may add tool_plan or thinking blocks.
        For now, return empty — the base response parsing handles the rest.
        """
        return {}


# Register the adapter at import time
register(CohereAdapter())
