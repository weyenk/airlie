"""Media generation data types.

These types define the contract between airlie and media engines (image, video,
speech, transcription, embeddings). The orchestrator speaks only these types;
media engines translate to their wire format.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

MediaKind = Literal["image", "video", "speech", "transcription", "embedding"]


@dataclass(frozen=True)
class MediaCapabilities:
    """What a media engine can do."""

    kinds: frozenset[MediaKind]
    """The kinds of media this engine supports (image, video, speech, etc.)."""

    async_generation: bool = False
    """True if this engine uses async job submission + polling (common for video)."""

    max_dimensions: tuple[int, int] | None = None
    """(max_width, max_height) for image/video, if applicable."""

    supported_formats: tuple[str, ...] = ()
    """Supported output formats (e.g., ('png', 'jpeg') for images)."""


@dataclass(frozen=True)
class ImageRequest:
    """A request to generate an image."""

    prompt: str
    model: str
    width: int = 1024
    height: int = 1024
    negative_prompt: str | None = None
    num_images: int = 1
    seed: int | None = None
    response_format: Literal["url", "b64_json"] = "url"
    request_id: str = field(default_factory=lambda: "")


@dataclass(frozen=True)
class ImageResult:
    """The result of an image generation request."""

    images: list[str]
    """URLs or base64-encoded images, depending on the request's response_format."""

    revised_prompt: str | None = None
    """The prompt the model actually used (some providers revise it)."""

    seed: int | None = None
    """The seed used for generation, if applicable."""

    finish_reason: Literal["stop", "content_filter", "error"] = "stop"


@dataclass(frozen=True)
class VideoRequest:
    """A request to generate a video."""

    prompt: str
    model: str
    duration_seconds: int = 4
    resolution: Literal["720p", "1080p", "4k"] = "1080p"
    seed: int | None = None
    request_id: str = field(default_factory=lambda: "")


@dataclass(frozen=True)
class VideoResult:
    """The result of a video generation request."""

    video_url: str | None = None
    """URL to the generated video, if available."""

    job_id: str | None = None
    """Job ID for async video generation (poll for status)."""

    status: Literal["pending", "processing", "completed", "failed"] = "pending"
    """Status of the video generation job."""

    error: str | None = None
    """Error message if status is 'failed'."""


@dataclass(frozen=True)
class SpeechRequest:
    """A request to generate speech from text."""

    text: str
    model: str
    voice: str = ""
    """The engine's voice name; empty leaves the engine's own default to stand."""
    speed: float | None = None
    """Speech rate; None leaves the engine's own default to stand."""
    response_format: Literal["mp3", "opus", "aac", "flac", "wav", "pcm"] = "mp3"
    base_url: str = ""
    """The engine's OpenAI-compatible root, e.g. ``http://engine:8000/v1``. It travels on the
    request because ``airlie.media.providers`` registers one adapter per provider name at import time,
    so an instance cannot carry a per-deployment endpoint."""
    api_key: str = ""
    """Bearer credential for ``base_url``; empty sends no Authorization header."""
    request_id: str = field(default_factory=lambda: "")


@dataclass(frozen=True)
class SpeechResult:
    """The result of a speech generation request."""

    audio: bytes
    """The generated audio data."""

    format: str = "mp3"
    """The audio format (mp3, opus, etc.)."""


@dataclass(frozen=True)
class TranscriptionRequest:
    """A request to transcribe audio to text."""

    audio: bytes
    model: str
    language: str | None = None
    """ISO 639-1 language code (e.g., 'en', 'es'). None for auto-detect."""

    prompt: str | None = None
    """Optional prompt to guide the transcription."""

    response_format: Literal["json", "text", "srt", "verbose_json", "vtt"] = "json"

    base_url: str = ""
    """The engine's OpenAI-compatible root, e.g. ``http://engine:8000/v1``. It travels on the
    request because ``airlie.media.providers`` registers one adapter per provider name at import time,
    so an instance cannot carry a per-deployment endpoint."""

    api_key: str = ""
    """Bearer credential for ``base_url``; empty sends no Authorization header."""

    filename: str = "voice.ogg"
    """The name the audio rides up as in the multipart body. Format-sniffing servers read the
    extension, so it must match the bytes in ``audio``."""

    request_id: str = field(default_factory=lambda: "")


@dataclass(frozen=True)
class TranscriptionResult:
    """The result of a transcription request."""

    text: str
    """The transcribed text."""

    language: str | None = None
    """Detected or specified language."""

    duration_seconds: float | None = None
    """Duration of the audio, if known."""

    segments: list[dict[str, Any]] = field(default_factory=list)
    """Timestamped segments, if available."""


class UnusableReply(RuntimeError):
    """A media engine answered with success but not with anything readable as the result asked for."""


@dataclass(frozen=True)
class EmbeddingRequest:
    """A request to generate embeddings."""

    input: str | list[str]
    model: str
    encoding_format: Literal["float", "base64"] = "float"
    request_id: str = field(default_factory=lambda: "")


@dataclass(frozen=True)
class EmbeddingResult:
    """The result of an embedding request."""

    embeddings: list[list[float]]
    """The generated embeddings, one list of floats per input."""

    model: str = ""
    """The model used for embedding."""

    usage: dict[str, int] = field(default_factory=dict)
    """Usage statistics (prompt_tokens, total_tokens)."""


class MediaEngine(Protocol):
    """The seam between airlie and any media generation engine.

    Media engines generate images, videos, speech, transcriptions, or embeddings.
    They are selected by the ``provider`` field in MediaEngineSpec and translate
    airlie's internal representation into the provider's wire format.
    """

    capabilities: MediaCapabilities

    async def generate_image(self, req: ImageRequest) -> ImageResult:
        """Generate an image from a text prompt."""
        ...

    async def generate_video(self, req: VideoRequest) -> VideoResult:
        """Generate a video from a text prompt. May be async (job submission + polling)."""
        ...

    async def generate_speech(self, req: SpeechRequest) -> SpeechResult:
        """Generate speech (text-to-speech) from text."""
        ...

    async def transcribe(self, req: TranscriptionRequest) -> TranscriptionResult:
        """Transcribe audio to text (speech-to-text)."""
        ...

    async def embed(self, req: EmbeddingRequest) -> EmbeddingResult:
        """Generate embeddings from text."""
        ...

    async def health(self) -> bool:
        """Check if the media engine is healthy and reachable."""
        ...
