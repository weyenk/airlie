"""The `generate_image` tool: renders a picture on the deployment's gen server — an OpenAI-shaped images
endpoint (Rapid-MLX on the Studio, docs/integrations/local-gen.md) — and stores it beside the chat's other
attachments through the UploadStore, so the Telegram adapter can send it as a photo and the web chat can
show its link. An empty `tools.image_gen.base_url` leaves the tool unregistered."""

from __future__ import annotations

import base64
import os
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx

from airlie.config.schema import AirlieConfig
from airlie.serve.uploads import UploadStore
from airlie.tools.protocol import ToolContext, ToolResult

UPLOAD_ID = re.compile(r"\b[0-9a-f]{32}\b")
"""The UploadStore's ids: how the adapter and the web find the picture in a tool's answer."""


class GenerateImage:
    name = "generate_image"
    description = (
        "Render a picture from a prompt on the deployment's image server and store it with the chat's "
        "attachments. Write the prompt so it stands alone: subject, style, framing. The picture arrives "
        "as a photo in Telegram and as a link in the web chat on its own — your reply only describes it; "
        "never paste base64 or the picture's bytes into the reply."
    )
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "prompt": {"type": "string", "description": "what to render, complete in itself"},
            "size": {
                "type": "string",
                "description": "WxH, e.g. 1024x1024 (the configured size when absent)",
            },
        },
        "required": ["prompt"],
    }

    def __init__(
        self,
        cfg: AirlieConfig,
        uploads: UploadStore,
        owner: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._spec = cfg.tools.image_gen
        self._uploads = uploads
        self._owner = owner
        self._base = self._spec.base_url.rstrip("/")
        self._transport = transport

    @property
    def usable(self) -> bool:
        """A deployment without a gen server never offers the tool."""
        return bool(self._base)

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        prompt = str(args.get("prompt") or "").strip()
        if not prompt:
            return ToolResult(False, "error: prompt is required")
        size = str(args.get("size") or "").strip() or self._spec.size
        headers = {"Content-Type": "application/json"}
        key = os.environ.get(self._spec.api_key_env, "") if self._spec.api_key_env else ""
        if key:
            headers["Authorization"] = f"Bearer {key}"
        try:
            async with httpx.AsyncClient(timeout=self._spec.timeout_s, transport=self._transport) as client:
                response = await client.post(
                    f"{self._base}/images/generations",
                    json={"model": self._spec.model, "prompt": prompt, "size": size},
                    headers=headers,
                )
        except httpx.HTTPError as e:
            return ToolResult(False, f"error: the image server could not be reached: {type(e).__name__}")
        if response.status_code >= 400:
            return ToolResult(
                False, f"error: the image server answered {response.status_code}: {response.text[:300]}"
            )
        try:
            raw = base64.b64decode(str(response.json()["data"][0]["b64_json"]))
        except (ValueError, KeyError, IndexError, TypeError):
            return ToolResult(False, "error: the image server sent no picture (no b64_json in its answer)")
        if not raw:
            return ToolResult(False, "error: the image server sent an empty picture")

        async def chunks() -> AsyncIterator[bytes]:
            yield raw

        try:
            upload = await self._uploads.save("generated.png", chunks(), self._owner)
        except Exception as e:  # UploadTooLarge, an undecodable header, a full disk
            return ToolResult(False, f"error: the picture could not be stored: {e}")
        return ToolResult(
            True,
            f"image rendered and stored: upload {upload.id} at /v1/airlie/uploads/{upload.id} "
            f"({upload.mime}, {upload.size} bytes). Describe it in your reply.",
        )
