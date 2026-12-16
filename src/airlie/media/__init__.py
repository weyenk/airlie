"""Media generation seam: image, video, speech, transcription, and embeddings.

This module provides the MediaEngine protocol and base types for generating media
content across providers. It sits alongside the Engine seam (text chat) but serves
a different purpose: instead of generating text responses, media engines generate
images, videos, audio, transcriptions, and embeddings.

The seam is designed to be provider-agnostic: a role requests "generate an image"
and airlie handles the wire format, auth, streaming, and error classification for
whichever provider serves that request.
"""

from __future__ import annotations

from airlie.media.types import (
    EmbeddingRequest,
    EmbeddingResult,
    ImageRequest,
    ImageResult,
    MediaCapabilities,
    MediaEngine,
    SpeechRequest,
    SpeechResult,
    TranscriptionRequest,
    TranscriptionResult,
    VideoRequest,
    VideoResult,
)

__all__ = [
    "EmbeddingRequest",
    "EmbeddingResult",
    "ImageRequest",
    "ImageResult",
    "MediaCapabilities",
    "MediaEngine",
    "SpeechRequest",
    "SpeechResult",
    "TranscriptionRequest",
    "TranscriptionResult",
    "VideoRequest",
    "VideoResult",
]
