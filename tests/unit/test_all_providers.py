"""Comprehensive tests for all provider adapters.

Verifies that all 33 providers (8 chat, 2 decisions, 1 cloud, 22 media)
are properly registered and implement their protocols.
"""

from airlie.engine.providers import available_providers, get_adapter
from airlie.media.providers import available_providers as available_media_providers
from airlie.media.providers import get_engine as get_media_engine


def test_all_chat_providers_registered():
    """Verify all 8 chat providers are registered."""
    # Trigger lazy loading by calling get_adapter
    get_adapter("alibaba")
    providers = available_providers()
    expected = {
        "alibaba",
        "zai",
        "venice",
        "openrouter",
        "xai",
        "gemini",
        "cohere",
        "mistral",
    }
    assert expected.issubset(providers), f"Missing chat providers: {expected - providers}"


def test_all_decision_providers_registered():
    """Verify both decision providers are registered."""
    providers = available_providers()
    expected = {"cloudflare", "gemini"}  # gemini handles both chat and decisions
    assert expected.issubset(providers), f"Missing decision providers: {expected - providers}"


def test_bedrock_registered():
    """Verify AWS Bedrock is registered."""
    providers = available_providers()
    assert "bedrock" in providers


def test_all_image_providers_registered():
    """Verify all 7 image providers are registered."""
    # Trigger lazy loading
    get_media_engine("alibaba_image")
    providers = available_media_providers()
    expected = {
        "alibaba_image",
        "minimax_image",
        "xai_image",
        "openai_image",
        "google_image",
        "meta_image",
        "cloudflare_image",
    }
    assert expected.issubset(providers), f"Missing image providers: {expected - providers}"


def test_all_video_providers_registered():
    """Verify all 5 video providers are registered."""
    get_media_engine("minimax_video")  # Trigger lazy loading
    providers = available_media_providers()
    expected = {
        "minimax_video",
        "seedance_video",
        "xai_video",
        "openrouter_video",
        "google_video",
    }
    assert expected.issubset(providers), f"Missing video providers: {expected - providers}"


def test_all_speech_providers_registered():
    """Verify all 6 speech providers are registered."""
    get_media_engine("elevenlabs_speech")  # Trigger lazy loading
    providers = available_media_providers()
    expected = {
        "elevenlabs_speech",
        "deepgram_speech",
        "cartesia_speech",
        "openai_speech",
        "google_speech",
        "xai_speech",
    }
    assert expected.issubset(providers), f"Missing speech providers: {expected - providers}"


def test_all_transcription_providers_registered():
    """Verify all 4 transcription providers are registered."""
    get_media_engine("deepgram_transcription")  # Trigger lazy loading
    providers = available_media_providers()
    expected = {
        "deepgram_transcription",
        "assemblyai_transcription",
        "openai_transcription",
        "google_transcription",
    }
    assert expected.issubset(providers), f"Missing transcription providers: {expected - providers}"


def test_all_embedding_providers_registered():
    """Verify all 3 embedding providers are registered."""
    get_media_engine("openai_embeddings")  # Trigger lazy loading
    providers = available_media_providers()
    expected = {
        "openai_embeddings",
        "google_embeddings",
        "google_vertex_embeddings",
    }
    assert expected.issubset(providers), f"Missing embedding providers: {expected - providers}"


def test_chat_adapter_protocol():
    """Verify chat adapters implement ProviderAdapter protocol."""
    adapter = get_adapter("alibaba")
    assert adapter is not None
    assert hasattr(adapter, "name")
    assert hasattr(adapter, "augment_body")
    assert hasattr(adapter, "extract_response")


def test_media_engine_protocol():
    """Verify media engines implement MediaEngine protocol."""
    engine = get_media_engine("alibaba_image")
    assert engine is not None
    assert hasattr(engine, "name")
    assert hasattr(engine, "generate_image")
    assert hasattr(engine, "capabilities")


def test_provider_count():
    """Verify we have the expected total provider count."""
    # Both registries fill lazily, on the first lookup, and `available_*` reports only what is already
    # loaded. Without these two calls the test passes only when an earlier test in the same process
    # happened to trigger a load — which is why it failed run alone, and under one xdist split but not
    # another. (Same guard as fix/telegram-voice-transcription; identical content, so whichever lands
    # second merges cleanly.)
    get_adapter("alibaba")
    get_media_engine("openai_transcription")
    chat_providers = available_providers()
    media_providers = available_media_providers()

    # Chat + decisions + cloud: alibaba, zai, venice, openrouter, xai,
    # gemini, cohere, mistral, cloudflare, bedrock
    # Note: gemini handles both chat and decisions, so it's counted once
    expected_chat = 10

    # Media: 7 image + 5 video + 6 speech + 4 transcription + 3 embeddings = 25
    expected_media = 25

    assert len(chat_providers) >= expected_chat, (
        f"Expected >= {expected_chat} chat providers, got {len(chat_providers)}"
    )
    assert len(media_providers) >= expected_media, (
        f"Expected >= {expected_media} media providers, got {len(media_providers)}"
    )
