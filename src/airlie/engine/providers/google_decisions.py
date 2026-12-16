"""Google decisions adapter.

Google provides decision-making capabilities via Gemini models with structured output:
- Endpoint: `/v1beta/models/{model}:generateContent`
- Request: contents, generationConfig with responseMimeType
- Response: candidates with structured output

This adapter implements the ProviderAdapter protocol for Google's decision models.

Source: OpenCode ``google-decisions.ts``.
"""

from __future__ import annotations

from typing import Any

from airlie.engine.protocol import ProviderAdapter
from airlie.engine.providers import register


class GoogleDecisionsAdapter(ProviderAdapter):
    """Google decisions adapter."""

    name = "gemini"

    def augment_body(
        self,
        body: dict[str, Any],
        *,
        thinking: bool,
        budget: int | None,
        model: str,
    ) -> dict[str, Any]:
        """Add Google-specific fields to a request body.

        Google Gemini uses thinkingConfig for reasoning control.
        """
        # Map thinking budget to thinking level
        if thinking and budget is not None:
            # Convert token budget to level
            if budget > 8192:
                level = "high"
            elif budget > 4096:
                level = "medium"
            elif budget > 1024:
                level = "low"
            else:
                level = "minimal"

            body["thinkingConfig"] = {"thinkingLevel": level}
        elif thinking:
            body["thinkingConfig"] = {"thinkingLevel": "medium"}
        else:
            body["thinkingConfig"] = {"thinkingLevel": "none"}

        return body

    def extract_response(self, response: dict[str, Any]) -> dict[str, Any]:
        """Extract Google-specific fields from a response.

        Google may add thoughtSignature or other metadata.
        """
        result: dict[str, Any] = {}

        # Check for usage metadata
        usage_metadata = response.get("usageMetadata")
        if isinstance(usage_metadata, dict):
            result["usage"] = usage_metadata

        return result


# Register the adapter at import time
register(GoogleDecisionsAdapter())
