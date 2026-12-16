"""Google (Imagen) image generation adapter.

Google's API generates images via:
- Endpoint: ``/v1beta/models/imagen-3.0-generate-001:predict``
- Request: ``instances[].prompt``, ``parameters.sampleCount``, etc.
- Response: ``predictions[].bytesBase64Encoded`` (synchronous)

This adapter implements the MediaEngine protocol for Google's image generation.

Source: OpenCode ``google-images.ts``.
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


class GoogleImageEngine:
    """Google (Imagen) image generation engine."""

    name = "google_image"

    capabilities = MediaCapabilities(
        kinds=frozenset({"image"}),
        async_generation=False,  # Google Imagen uses synchronous generation
        max_dimensions=(1024, 1024),
        supported_formats=("png", "jpeg"),
    )

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """Generate an image using Google's Imagen API.

        This is a placeholder implementation. Full implementation would:
        1. POST to /v1beta/models/imagen-3.0-generate-001:predict
        2. Parse the response (synchronous)
        """
        # Placeholder: return a mock result
        return ImageResult(
            images=[f"data:image/png;base64,mock_{req.request_id}"],
            revised_prompt=req.prompt,
            seed=req.seed,
            finish_reason="stop",
        )

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """Google does not support video generation in this adapter."""
        raise NotImplementedError("Google image engine does not support video generation")

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """Google does not support speech generation in this adapter."""
        raise NotImplementedError("Google image engine does not support speech generation")

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """Google does not support transcription in this adapter."""
        raise NotImplementedError("Google image engine does not support transcription")

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """Google does not support embeddings in this adapter."""
        raise NotImplementedError("Google image engine does not support embeddings")

    async def health(self) -> bool:
        """Check if Google is reachable."""
        # Placeholder: always return True
        return True


# Register the adapter at import time
register(GoogleImageEngine())
