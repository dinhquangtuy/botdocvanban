"""Từ điển Teencode tiếng Việt và làm sạch văn bản trước khi đọc TTS."""

import re

from app.config import Config

MULTI_WORD_TEENCODE = [
    ("tr oii", "trời ơi"),
    ("tr oi", "trời ơi"),
    ("troi oi", "trời ơi"),
    ("troi oii", "trời ơi"),
    ("tr ơi", "trời ơi"),
    ("sao z", "sao vậy"),
    ("sao zay", "sao vậy"),
    ("sao zậy", "sao vậy"),
    ("chầm kảm", "trầm cảm"),
    ("người t", "người ta"),
    ("nguoi t", "người ta"),
    ("b sĩ", "bác sĩ"),
]

SINGLE_WORD_TEENCODE = {
    # Phủ định
    "ko": "không",
    "k": "không",
    "khg": "không",
    "kh": "không",
    "hong": "không",
    "hongg": "không",
    "hông": "không",
    "hổng": "không",
    "chx": "chưa",
    "chua": "chưa",
    # Đồng ý, cảm thán, chào hỏi
    "oki": "ô kê",
    "oke": "ô kê",
    "okela": "ô kê",
    "okie": "ô kê",
    "okila": "ô kê",
    "doki": "đô ki",
    "uk": "ừ",
    "uh": "ừ",
    "uhm": "ừm",
    "ukm": "ừm",
    "da": "dạ",
    "dza": "dạ",
    "ha": "hả",
    # Đại từ & xưng hô
    "iu": "yêu",
    "tui": "tôi",
    "toi": "tôi",
    "mk": "mình",
    "mik": "mình",
    "m": "mày",
    "t": "tao",
    "mng": "mọi người",
    "mn": "mọi người",
    "ae": "anh em",
    "ng": "người",
    "ngừi": "người",
    "ck": "chồng",
    "vk": "vợ",
    "ny": "người yêu",
    "cr": "crush",
    # Động từ & trợ từ
    "dc": "được",
    "đc": "được",
    "cx": "cũng",
    "j": "gì",
    "bik": "biết",
    "bít": "biết",
    "bit": "biết",
    "r": "rồi",
    "rùi": "rồi",
    "ròi": "rồi",
    "roii": "rồi",
    "vs": "với",
    "mún": "muốn",
    "z": "vậy",
    "zậy": "vậy",
    "zay": "vậy",
    "thik": "thích",
    "thík": "thích",
    "lun": "luôn",
    "luon": "luôn",
    "dzo": "vào",
    "dzô": "vào",
    "hun": "hôn",
    "chơm": "thơm",
    "thoi": "thôi",
    "thoii": "thôi",
    "h": "giờ",
    "bh": "bây giờ",
    "bjo": "bây giờ",
    "hqua": "hôm qua",
    "hnay": "hôm nay",
    # Thứ ngày
    "t2": "thứ hai",
    "t3": "thứ ba",
    "t4": "thứ tư",
    "t5": "thứ năm",
    "t6": "thứ sáu",
    "t7": "thứ bảy",
    "cn": "chủ nhật",
    # Từ lóng & thông dụng khác
    "ntn": "như thế nào",
    "bth": "bình thường",
    "bthuong": "bình thường",
    "bsi": "bác sĩ",
    "đt": "điện thoại",
    "dt": "điện thoại",
    "stk": "số tài khoản",
    "sn": "sinh nhật",
    "tg": "thời gian",
    "tgian": "thời gian",
    "cty": "công ty",
    "cuti": "dễ thương",
    "cute": "dễ thương",
}


def normalize_vietnamese_chat(text: str) -> str:
    """Chuẩn hóa văn bản chat tiếng Việt và dịch Teencode."""
    if not text:
        return ""

    text = re.sub(r"([a-zA-ZÀ-ỹ])\1{2,}", r"\1", text)
    text = re.sub(r"(?<=\d)\s*k\b", " nghìn", text, flags=re.IGNORECASE)

    for phrase, repl in MULTI_WORD_TEENCODE:
        pattern = r"(?<!\w)" + re.escape(phrase) + r"(?!\w)"
        text = re.sub(pattern, repl, text, flags=re.IGNORECASE)

    def _replace_word(match):
        w = match.group(0)
        w_lower = w.lower()
        if w_lower in SINGLE_WORD_TEENCODE:
            repl = SINGLE_WORD_TEENCODE[w_lower]
            if w.isupper():
                return repl.upper()
            if w[0].isupper():
                return repl.capitalize()
            return repl
        return w

    return re.sub(r"[a-zA-ZÀ-ỹ0-9_]+", _replace_word, text)


def clean_text_for_tts(raw_text: str) -> str:
    """Làm sạch URL, emoji Discord, mention và áp dụng giới hạn ký tự trước khi đọc."""
    if not raw_text:
        return ""

    text = re.sub(r"https?://\S+", "đường liên kết", raw_text)
    text = re.sub(r"<a?:[a-zA-Z0-9_]+:\d+>", "", text)
    text = re.sub(r"<[@#][!&]?\d+>", "", text)

    if Config.ENABLE_TEENCODE_NORMALIZER:
        text = normalize_vietnamese_chat(text)

    text = re.sub(r"\s+", " ", text).strip()
    if not any(c.isalnum() for c in text):
        return ""

    if Config.MAX_MESSAGE_LENGTH > 0 and len(text) > Config.MAX_MESSAGE_LENGTH:
        text = text[: Config.MAX_MESSAGE_LENGTH] + "... và nội dung còn tiếp."

    return text
