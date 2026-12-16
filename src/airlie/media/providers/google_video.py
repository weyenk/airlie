"""Google (Veo) video generation adapter.

Google's API generates videos via:
- Endpoint: ``/v1beta/models/veeio-1:predict`` (async job model)
- Request: ``instances[].prompt``, ``parameters.durationSeconds``, etc.
- Response: ``job_id`` (poll for status → download when complete)

This adapter implements the MediaEngine protocol for Google's video generation.

Source: OpenCode ``google-video.ts``.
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


class GoogleVideoEngine:
    """Google (Veo) video generation engine."""

    name = "google_video"

    capabilities = MediaCapabilities(
        kinds=frozenset({"video"}),
        async_generation=True,  # Google uses async job model
        max_dimensions=(1920, 1080),
        supported_formats=("mp4",),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """Google does not support image generation in this adapter."""
        raise NotImplementedError("Google video engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """Generate a video using Google's Veo API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1beta/models/veeio-1:predict
        2. Get job_id
        3. Poll /v1beta/models/veeio-1/{job_id} for status
        4. Download video when complete
        """
        # Placeholder: return a mock job ID
        return VideoResult(
            video_url=None,
            job_id=f"google-{req.request_id}",
            status="pending",
            error=None,
        )

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """Google does not support speech generation in this adapter."""
        raise NotImplementedError("Google video engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """Google does not support transcription in this adapter."""
        raise NotImplementedError("Google video engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """Google does not support embeddings in this adapter."""
        raise NotImplementedError("Google video engine does not support embeddings")

    async def health(self) -> bool:
        """Check if Google is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(GoogleVideoEngine())
