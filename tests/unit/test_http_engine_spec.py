import pytest
from pydantic import ValidationError

from airlie.config.schema import EngineSpec, ModelSpec
from airlie.engine.http_engine import _is_thinking_required_error, _safe_prefix, _TaggedThinkParser

# ---- thinking-required error detection ---------------------------------------------------------------------


def test_is_thinking_required_error_matches_restricted_to():
    assert _is_thinking_required_error("enable_thinking is restricted to true for this model")


def test_is_thinking_required_error_matches_must_be_true():
    assert _is_thinking_required_error("enable_thinking must be true when tools are present")


def test_is_thinking_required_error_ignores_unrelated_errors():
    assert not _is_thinking_required_error("model not found")
    assert not _is_thinking_required_error("rate limit exceeded")
    assert not _is_thinking_required_error("")


def test_engine_requires_base_url_and_models():
    with pytest.raises(ValidationError):
        EngineSpec(kind="http", models=["smart"])  # type: ignore[call-arg]


def test_engine_passthru_defaults_to_identity():
    e = EngineSpec(
        kind="http",
        base_url="http://127.0.0.1:8080/v1",
        models=["smart"],
    )
    assert e.format == "openai"
    assert e.passthru_name("smart") == "smart"
    e2 = EngineSpec(
        kind="http",
        base_url="http://127.0.0.1:8080/v1",
        models=["smart"],
        passthru={"smart": "Qwen3.8-Flash-Next"},
    )
    assert e2.passthru_name("smart") == "Qwen3.8-Flash-Next"


def test_rejects_mlx_vlm_kind():
    with pytest.raises(ValidationError):
        EngineSpec(kind="mlx_vlm", model="smart", port=8080)  # type: ignore[arg-type]


def test_model_spec_is_label_only():
    m = ModelSpec(label="Qwen Flash")
    assert m.label == "Qwen Flash"
    with pytest.raises(ValidationError):
        ModelSpec(repo="x", revision="abc")  # type: ignore[call-arg]


# ---- _TaggedThinkParser tests ---------------------------------------------------------------------------


def test_safe_prefix_returns_full_string_when_no_partial_tag():
    assert _safe_prefix("hello world") == "hello world"


def test_safe_prefix_holds_back_partial_tag():
    assert _safe_prefix("hello <thin") == "hello "
    assert _safe_prefix("hello </thin") == "hello "


def test_tagged_think_parser_splits_single_tag():
    p = _TaggedThinkParser()
    r, a = p.feed("<think>reasoning here</think>answer here")
    assert r == "reasoning here"
    assert a == "answer here"


def test_tagged_think_parser_splits_thinking_tag():
    p = _TaggedThinkParser()
    r, a = p.feed("<thinking>reasoning</thinking>answer")
    assert r == "reasoning"
    assert a == "answer"


def test_tagged_think_parser_handles_tag_split_across_deltas():
    p = _TaggedThinkParser()
    r1, a1 = p.feed("hello <thi")
    assert a1 == "hello "
    assert r1 == ""
    r2, a2 = p.feed("nk>thinking</think>answer")
    assert r2 == "thinking"
    assert a2 == "answer"


def test_tagged_think_parser_plain_text_passes_through():
    p = _TaggedThinkParser()
    r, a = p.feed("no tags here")
    assert r == ""
    assert a == "no tags here"


def test_tagged_think_parser_answer_before_think():
    p = _TaggedThinkParser()
    r, a = p.feed("intro <think>thought</think> outro")
    assert r == "thought"
    assert a == "intro  outro"  # text before and after the think block, both in the answer


def test_tagged_think_parser_answer_after_think_only():
    p = _TaggedThinkParser()
    # first call: open tag
    r1, a1 = p.feed("<think>reason")
    assert r1 == "reason"
    assert a1 == ""
    # second call: close tag + answer
    r2, a2 = p.feed("</think>answer")
    assert r2 == ""
    assert a2 == "answer"


# ---- Provider adapter tests ---------------------------------------------------------------------------


def test_engine_provider_field_defaults_to_none():
    e = EngineSpec(kind="http", base_url="http://127.0.0.1:8080/v1", models=["smart"])
    assert e.provider is None


def test_engine_provider_field_accepts_known_providers():
    e = EngineSpec(
        kind="http",
        base_url="http://127.0.0.1:8080/v1",
        models=["smart"],
        provider="alibaba",
    )
    assert e.provider == "alibaba"


def test_engine_provider_field_rejects_unknown_provider():
    with pytest.raises(ValidationError, match="unknown provider"):
        EngineSpec(
            kind="http",
            base_url="http://127.0.0.1:8080/v1",
            models=["smart"],
            provider="nonexistent-provider",
        )
