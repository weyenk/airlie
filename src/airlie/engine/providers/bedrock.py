"""AWS Bedrock provider adapter.

AWS Bedrock provides access to foundation models from Anthropic, AI21, Cohere,
Meta, Mistral, Stability AI, and Amazon via a unified API:
- Endpoint: `/model/{model_id}/converse` (Converse API)
- Request: messages, inferenceConfig, toolConfig
- Response: output with message content

This adapter implements the ProviderAdapter protocol for AWS Bedrock models.

Source: OpenCode ``bedrock-converse.ts``, ``bedrock-event-stream.ts``.
"""

from __future__ import annotations

from typing import Any

from airlie.engine.protocol import ProviderAdapter
from airlie.engine.providers import register


class BedrockAdapter(ProviderAdapter):
    """AWS Bedrock provider adapter."""

    name = "bedrock"

    def augment_body(
        self,
        body: dict[str, Any],
        *,
        thinking: bool,
        budget: int | None,
        model: str,
    ) -> dict[str, Any]:
        """Add AWS Bedrock-specific fields to a request body.

        Bedrock uses the Converse API format, which is different from OpenAI.
        The adapter translates the OpenAI-style body into Bedrock's format.

        Note: This is a placeholder. Full implementation would:
        1. Convert messages to Bedrock's format
        2. Add inferenceConfig (maxTokens, temperature, stopSequences)
        3. Add toolConfig if tools are present
        """
        # Bedrock doesn't have thinking/reasoning fields in the same way
        # Just pass through the base body for now
        return body

    def extract_response(self, response: dict[str, Any]) -> dict[str, Any]:
        """Extract AWS Bedrock-specific fields from a response.

        Bedrock's Converse API returns:
        - output.message.content: the response content
        - stopReason: why generation stopped
        - usage: token counts
        - metrics: latency metrics

        This adapter extracts usage and metrics into a standard format.
        """
        result: dict[str, Any] = {}

        # Extract usage information
        usage = response.get("usage")
        if isinstance(usage, dict):
            result["usage"] = usage

        # Extract metrics
        metrics = response.get("metrics")
        if isinstance(metrics, dict):
            result["metrics"] = metrics

        return result


# Register the adapter at import time
register(BedrockAdapter())
