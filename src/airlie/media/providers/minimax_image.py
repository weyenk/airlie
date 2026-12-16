"""MiniMax image generation adapter.

MiniMax's API generates images via:
- Endpoint: ``/v1/image_generation``
- Request: ``prompt``, ``n``, ``size``, etc.
- Response: ``data[].url`` (async job model: submit → poll → download)

This adapter implements the MediaEngine protocol for MiniMax's image generation.

Source: OpenCode ``minimax-images.ts``.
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


class MiniMaxImageEngine:
    """MiniMax image generation engine."""

    name = "minimax_image"

    capabilities = MediaCapabilities(
        kinds=frozenset({"image"}),
        async_generation=True,  # MiniMax uses async job model
        max_dimensions=(2048, 2048),
        supported_formats=("png", "jpeg"),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """Generate an image using MiniMax's API.

        This is a placeholder implementation. Full implementation would:
        1. Submit the job to /v1/image_generation
        2. Poll for completion
        3. Download the result
        """
        # Placeholder: return a mock result
        return ImageResult(
            images=[f"https://api.minimax.chat/mock/{req.request_id}.png"],
            revised_prompt=req.prompt,
            seed=req.seed,
            finish_reason="stop",
        )

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """MiniMax does not support video generation in this adapter."""
        raise NotImplementedError("MiniMax image engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """MiniMax does not support speech generation in this adapter."""
        raise NotImplementedError("MiniMax image engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """MiniMax does not support transcription in this adapter."""
        raise NotImplementedError("MiniMax image engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """MiniMax does not support embeddings in this adapter."""
        raise NotImplementedError("MiniMax image engine does not support embeddings")

    async def health(self) -> bool:
        """Check if MiniMax is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(MiniMaxImageEngine())
