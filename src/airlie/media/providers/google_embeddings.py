"""Google embeddings adapter.

Google's API generates embeddings via:
- Endpoint: ``/v1/models/text-embedding-004:embedContent``
- Request: ``content``, ``model``, etc.
- Response: ``embedding.values`` (list of floats, synchronous)

This adapter implements the MediaEngine protocol for Google's embeddings.

Source: OpenCode ``google-embed-content.ts``.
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


class GoogleEmbeddingsEngine:
    """Google embeddings engine (text-embedding-004)."""

    name = "google_embeddings"

    capabilities = MediaCapabilities(
        kinds=frozenset({"embedding"}),
        async_generation=False,  # Google uses synchronous generation
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """Google does not support image generation in this adapter."""
        raise NotImplementedError("Google embeddings engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """Google does not support video generation in this adapter."""
        raise NotImplementedError("Google embeddings engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """Google does not support speech generation in this adapter."""
        raise NotImplementedError("Google embeddings engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """Google does not support transcription in this adapter."""
        raise NotImplementedError("Google embeddings engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """Generate embeddings using Google's API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1/models/text-embedding-004:embedContent
        2. Parse the response (synchronous)
        """
        # Placeholder: return mock embeddings
        input_count = len(req.input) if isinstance(req.input, list) else 1
        return EmbeddingResult(
            embeddings=[[0.1] * 768 for _ in range(input_count)],  # 768 dims for text-embedding-004
            model=req.model,
            usage={"prompt_tokens": 10, "total_tokens": 10},
        )

    async def health(self) -> bool:
        """Check if Google is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(GoogleEmbeddingsEngine())
