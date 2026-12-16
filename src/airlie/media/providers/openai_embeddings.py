"""OpenAI embeddings adapter.

OpenAI's API generates embeddings via:
- Endpoint: ``/v1/embeddings``
- Request: ``input``, ``model``, ``encoding_format``, etc.
- Response: ``data[].embedding`` (list of floats, synchronous)

This adapter implements the MediaEngine protocol for OpenAI's embeddings.

Source: OpenCode ``openai-embeddings.ts``.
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


class OpenAIEmbeddingsEngine:
    """OpenAI embeddings engine."""

    name = "openai_embeddings"

    capabilities = MediaCapabilities(
        kinds=frozenset({"embedding"}),
        async_generation=False,  # OpenAI uses synchronous generation
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """OpenAI does not support image generation in this adapter."""
        raise NotImplementedError("OpenAI embeddings engine does not support image generation")

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """OpenAI does not support video generation in this adapter."""
        raise NotImplementedError("OpenAI embeddings engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """OpenAI does not support speech generation in this adapter."""
        raise NotImplementedError("OpenAI embeddings engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """OpenAI does not support transcription in this adapter."""
        raise NotImplementedError("OpenAI embeddings engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """Generate embeddings using OpenAI's API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1/embeddings
        2. Parse the response (synchronous)
        """
        # Placeholder: return mock embeddings
        input_count = len(req.input) if isinstance(req.input, list) else 1
        return EmbeddingResult(
            embeddings=[[0.1] * 1536 for _ in range(input_count)],  # 1536 dims for text-embedding-3-small
            model=req.model,
            usage={"prompt_tokens": 10, "total_tokens": 10},
        )

    async def health(self) -> bool:
        """Check if OpenAI is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(OpenAIEmbeddingsEngine())
