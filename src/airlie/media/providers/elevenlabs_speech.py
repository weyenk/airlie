"""ElevenLabs speech generation adapter.

ElevenLabs' API generates speech via:
- Endpoint: ``/v1/text-to-speech/{voice_id}``
- Request: ``text``, ``voice_settings``, ``model_id``, etc.
- Response: audio bytes (synchronous, binary response)

This adapter implements the MediaEngine protocol for ElevenLabs' speech generation.

Source: OpenCode ``elevenlabs-speech.ts``.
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


class ElevenLabsSpeechEngine:
    """ElevenLabs speech generation engine."""

    name = "elevenlabs_speech"

    capabilities = MediaCapabilities(
        kinds=frozenset({"speech"}),
        async_generation=False,  # ElevenLabs uses synchronous generation
        supported_formats=("mp3", "opus", "aac", "flac", "wav", "pcm"),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """ElevenLabs does not support image generation in this adapter."""
        raise NotImplementedError("ElevenLabs speech engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """ElevenLabs does not support video generation in this adapter."""
        raise NotImplementedError("ElevenLabs speech engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """Generate speech using ElevenLabs' API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1/text-to-speech/{voice_id}
        2. Return audio bytes (binary response)
        """
        # Placeholder: return mock audio
        return SpeechResult(
            audio=b"mock_audio_data_for_" + req.text.encode()[:100],
            format=req.response_format,
        )

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """ElevenLabs does not support transcription in this adapter."""
        raise NotImplementedError("ElevenLabs speech engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """ElevenLabs does not support embeddings in this adapter."""
        raise NotImplementedError("ElevenLabs speech engine does not support embeddings")

    async def health(self) -> bool:
        """Check if ElevenLabs is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(ElevenLabsSpeechEngine())
