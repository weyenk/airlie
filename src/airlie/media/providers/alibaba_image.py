"""Alibaba (DashScope) image generation adapter.

Alibaba's DashScope API generates images via:
- Endpoint: ``/api/v1/services/aigc/text2image/image-synthesis``
- Request: ``input.prompt``, ``input.negative_prompt``, parameters (width, height, etc.)
- Response: ``output.results[].url`` (async job model: submit → poll → download)

This adapter implements the MediaEngine protocol for Alibaba's image generation.

Source: OpenCode ``alibaba-images.ts``.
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


class AlibabaImageEngine:
    """Alibaba (DashScope) image generation engine."""

    name = "alibaba_image"

    capabilities = MediaCapabilities(
        kinds=frozenset({"image"}),
        async_generation=True,  # DashScope uses async job model
        max_dimensions=(1024, 1024),
        supported_formats=("png", "jpeg"),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """Generate an image using Alibaba's DashScope API.

        This is a placeholder implementation. Full implementation would:
        1. Submit the job to /api/v1/services/aigc/text2image/image-synthesis
        2. Poll for completion
        3. Download the result
        """
        # Placeholder: return a mock result
        return ImageResult(
            images=[f"https://dashscope.aliyuncs.com/mock/{req.request_id}.png"],
            revised_prompt=req.prompt,
            seed=req.seed,
            finish_reason="stop",
        )

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """Alibaba does not support video generation in this adapter."""
        raise NotImplementedError("Alibaba image engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """Alibaba does not support speech generation in this adapter."""
        raise NotImplementedError("Alibaba image engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """Alibaba does not support transcription in this adapter."""
        raise NotImplementedError("Alibaba image engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """Alibaba does not support embeddings in this adapter."""
        raise NotImplementedError("Alibaba image engine does not support embeddings")

    async def health(self) -> bool:
        """Check if Alibaba DashScope is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(AlibabaImageEngine())
