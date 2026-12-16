"""Google Gemini provider adapter.

Gemini uses a completely different wire format from OpenAI Chat Completions:
- REST endpoint: ``/v1beta/models/{model}:generateContent``
- Message shape: ``contents`` with ``parts`` (not ``messages`` with ``content``)
- Tool encoding: ``functionCall``/``functionResponse`` (not ``tool_calls``)
- Thinking: ``thinkingConfig`` with levels (minimal/low/medium/high)
- Images: ``inlineData`` for base64 images
- Model-version gating: some fields omitted for older models

This adapter translates airlie's internal representation into Gemini's format.

Source: OpenCode ``gemini.ts`` — the biggest single adapter (~300 lines).
"""

from __future__ import annotations

from typing import Any

from airlie.engine.providers import register


class GeminiAdapter:
    """Google Gemini provider adapter."""

    name = "gemini"

    def augment_body(
        self,
        body: dict[str, Any],
        *,
        thinking: bool,
        budget: int | None,
        model: str,
    ) -> dict[str, Any]:
        """Add Gemini-specific fields to a request body.

        Note: This is a placeholder. Full Gemini translation requires a new dialect
        implementation (see engine/gemini.py in the plan). For now, we add the
        thinking configuration that Gemini supports.
        """
        # Gemini uses thinkingConfig instead of enable_thinking
        if thinking:
            # Map budget to thinking level (Gemini uses levels, not token budgets)
            # This is a simplification; full implementation would need more logic
            if budget and budget > 8192:
                level = "high"
            elif budget and budget > 4096:
                level = "medium"
            elif budget and budget > 1024:
                level = "low"
            else:
                level = "minimal"
            body["thinkingConfig"] = {"thinkingLevel": level}
        else:
            body["thinkingConfig"] = {"thinkingLevel": "none"}

        return body

    def extract_response(self, response: dict[str, Any]) -> dict[str, Any]:
        """Extract Gemini-specific fields from a response.

        Gemini may add thoughtSignature or other metadata.
        For now, return empty — the base response parsing handles the rest.
        """
        return {}


# Register the adapter at import time
register(GeminiAdapter())
