"""Google speech generation adapter.

Google's API generates speech via:
- Endpoint: ``/v1/text-to-speech`` (Text-to-Speech)
- Request: ``input``, ``voice``, ``audioConfig``, etc.
- Response: ``audioContent`` (base64-encoded, synchronous)

This adapter implements the MediaEngine protocol for Google's speech generation.

Source: OpenCode ``google-speech.ts``.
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


class GoogleSpeechEngine:
    """Google speech generation engine (Text-to-Speech)."""

    name = "google_speech"

    capabilities = MediaCapabilities(
        kinds=frozenset({"speech"}),
        async_generation=False,  # Google uses synchronous generation
        supported_formats=("mp3", "linear16", "mulaw", "ogg_opus", "pcm"),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """Google does not support image generation in this adapter."""
        raise NotImplementedError("Google speech engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """Google does not support video generation in this adapter."""
        raise NotImplementedError("Google speech engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """Generate speech using Google's Text-to-Speech API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1/text-to-speech
        2. Decode base64 audioContent from response
        """
        # Placeholder: return mock audio
        return SpeechResult(
            audio=b"mock_google_tts_audio_for_" + req.text.encode()[:100],
            format=req.response_format,
        )

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """Google does not support transcription in this adapter."""
        raise NotImplementedError("Google speech engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """Google does not support embeddings in this adapter."""
        raise NotImplementedError("Google speech engine does not support embeddings")

    async def health(self) -> bool:
        """Check if Google is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(GoogleSpeechEngine())
