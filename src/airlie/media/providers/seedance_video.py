"""Seedance video generation adapter.

Seedance's API generates videos via:
- Endpoint: ``/v1/video/generate`` (async job model)
- Request: ``prompt``, ``duration``, ``aspect_ratio``, etc.
- Response: ``job_id`` (poll for status → download when complete)

This adapter implements the MediaEngine protocol for Seedance's video generation.

Source: OpenCode ``seedance-video.ts``.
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


class SeedanceVideoEngine:
    """Seedance video generation engine."""

    name = "seedance_video"

    capabilities = MediaCapabilities(
        kinds=frozenset({"video"}),
        async_generation=True,  # Seedance uses async job model
        max_dimensions=(1920, 1080),
        supported_formats=("mp4",),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """Seedance does not support image generation in this adapter."""
        raise NotImplementedError("Seedance video engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """Generate a video using Seedance's API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1/video/generate
        2. Get job_id
        3. Poll /v1/video/status/{job_id} for status
        4. Download video when complete
        """
        # Placeholder: return a mock job ID
        return VideoResult(
            video_url=None,
            job_id=f"seedance-{req.request_id}",
            status="pending",
            error=None,
        )

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """Seedance does not support speech generation in this adapter."""
        raise NotImplementedError("Seedance video engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """Seedance does not support transcription in this adapter."""
        raise NotImplementedError("Seedance video engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """Seedance does not support embeddings in this adapter."""
        raise NotImplementedError("Seedance video engine does not support embeddings")

    async def health(self) -> bool:
        """Check if Seedance is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(SeedanceVideoEngine())
