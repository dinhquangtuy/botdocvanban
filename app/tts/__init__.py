"""Gói xử lý chuyển đổi văn bản tiếng Việt sang giọng nói (TTS) và chuẩn hóa Teencode."""

from app.tts.engine import (
    CACHE_DIR,
    HAS_EDGE_TTS,
    MAX_CACHE_FILES,
    _generate_tts_file,
    cleanup_audio_file,
    create_tts_audio,
)
from app.tts.normalizer import (
    MULTI_WORD_TEENCODE,
    SINGLE_WORD_TEENCODE,
    TTS_CHUNK_MAX_CHARS,
    clean_text_for_tts,
    normalize_vietnamese_chat,
    split_text_for_tts,
)

__all__ = [
    "CACHE_DIR",
    "HAS_EDGE_TTS",
    "MAX_CACHE_FILES",
    "MULTI_WORD_TEENCODE",
    "SINGLE_WORD_TEENCODE",
    "TTS_CHUNK_MAX_CHARS",
    "_generate_tts_file",
    "clean_text_for_tts",
    "cleanup_audio_file",
    "create_tts_audio",
    "normalize_vietnamese_chat",
    "split_text_for_tts",
]
