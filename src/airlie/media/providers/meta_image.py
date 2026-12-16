"""Meta image generation adapter.

Meta's API generates images via:
- Endpoint: ``/v1/images/generations`` (Meta's Llama-based image model)
- Request: ``prompt``, ``n``, ``size``, etc.
- Response: ``data[].url`` or ``data[].b64_json`` (synchronous)

This adapter implements the MediaEngine protocol for Meta's image generation.

Source: OpenCode ``meta-images.ts``.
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


class MetaImageEngine:
    """Meta image generation engine."""

    name = "meta_image"

    capabilities = MediaCapabilities(
        kinds=frozenset({"image"}),
        async_generation=False,  # Meta uses synchronous generation
        max_dimensions=(1024, 1024),
        supported_formats=("png", "jpeg"),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """Generate an image using Meta's API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1/images/generations
        2. Parse the response (synchronous)
        """
        # Placeholder: return a mock result
        return ImageResult(
            images=[f"https://api.meta.ai/mock/{req.request_id}.png"],
            revised_prompt=req.prompt,
            seed=req.seed,
            finish_reason="stop",
        )

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """Meta does not support video generation in this adapter."""
        raise NotImplementedError("Meta image engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """Meta does not support speech generation in this adapter."""
        raise NotImplementedError("Meta image engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """Meta does not support transcription in this adapter."""
        raise NotImplementedError("Meta image engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """Meta does not support embeddings in this adapter."""
        raise NotImplementedError("Meta image engine does not support embeddings")

    async def health(self) -> bool:
        """Check if Meta is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(MetaImageEngine())
