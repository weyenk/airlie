"""Google transcription adapter.

Google's API transcribes audio via:
- Endpoint: ``/v1/speech:recognize`` (Speech-to-Text)
- Request: ``config``, ``audio`` (base64 or URI), ``languageCode``, etc.
- Response: ``results[].transcript`` (synchronous or async for long audio)

This adapter implements the MediaEngine protocol for Google's transcription.

Source: OpenCode ``google-transcription.ts``.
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


class GoogleTranscriptionEngine:
    """Google transcription engine (Speech-to-Text)."""

    name = "google_transcription"

    capabilities = MediaCapabilities(
        kinds=frozenset({"transcription"}),
        async_generation=False,  # Google can be sync or async; this adapter uses sync
        supported_formats=("mp3", "wav", "flac", "aac", "ogg", "mp4"),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """Google does not support image generation in this adapter."""
        raise NotImplementedError("Google transcription engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """Google does not support video generation in this adapter."""
        raise NotImplementedError("Google transcription engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """Google does not support speech generation in this adapter."""
        raise NotImplementedError("Google transcription engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """Transcribe audio using Google's Speech-to-Text API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1/speech:recognize with audio data
        2. Parse the response (synchronous)
        """
        # Placeholder: return mock transcription
        return TranscriptionResult(
            text="mock_google_transcription",
            language=req.language or "en",
            duration_seconds=None,
            segments=[],
        )

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """Google does not support embeddings in this adapter."""
        raise NotImplementedError("Google transcription engine does not support embeddings")

    async def health(self) -> bool:
        """Check if Google is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(GoogleTranscriptionEngine())
