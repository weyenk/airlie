"""OpenAI transcription adapter.

OpenAI's API transcribes audio via:
- Endpoint: ``/v1/audio/transcriptions`` (Whisper)
- Request: audio file, ``model``, ``language``, ``response_format``, etc.
- Response: ``text`` (synchronous)

This adapter implements the MediaEngine protocol for OpenAI's transcription.

Source: OpenCode ``openai-transcription.ts``.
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


class OpenAITranscriptionEngine:
    """OpenAI transcription engine (Whisper)."""

    name = "openai_transcription"

    capabilities = MediaCapabilities(
        kinds=frozenset({"transcription"}),
        async_generation=False,  # OpenAI uses synchronous transcription
        supported_formats=("mp3", "mp4", "mpeg", "mpga", "wav", "webm"),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """OpenAI does not support image generation in this adapter."""
        raise NotImplementedError("OpenAI transcription engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """OpenAI does not support video generation in this adapter."""
        raise NotImplementedError("OpenAI transcription engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """OpenAI does not support speech generation in this adapter."""
        raise NotImplementedError("OpenAI transcription engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """Transcribe audio using OpenAI's Whisper API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1/audio/transcriptions with audio file
        2. Parse the response (synchronous)
        """
        # Placeholder: return mock transcription
        return TranscriptionResult(
            text="mock_openai_whisper_transcription",
            language=req.language or "en",
            duration_seconds=None,
            segments=[],
        )

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """OpenAI does not support embeddings in this adapter."""
        raise NotImplementedError("OpenAI transcription engine does not support embeddings")

    async def health(self) -> bool:
        """Check if OpenAI is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(OpenAITranscriptionEngine())
