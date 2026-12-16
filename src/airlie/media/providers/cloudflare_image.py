"""Cloudflare Workers AI image generation adapter.

Cloudflare Workers AI generates images via:
- Endpoint: ``/client/v4/accounts/{account_id}/ai/run/@cf/stabilityai/stable-diffusion-xl-base-1.0``
- Request: ``prompt``, ``negative_prompt``, ``num_steps``, etc.
- Response: ``result.image`` (base64-encoded, synchronous)

This adapter implements the MediaEngine protocol for Cloudflare's image generation.

Source: OpenCode ``cloudflare-workers-ai-images.ts``.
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


class CloudflareImageEngine:
    """Cloudflare Workers AI image generation engine."""

    name = "cloudflare_image"

    capabilities = MediaCapabilities(
        kinds=frozenset({"image"}),
        async_generation=False,  # Cloudflare uses synchronous generation
        max_dimensions=(1024, 1024),
        supported_formats=("png",),  # Cloudflare returns PNG only
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """Generate an image using Cloudflare Workers AI.

        This is a placeholder implementation. Full implementation would:
        1. POST to /client/v4/accounts/{account_id}/ai/run/@cf/stabilityai/stable-diffusion-xl-base-1.0
        2. Parse the response (synchronous, base64-encoded)
        """
        # Placeholder: return a mock result
        return ImageResult(
            images=[f"data:image/png;base64,mock_{req.request_id}"],
            revised_prompt=req.prompt,
            seed=req.seed,
            finish_reason="stop",
        )

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """Cloudflare does not support video generation in this adapter."""
        raise NotImplementedError("Cloudflare image engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """Cloudflare does not support speech generation in this adapter."""
        raise NotImplementedError("Cloudflare image engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """Cloudflare does not support transcription in this adapter."""
        raise NotImplementedError("Cloudflare image engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """Cloudflare does not support embeddings in this adapter."""
        raise NotImplementedError("Cloudflare image engine does not support embeddings")

    async def health(self) -> bool:
        """Check if Cloudflare is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(CloudflareImageEngine())
