"""Mistral provider adapter.

Mistral speaks OpenAI Chat Completions but adds provider-specific fields:
- ``safe_prompt``: enable safe prompt wrapping
- ``response_format``: force JSON output
- ``random_seed``: deterministic generation

Mistral's API is largely OpenAI-compatible, so this adapter is simpler than
Gemini or Cohere.

Source: OpenCode ``mistral-chat.ts`` (27 KB — the largest adapter, lots of edge cases).
"""

from __future__ import annotations

from typing import Any

from airlie.engine.providers import register


class MistralAdapter:
    """Mistral provider adapter."""

    name = "mistral"

    def augment_body(
        self,
        body: dict[str, Any],
        *,
        thinking: bool,
        budget: int | None,
        model: str,
    ) -> dict[str, Any]:
        """Add Mistral-specific fields to a Chat Completions request body.

        Mistral's API accepts these fields on top of the OpenAI Chat Completions schema.
        """
        # Safe prompt: Mistral supports safe prompt wrapping
        # Disabled by default; the orchestrator can enable if needed
        body.setdefault("safe_prompt", False)

        # Response format: Mistral supports forcing JSON output
        # Not set by default; the orchestrator can configure if needed

        # Random seed: Mistral supports deterministic generation
        # Not set by default; the orchestrator can configure if needed

        return body

    def extract_response(self, response: dict[str, Any]) -> dict[str, Any]:
        """Extract Mistral-specific fields from a response.

        Mistral may add citations or other metadata.
        For now, return empty — the base response parsing handles the rest.
        """
        return {}


# Register the adapter at import time
register(MistralAdapter())
