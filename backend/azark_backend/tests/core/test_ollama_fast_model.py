from core.llm.providers.ollama import (
    DEFAULT_FAST_MODEL,
    _ThinkBlockStreamFilter,
    _build_ollama_payload,
    select_available_fast_model,
    strip_think_blocks,
)
from core.llm.providers.contracts import InferenceRequest


def test_configured_fast_model_is_used_when_present():
    tags = [
        {"name": DEFAULT_FAST_MODEL, "size": 2_714_078_584, "capabilities": ["completion"]},
        {"name": "qwen3:1.7b", "size": 1_359_293_444, "capabilities": ["completion"]},
    ]

    assert select_available_fast_model(DEFAULT_FAST_MODEL, tags) == DEFAULT_FAST_MODEL


def test_missing_preferred_model_falls_back_to_installed_local_text_model():
    tags = [
        {"name": "nomic-embed-text:latest", "size": 274_303_158, "capabilities": ["embedding"]},
        {"name": "qwen3:1.7b", "size": 1_359_293_444, "capabilities": ["completion"]},
    ]

    assert select_available_fast_model(DEFAULT_FAST_MODEL, tags) == "qwen3:1.7b"


def test_unrecognized_installed_generation_tag_is_used_before_failing():
    tags = [{"name": "local-model:latest", "size": 1_000_000, "capabilities": ["completion"]}]

    assert select_available_fast_model(DEFAULT_FAST_MODEL, tags) == "local-model:latest"
    assert select_available_fast_model(DEFAULT_FAST_MODEL, []) is None


def test_qwen3_payload_disables_thinking_and_uses_stable_decoding():
    request = InferenceRequest(
        prompt="پاسخ کوتاه فارسی بده",
        model=DEFAULT_FAST_MODEL,
        options={"temperature": 0.8, "enable_thinking": True},
    )

    payload = _build_ollama_payload(
        request,
        DEFAULT_FAST_MODEL,
        "60s",
        stream=False,
    )

    assert payload["think"] is False
    assert payload["options"]["temperature"] == 0.35
    assert payload["options"]["repeat_penalty"] == 1.12
    assert payload["options"]["top_p"] == 0.85


def test_think_blocks_are_removed_including_unclosed_reasoning():
    assert strip_think_blocks("سلام<think>hidden reasoning</think> دنیا") == "سلام دنیا"
    assert strip_think_blocks("پاسخ<think>unfinished reasoning") == "پاسخ"


def test_stream_filter_does_not_leak_split_think_tags_or_reasoning():
    stream_filter = _ThinkBlockStreamFilter()

    assert stream_filter.feed("سلام<thin") == "سلام"
    assert stream_filter.feed("k>hidden</think> دنیا") == " دنیا"
    assert stream_filter.feed("</think>!") == "!"
    assert stream_filter.flush() == ""
