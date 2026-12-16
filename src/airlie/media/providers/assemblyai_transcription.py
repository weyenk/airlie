"""AssemblyAI transcription adapter.

AssemblyAI's API transcribes audio via:
- Endpoint: ``/v2/listen`` (speech-to-text) or async job model
- Request: audio URL or bytes, ``language``, ``smart_format``, etc.
- Response: ``text``, ``confidence``, ``words`` (synchronous or async)

This adapter implements the MediaEngine protocol for AssemblyAI's transcription.

Source: OpenCode ``assemblyai-transcription.ts``.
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


class AssemblyAITranscriptionEngine:
    """AssemblyAI transcription engine."""

    name = "assemblyai_transcription"

    capabilities = MediaCapabilities(
        kinds=frozenset({"transcription"}),
        async_generation=False,  # AssemblyAI can be sync or async; this adapter uses sync
        supported_formats=("mp3", "wav", "flac", "ogg", "aac", "m4a"),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """AssemblyAI does not support image generation in this adapter."""
        raise NotImplementedError("AssemblyAI transcription engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """AssemblyAI does not support video generation in this adapter."""
        raise NotImplementedError("AssemblyAI transcription engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """AssemblyAI does not support speech generation in this adapter."""
        raise NotImplementedError("AssemblyAI transcription engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """Transcribe audio using AssemblyAI's API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v2/listen with audio data
        2. Parse the response (synchronous)
        """
        # Placeholder: return mock transcription
        return TranscriptionResult(
            text="mock_assemblyai_transcription",
            language=req.language or "en",
            duration_seconds=None,
            segments=[],
        )

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """AssemblyAI does not support embeddings in this adapter."""
        raise NotImplementedError("AssemblyAI transcription engine does not support embeddings")

    async def health(self) -> bool:
        """Check if AssemblyAI is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(AssemblyAITranscriptionEngine())
