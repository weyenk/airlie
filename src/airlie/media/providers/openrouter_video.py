"""OpenRouter video generation adapter.

OpenRouter's API generates videos via:
- Endpoint: ``/api/v1/video/generate`` (async job model)
- Request: ``prompt``, ``model``, ``duration``, etc.
- Response: ``task_id`` (poll for status → download when complete)

This adapter implements the MediaEngine protocol for OpenRouter's video generation.

Source: OpenCode ``openrouter-video.ts``.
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


class OpenRouterVideoEngine:
    """OpenRouter video generation engine."""

    name = "openrouter_video"

    capabilities = MediaCapabilities(
        kinds=frozenset({"video"}),
        async_generation=True,  # OpenRouter uses async job model
        max_dimensions=(1920, 1080),
        supported_formats=("mp4",),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """OpenRouter does not support image generation in this adapter."""
        raise NotImplementedError("OpenRouter video engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """Generate a video using OpenRouter's API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /api/v1/video/generate
        2. Get task_id
        3. Poll /api/v1/video/status/{task_id} for status
        4. Download video when complete
        """
        # Placeholder: return a mock job ID
        return VideoResult(
            video_url=None,
            job_id=f"openrouter-{req.request_id}",
            status="pending",
            error=None,
        )

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """OpenRouter does not support speech generation in this adapter."""
        raise NotImplementedError("OpenRouter video engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """OpenRouter does not support transcription in this adapter."""
        raise NotImplementedError("OpenRouter video engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """OpenRouter does not support embeddings in this adapter."""
        raise NotImplementedError("OpenRouter video engine does not support embeddings")

    async def health(self) -> bool:
        """Check if OpenRouter is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(OpenRouterVideoEngine())
