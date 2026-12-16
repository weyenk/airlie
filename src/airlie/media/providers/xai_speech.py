"""xAI (Grok) speech generation adapter.

xAI's API generates speech via:
- Endpoint: ``/v1/audio/speech`` (TTS)
- Request: ``model``, ``voice``, ``input``, ``response_format``, etc.
- Response: audio bytes (synchronous, binary response)

This adapter implements the MediaEngine protocol for xAI's speech generation.

Source: OpenCode ``xai-speech.ts``.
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


class XAISpeechEngine:
    """xAI (Grok) speech generation engine (TTS)."""

    name = "xai_speech"

    capabilities = MediaCapabilities(
        kinds=frozenset({"speech"}),
        async_generation=False,  # xAI uses synchronous generation
        supported_formats=("mp3", "opus", "aac", "flac", "wav", "pcm"),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """xAI does not support image generation in this adapter."""
        raise NotImplementedError("xAI speech engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """xAI does not support video generation in this adapter."""
        raise NotImplementedError("xAI speech engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """Generate speech using xAI's TTS API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1/audio/speech
        2. Return audio bytes (binary response)
        """
        # Placeholder: return mock audio
        return SpeechResult(
            audio=b"mock_xai_tts_audio_for_" + req.text.encode()[:100],
            format=req.response_format,
        )

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """xAI does not support transcription in this adapter."""
        raise NotImplementedError("xAI speech engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """xAI does not support embeddings in this adapter."""
        raise NotImplementedError("xAI speech engine does not support embeddings")

    async def health(self) -> bool:
        """Check if xAI is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(XAISpeechEngine())
