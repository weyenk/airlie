"""MiniMax video generation adapter.

MiniMax's API generates videos via:
- Endpoint: ``/v1/video_generation`` (async job model)
- Request: ``prompt``, ``duration``, ``resolution``, etc.
- Response: ``task_id`` (poll for status → download when complete)

This adapter implements the MediaEngine protocol for MiniMax's video generation.

Source: OpenCode ``minimax-video.ts``.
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


class MiniMaxVideoEngine:
    """MiniMax video generation engine."""

    name = "minimax_video"

    capabilities = MediaCapabilities(
        kinds=frozenset({"video"}),
        async_generation=True,  # MiniMax uses async job model
        max_dimensions=(1920, 1080),
        supported_formats=("mp4",),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """MiniMax does not support image generation in this adapter."""
        raise NotImplementedError("MiniMax video engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """Generate a video using MiniMax's API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1/video_generation
        2. Get task_id
        3. Poll /v1/query/{task_id} for status
        4. Download video when complete
        """
        # Placeholder: return a mock job ID
        return VideoResult(
            video_url=None,
            job_id=f"minimax-{req.request_id}",
            status="pending",
            error=None,
        )

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """MiniMax does not support speech generation in this adapter."""
        raise NotImplementedError("MiniMax video engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """MiniMax does not support transcription in this adapter."""
        raise NotImplementedError("MiniMax video engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """MiniMax does not support embeddings in this adapter."""
        raise NotImplementedError("MiniMax video engine does not support embeddings")

    async def health(self) -> bool:
        """Check if MiniMax is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(MiniMaxVideoEngine())
