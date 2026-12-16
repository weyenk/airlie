"""OpenAI image generation adapter.

OpenAI's API generates images via:
- Endpoint: ``/v1/images/generations`` (DALL-E 3) or ``/v1/images/variations``
- Request: ``prompt``, ``n``, ``size``, ``response_format``, ``quality``, ``style``
- Response: ``data[].url`` or ``data[].b64_json`` (synchronous)

This adapter implements the MediaEngine protocol for OpenAI's image generation.

Source: OpenCode ``openai-images.ts``.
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


class OpenAIImageEngine:
    """OpenAI image generation engine."""

    name = "openai_image"

    capabilities = MediaCapabilities(
        kinds=frozenset({"image"}),
        async_generation=False,  # OpenAI uses synchronous generation
        max_dimensions=(1024, 1792),  # DALL-E 3 supports up to 1792x1024 (landscape)
        supported_formats=("png", "jpeg", "webp"),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """Generate an image using OpenAI's API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1/images/generations (DALL-E 3)
        2. Parse the response (synchronous)
        """
        # Placeholder: return a mock result
        return ImageResult(
            images=[f"https://api.openai.com/mock/{req.request_id}.png"],
            revised_prompt=req.prompt,
            seed=req.seed,
            finish_reason="stop",
        )

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """OpenAI does not support video generation in this adapter."""
        raise NotImplementedError("OpenAI image engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """OpenAI does not support speech generation in this adapter."""
        raise NotImplementedError("OpenAI image engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """OpenAI does not support transcription in this adapter."""
        raise NotImplementedError("OpenAI image engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """OpenAI does not support embeddings in this adapter."""
        raise NotImplementedError("OpenAI image engine does not support embeddings")

    async def health(self) -> bool:
        """Check if OpenAI is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(OpenAIImageEngine())
