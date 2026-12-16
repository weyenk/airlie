"""Deepgram speech generation adapter.

Deepgram's API generates speech via:
- Endpoint: ``/v1/speak`` (text-to-speech)
- Request: ``text``, ``model``, ``encoding``, ``container``, etc.
- Response: audio bytes (synchronous, binary response)

This adapter implements the MediaEngine protocol for Deepgram's speech generation.

Source: OpenCode ``deepgram-speech.ts``.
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


class DeepgramSpeechEngine:
    """Deepgram speech generation engine."""

    name = "deepgram_speech"

    capabilities = MediaCapabilities(
        kinds=frozenset({"speech"}),
        async_generation=False,  # Deepgram uses synchronous generation
        supported_formats=("linear16", "flac", "mulaw", "opus", "aac", "mp3"),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """Deepgram does not support image generation in this adapter."""
        raise NotImplementedError("Deepgram speech engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """Deepgram does not support video generation in this adapter."""
        raise NotImplementedError("Deepgram speech engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """Generate speech using Deepgram's API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1/speak
        2. Return audio bytes (binary response)
        """
        # Placeholder: return mock audio
        return SpeechResult(
            audio=b"mock_deepgram_audio_for_" + req.text.encode()[:100],
            format=req.response_format,
        )

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """Deepgram does not support transcription in this adapter."""
        raise NotImplementedError("Deepgram speech engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """Deepgram does not support embeddings in this adapter."""
        raise NotImplementedError("Deepgram speech engine does not support embeddings")

    async def health(self) -> bool:
        """Check if Deepgram is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(DeepgramSpeechEngine())
