"""The `generate_image` tool: renders a picture on the deployment's gen server — an OpenAI-shaped images
endpoint (Rapid-MLX on the Studio, docs/integrations/local-gen.md) — and stores it beside the chat's other
attachments through the UploadStore, so the Telegram adapter can send it as a photo and the web chat can
show its link. An empty `tools.image_gen.base_url` leaves the tool unregistered. With `image` — the id of a
picture attached to the conversation — the render becomes an edit on that picture (the server's
`/images/edits`), which is how image-to-image reaches the chat."""

from __future__ import annotations

import base64
import os
import re
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx

from airlie.config.schema import AirlieConfig
from airlie.serve.uploads import Upload, UploadStore
from airlie.tools.protocol import ToolContext, ToolResult

UPLOAD_ID = re.compile(r"\b[0-9a-f]{32}\b")
"""The UploadStore's ids: how the adapter and the web find the picture in a tool's answer."""

STORED_URL = re.compile(r"/v1/airlie/uploads/([0-9a-f]{32})")
"""The picture an answer stored: the one id named beside a url. An edit's answer also names its
reference's id bare, and the first hex id in the text is the reference — the delivery side must anchor
on the url or it re-sends the input picture instead of the render."""


def stored_upload_id(output: str) -> str | None:
    """The upload an answer stored, or None when the answer names none beside a url."""
    found = STORED_URL.findall(output)
    return found[-1] if found else None


DESCRIPTION = (
    "Render a picture from a prompt on the deployment's image server and store it with the chat's "
    "attachments. Write the prompt so it stands alone: subject, style, framing. The picture arrives "
    "as a photo in Telegram and as a link in the web chat on its own — your reply only describes it; "
    "never paste base64 or the picture's bytes into the reply."
)


def reference_uploads(
    part_groups: Sequence[Sequence[dict[str, Any]]], store: UploadStore, owner: str, cap: int = 8
) -> list[Upload]:
    """The picture attachments the conversation carries, oldest first and at most `cap` of them: what the
    tool's `image` argument may name. A picture of someone else's, a gone upload, or a non-picture is not
    a reference — the conversation goes on without it."""
    found: dict[str, Upload] = {}
    for parts in part_groups:
        for part in parts:
            if not isinstance(part, dict) or part.get("type") != "airlie_upload":
                continue
            upload = store.get(str(part.get("upload", "")))
            if upload is not None and upload.kind == "image" and upload.owner == owner:
                found[upload.id] = upload
    return list(found.values())[-cap:]


class GenerateImage:
    name = "generate_image"
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "prompt": {"type": "string", "description": "what to render, complete in itself"},
            "size": {
                "type": "string",
                "description": "WxH, e.g. 1024x1024 (the configured size when absent)",
            },
            "image": {
                "type": "string",
                "description": "the id of an attached reference picture to edit, from the reference "
                "images named in the tool's description; omit to generate from text alone",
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
        references: Sequence[Upload] = (),
    ) -> None:
        self._spec = cfg.tools.image_gen
        self._uploads = uploads
        self._owner = owner
        self._base = self._spec.base_url.rstrip("/")
        self._transport = transport
        listed = ", ".join(upload.id for upload in references)
        # The ids live in the description because the model never sees them anywhere else: an attached
        # picture reaches it as pixels, not as a name it could pass back.
        self.description = DESCRIPTION + (
            f" Reference images attached to this conversation: {listed}. Pass one as `image` to edit it."
            if listed
            else ""
        )

    @property
    def usable(self) -> bool:
        """A deployment without a gen server never offers the tool."""
        return bool(self._base)

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        prompt = str(args.get("prompt") or "").strip()
        if not prompt:
            return ToolResult(False, "error: prompt is required")
        size = str(args.get("size") or "").strip() or self._spec.size
        headers: dict[str, str] = {}
        key = os.environ.get(self._spec.api_key_env, "") if self._spec.api_key_env else ""
        if key:
            headers["Authorization"] = f"Bearer {key}"

        image_id = str(args.get("image") or "").strip()
        if image_id:
            upload = self._uploads.get(image_id)
            if upload is None:
                return ToolResult(
                    False, f"error: there is no attachment named {image_id}; name one the description lists"
                )
            if upload.owner != self._owner:
                return ToolResult(False, "error: that attachment belongs to someone else")
            if upload.kind != "image":
                return ToolResult(False, f"error: that attachment is not a picture (it is {upload.kind})")
            try:
                raw = self._uploads.path(upload).read_bytes()
            except OSError as e:
                return ToolResult(False, f"error: the reference picture could not be read: {e}")
        else:
            upload = None

        try:
            async with httpx.AsyncClient(timeout=self._spec.timeout_s, transport=self._transport) as client:
                if upload is not None:
                    response = await client.post(
                        f"{self._base}/images/edits",
                        data={"prompt": prompt, "model": self._spec.model, "size": size},
                        files={"image": (upload.name or "image.png", raw, upload.mime)},
                        headers=headers,
                    )
                else:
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
            pixels = base64.b64decode(str(response.json()["data"][0]["b64_json"]))
        except (ValueError, KeyError, IndexError, TypeError):
            return ToolResult(False, "error: the image server sent no picture (no b64_json in its answer)")
        if not pixels:
            return ToolResult(False, "error: the image server sent an empty picture")

        async def chunks() -> AsyncIterator[bytes]:
            yield pixels

        try:
            stored = await self._uploads.save("generated.png", chunks(), self._owner)
        except Exception as e:  # UploadTooLarge, an undecodable header, a full disk
            return ToolResult(False, f"error: the picture could not be stored: {e}")
        what = f"edited from reference {upload.id}" if upload is not None else "rendered"
        return ToolResult(
            True,
            f"image {what} and stored: upload {stored.id} at /v1/airlie/uploads/{stored.id} "
            f"({stored.mime}, {stored.size} bytes). Describe it in your reply.",
        )
