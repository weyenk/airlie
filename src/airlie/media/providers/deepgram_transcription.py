"""Deepgram transcription adapter.

Deepgram's API transcribes audio via:
- Endpoint: ``/v1/listen`` (speech-to-text)
- Request: audio bytes, ``model``, ``language``, ``smart_format``, etc.
- Response: ``results.channels[].alternatives[].transcript`` (synchronous)

This adapter implements the MediaEngine protocol for Deepgram's transcription.

Source: OpenCode ``deepgram-transcription.ts``.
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


class DeepgramTranscriptionEngine:
    """Deepgram transcription engine."""

    name = "deepgram_transcription"

    capabilities = MediaCapabilities(
        kinds=frozenset({"transcription"}),
        async_generation=False,  # Deepgram uses synchronous transcription
        supported_formats=("linear16", "flac", "mulaw", "opus", "aac", "mp3", "wav"),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """Deepgram does not support image generation in this adapter."""
        raise NotImplementedError("Deepgram transcription engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """Deepgram does not support video generation in this adapter."""
        raise NotImplementedError("Deepgram transcription engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """Deepgram does not support speech generation in this adapter."""
        raise NotImplementedError("Deepgram transcription engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """Transcribe audio using Deepgram's API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1/listen with audio bytes
        2. Parse the response (synchronous)
        """
        # Placeholder: return mock transcription
        return TranscriptionResult(
            text="mock_deepgram_transcription",
            language=req.language or "en",
            duration_seconds=None,
            segments=[],
        )

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """Deepgram does not support embeddings in this adapter."""
        raise NotImplementedError("Deepgram transcription engine does not support embeddings")

    async def health(self) -> bool:
        """Check if Deepgram is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(DeepgramTranscriptionEngine())
