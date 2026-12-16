"""xAI (Grok) image generation adapter.

xAI's API generates images via:
- Endpoint: OpenAI-compatible ``/v1/images/generations``
- Request: ``prompt``, ``n``, ``size``, ``response_format``
- Response: ``data[].url`` or ``data[].b64_json`` (synchronous)

This adapter implements the MediaEngine protocol for xAI's image generation.

Source: OpenCode ``xai-images.ts``.
"""

from __future__ import annotations

from airlie.media.providers import register
from airlie.media.types import (
    EmbeddingRequest,
    EmbeddingResult,
    ImageRequest,
    ImageResult,
    MediaCapabilities,
    SpeechRequest,
    SpeechResult,
    TranscriptionRequest,
    TranscriptionResult,
    VideoRequest,
    VideoResult,
)


class XaiImageEngine:
    """xAI (Grok) image generation engine."""

    name = "xai_image"

    capabilities = MediaCapabilities(
        kinds=frozenset({"image"}),
        async_generation=False,  # xAI uses synchronous generation
        max_dimensions=(1024, 1024),
        supported_formats=("png", "jpeg", "webp"),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """Generate an image using xAI's API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1/images/generations (OpenAI-compatible)
        2. Parse the response (synchronous)
        """
        # Placeholder: return a mock result
        return ImageResult(
            images=[f"https://api.x.ai/mock/{req.request_id}.png"],
            revised_prompt=req.prompt,
            seed=req.seed,
            finish_reason="stop",
        )

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """xAI does not support video generation in this adapter."""
        raise NotImplementedError("xAI image engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """xAI does not support speech generation in this adapter."""
        raise NotImplementedError("xAI image engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """xAI does not support transcription in this adapter."""
        raise NotImplementedError("xAI image engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """xAI does not support embeddings in this adapter."""
        raise NotImplementedError("xAI image engine does not support embeddings")

    async def health(self) -> bool:
        """Check if xAI is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(XaiImageEngine())
