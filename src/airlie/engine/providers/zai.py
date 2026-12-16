"""Zai (GLM) provider adapter.

Zai speaks OpenAI Chat Completions but adds provider-specific fields:
- ``thinking.type``: "enabled" or "disabled" (alternative to enable_thinking)
- ``tool_stream``: stream tool calls as they're generated (model-version-gated: GLM-4.6+)
- ``do_sample``: enable sampling (temperature, top_p, etc.)
- ``response_format``: force JSON output
- ``request_id``: unique identifier for the request
- ``user_id``: user identifier for tracking

Source: OpenCode ``zai-chat.ts`` (2.6 KB).
"""

from __future__ import annotations

from typing import Any

from airlie.engine.providers import register


class ZaiAdapter:
    """Zai (GLM) provider adapter."""

    name = "zai"

    def augment_body(
        self,
        body: dict[str, Any],
        *,
        thinking: bool,
        budget: int | None,
        model: str,
    ) -> dict[str, Any]:
        """Add Zai-specific fields to a Chat Completions request body.

        Zai's API accepts these fields on top of the OpenAI Chat Completions schema.
        """
        # Thinking/reasoning: Zai uses thinking.type instead of enable_thinking
        if thinking:
            body["thinking"] = {"type": "enabled"}
        else:
            body["thinking"] = {"type": "disabled"}

        # Tool streaming: enable for tool-heavy workflows
        # GLM-4.6+ supports this; earlier models ignore it
        body["tool_stream"] = True

        # Sampling: Zai uses do_sample to enable/disable sampling
        # When true, temperature/top_p/top_k are used
        body["do_sample"] = True

        return body

    def extract_response(self, response: dict[str, Any]) -> dict[str, Any]:
        """Extract Zai-specific fields from a response.

        Zai may add request_id or other tracking fields.
        For now, return empty — the base response parsing handles the rest.
        """
        return {}


# Register the adapter at import time
register(ZaiAdapter())
