"""Cloudflare Workers AI decisions adapter.

Cloudflare Workers AI provides decision-making capabilities via:
- Endpoint: `/client/v4/accounts/{account_id}/ai/run/{model_name}`
- Request: model-specific parameters
- Response: decision output

This adapter implements the ProviderAdapter protocol for Cloudflare's decision models.

Source: OpenCode ``cloudflare-run-decisions.ts``.
"""

from __future__ import annotations

from typing import Any

from airlie.engine.protocol import ProviderAdapter
from airlie.engine.providers import register


class CloudflareDecisionsAdapter(ProviderAdapter):
    """Cloudflare Workers AI decisions adapter."""

    name = "cloudflare"

    def augment_body(
        self,
        body: dict[str, Any],
        *,
        thinking: bool,
        budget: int | None,
        model: str,
    ) -> dict[str, Any]:
        """Add Cloudflare-specific fields to a request body.

        Cloudflare Workers AI uses the OpenAI Chat Completions format but may
        add model-specific parameters.
        """
        # Cloudflare doesn't have thinking/reasoning fields yet
        # Just pass through the base body
        return body

    def extract_response(self, response: dict[str, Any]) -> dict[str, Any]:
        """Extract Cloudflare-specific fields from a response.

        Cloudflare may add cost reporting or other metadata.
        """
        result: dict[str, Any] = {}

        # Check for usage/cost information
        usage = response.get("usage")
        if isinstance(usage, dict):
            result["usage"] = usage

        return result


# Register the adapter at import time
register(CloudflareDecisionsAdapter())
