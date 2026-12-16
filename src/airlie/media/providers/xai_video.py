"""xAI (Grok) video generation adapter.

xAI's API generates videos via:
- Endpoint: ``/v1/video/generate`` (synchronous or async depending on model)
- Request: ``prompt``, ``duration``, ``resolution``, etc.
- Response: ``video_url`` (synchronous) or ``job_id`` (async)

This adapter implements the MediaEngine protocol for xAI's video generation.

Source: OpenCode ``xai-video.ts``.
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


class XaiVideoEngine:
    """xAI (Grok) video generation engine."""

    name = "xai_video"

    capabilities = MediaCapabilities(
        kinds=frozenset({"video"}),
        async_generation=False,  # xAI uses synchronous generation (for now)
        max_dimensions=(1920, 1080),
        supported_formats=("mp4",),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """xAI does not support image generation in this adapter."""
        raise NotImplementedError("xAI video engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """Generate a video using xAI's API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1/video/generate
        2. Wait for completion (synchronous)
        3. Return video_url
        """
        # Placeholder: return a mock result
        return VideoResult(
            video_url=f"https://api.x.ai/mock/{req.request_id}.mp4",
            job_id=None,
            status="completed",
            error=None,
        )

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """xAI does not support speech generation in this adapter."""
        raise NotImplementedError("xAI video engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """xAI does not support transcription in this adapter."""
        raise NotImplementedError("xAI video engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """xAI does not support embeddings in this adapter."""
        raise NotImplementedError("xAI video engine does not support embeddings")

    async def health(self) -> bool:
        """Check if xAI is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(XaiVideoEngine())
