"""Cartesia speech generation adapter.

Cartesia's API generates speech via:
- Endpoint: ``/v1/t2a_v2`` (text-to-audio)
- Request: ``text``, ``model``, ``voice``, ``output_format``, etc.
- Response: audio bytes (synchronous, binary response)

This adapter implements the MediaEngine protocol for Cartesia's speech generation.

Source: OpenCode ``cartesia-speech.ts``.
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


class CartesiaSpeechEngine:
    """Cartesia speech generation engine."""

    name = "cartesia_speech"

    capabilities = MediaCapabilities(
        kinds=frozenset({"speech"}),
        async_generation=False,  # Cartesia uses synchronous generation
        supported_formats=("wav", "mp3", "opus", "aac", "flac", "pcm"),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """Cartesia does not support image generation in this adapter."""
        raise NotImplementedError("Cartesia speech engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """Cartesia does not support video generation in this adapter."""
        raise NotImplementedError("Cartesia speech engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """Generate speech using Cartesia's API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1/t2a_v2
        2. Return audio bytes (binary response)
        """
        # Placeholder: return mock audio
        return SpeechResult(
            audio=b"mock_cartesia_audio_for_" + req.text.encode()[:100],
            format=req.response_format,
        )

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """Cartesia does not support transcription in this adapter."""
        raise NotImplementedError("Cartesia speech engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """Cartesia does not support embeddings in this adapter."""
        raise NotImplementedError("Cartesia speech engine does not support embeddings")

    async def health(self) -> bool:
        """Check if Cartesia is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(CartesiaSpeechEngine())
