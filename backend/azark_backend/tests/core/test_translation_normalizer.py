from core.llm.translation_normalizer import normalize_instruction_to_english


def test_persian_instruction_translation_stays_clean_and_carries_language_metadata():
    normalized = normalize_instruction_to_english("لطفاً وضعیت سرویس را بررسی کن")

    assert normalized.detected_language == "fa"
    assert normalized.requires_persian_response is True
    assert normalized.english_text.strip()
    assert "[System Directive:" not in normalized.english_text
