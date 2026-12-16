"""Alibaba (Qwen/DashScope) provider adapter.

Alibaba speaks OpenAI Chat Completions but adds provider-specific fields:
- ``enable_thinking``: enable extended thinking/reasoning
- ``thinking_budget``: token budget for thinking (separate from max_tokens)
- ``preserve_thinking``: keep thinking in the response
- ``clear_thinking``: clear thinking from context after generation
- ``enable_search``: enable web search tool
- ``search_options``: configure search behavior
- ``repetition_penalty``: penalize repetition (>1.0)
- ``parallel_tool_calls``: allow multiple tool calls in one turn
- ``top_k``: top-k sampling

Source: OpenCode ``alibaba-chat.ts`` (3.6 KB).
"""

from __future__ import annotations

from typing import Any

from airlie.engine.providers import register


class AlibabaAdapter:
    """Alibaba (Qwen/DashScope) provider adapter."""

    name = "alibaba"

    def augment_body(
        self,
        body: dict[str, Any],
        *,
        thinking: bool,
        budget: int | None,
        model: str,
    ) -> dict[str, Any]:
        """Add Alibaba-specific fields to a Chat Completions request body.

        Alibaba's DashScope API accepts these fields on top of the OpenAI Chat Completions schema.
        """
        # Thinking/reasoning fields
        if thinking:
            body["enable_thinking"] = True
            if budget is not None:
                body["thinking_budget"] = budget
            # Preserve thinking in the response so the client can see it
            body["preserve_thinking"] = True
        else:
            body["enable_thinking"] = False
            # Clear thinking from context after generation
            body["clear_thinking"] = True

        # Search tool (Alibaba-specific)
        # Enable by default; the orchestrator can disable if needed
        body.setdefault("enable_search", False)

        # Repetition penalty: Alibaba uses the same field name as OpenAI
        # but we ensure it's passed through correctly
        # (The base body already has repetition_penalty if != 1.0)

        # Parallel tool calls: Alibaba supports this
        # Enable by default for tool-heavy workflows
        body.setdefault("parallel_tool_calls", True)

        return body

    def extract_response(self, response: dict[str, Any]) -> dict[str, Any]:
        """Extract Alibaba-specific fields from a response.

        Alibaba may add cost reporting or reasoning details.
        For now, return empty — the base response parsing handles the rest.
        """
        return {}


# Register the adapter at import time
register(AlibabaAdapter())
