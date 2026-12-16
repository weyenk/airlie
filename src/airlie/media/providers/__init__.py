"""Media provider adapters: per-provider image, video, speech, transcription, and embedding generation.

Each provider in airlie.config.schema.KNOWN_PROVIDERS gets an adapter here. Adapters implement
the MediaEngine protocol and translate airlie's internal representation into provider-specific
wire formats.

The registry maps provider name → adapter instance. Media engines look up the adapter by the
``provider`` field in MediaEngineSpec and call the appropriate method (generate_image, etc.).

Provider modules register themselves at import time. To ensure all providers are loaded,
import this module or call ``load_all_providers()`` explicitly.
"""

from __future__ import annotations

from airlie.media.types import MediaEngine

# Registry: provider name → adapter instance.
_ENGINES: dict[str, MediaEngine] = {}
_loaded = False


def register(engine: MediaEngine) -> None:
    """Register a media provider adapter. Called by each provider module at import time."""
    # We'll use a name attribute on each adapter
    name = getattr(engine, "name", None)
    if name:
        _ENGINES[name] = engine


def get_engine(name: str) -> MediaEngine | None:
    """Look up a media provider adapter by name. Returns None if not yet implemented."""
    load_all_providers()
    return _ENGINES.get(name)


def available_providers() -> frozenset[str]:
    """The set of provider names that have media adapters implemented."""
    return frozenset(_ENGINES.keys())


def load_all_providers() -> None:
    """Load all media provider adapters. Called automatically on first get_engine() call."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    # Import provider modules to trigger registration.
    # Each module calls register() at import time.
    from airlie.media.providers import (  # noqa: F401
        alibaba_image,
        cartesia_speech,
        cloudflare_image,
        deepgram_speech,
        elevenlabs_speech,
        google_image,
        google_video,
        meta_image,
        minimax_image,
        minimax_video,
        openai_image,
        openrouter_video,
        seedance_video,
        xai_image,
        xai_video,
    )
    # Phase 5 in progress. Remaining:
    # from airlie.media.providers import deepgram_transcription  # noqa: F401
    # from airlie.media.providers import assemblyai_transcription  # noqa: F401
    # from airlie.media.providers import openai_transcription  # noqa: F401
    # from airlie.media.providers import google_transcription  # noqa: F401
    # from airlie.media.providers import openai_speech  # noqa: F401
    # from airlie.media.providers import google_speech  # noqa: F401
    # from airlie.media.providers import xai_speech  # noqa: F401
