"""Bộ tạo giọng đọc Microsoft Edge-TTS / Google gTTS kèm bộ nhớ đệm LRU."""

import asyncio
import hashlib
import html
import os
import time
import uuid
from io import BytesIO

from gtts import gTTS

from app.config import Config, logger
from app.tts.normalizer import clean_text_for_tts

_edge_tts_disabled_until = 0.0
_edge_tts_failure_count = 0

try:
    import certifi

    os.environ["SSL_CERT_FILE"] = certifi.where()
except ImportError:
    pass

try:
    import edge_tts

    HAS_EDGE_TTS = True
except ImportError:
    HAS_EDGE_TTS = False
    logger.info("Chưa phát hiện gói 'edge-tts'. Bot sẽ dùng gTTS. (Chạy 'pip install edge-tts' để bật giọng AI truyền cảm).")

CACHE_DIR = os.path.join(Config.TEMP_DIR, "cache")
os.makedirs(Config.TEMP_DIR, exist_ok=True)
os.makedirs(CACHE_DIR, exist_ok=True)

MAX_CACHE_FILES = 100


def _prune_cache_if_needed():
    """Tự động dọn dẹp các file cache ít được dùng nhất khi vượt quá giới hạn."""
    try:
        files = [
            os.path.join(CACHE_DIR, f)
            for f in os.listdir(CACHE_DIR)
            if f.endswith(".mp3")
        ]
        if len(files) > MAX_CACHE_FILES:
            files.sort(key=lambda x: os.path.getatime(x) if os.path.exists(x) else 0)
            for old_file in files[: len(files) - MAX_CACHE_FILES]:
                try:
                    os.remove(old_file)
                except OSError:
                    pass
    except Exception as e:
        logger.debug(f"Lỗi khi dọn dẹp cache TTS: {e}")


def compute_gtts_timeout(text_length: int) -> float:
    """Tính timeout cho gTTS tỷ lệ theo độ dài văn bản (tối thiểu 15s, tối đa 90s)."""
    return max(15.0, min(90.0, text_length * 0.08))


def compute_edge_timeout(text_length: int) -> float:
    """Tính timeout cho Edge-TTS tỷ lệ theo độ dài văn bản (tối thiểu 8s, tối đa 60s)."""
    return max(8.0, min(60.0, text_length * 0.05))


def _generate_gtts_sync(text: str, lang: str) -> bytes | None:
    """Hàm đồng bộ gọi gTTS (Google Dịch) làm bộ đọc dự phòng."""
    deadline = time.monotonic() + compute_gtts_timeout(len(text))
    try:
        tts = gTTS(text=text, lang=lang, slow=False, timeout=(4.0, 8.0))
        with BytesIO() as audio:
            for chunk in tts.stream():
                if time.monotonic() >= deadline:
                    raise TimeoutError("gTTS không tạo âm thanh kịp thời")
                audio.write(chunk)
            return audio.getvalue()
    except Exception as e:
        logger.error(f"Lỗi khi gọi dịch vụ gTTS: {e}")
        return None


async def _generate_tts_file(text: str, file_path: str) -> bool:
    """Ưu tiên Microsoft Edge-TTS nếu bật và ổn định; tự động dự phòng sang gTTS khi lỗi."""
    global _edge_tts_disabled_until, _edge_tts_failure_count

    if Config.TTS_ENGINE == "edge" and HAS_EDGE_TTS:
        now = time.monotonic()
        if now >= _edge_tts_disabled_until:
            safe_text = html.escape(text)
            try:
                communicate = edge_tts.Communicate(
                    text=safe_text,
                    voice=Config.EDGE_VOICE,
                    rate=Config.EDGE_RATE,
                )
                edge_timeout = compute_edge_timeout(len(text))
                await asyncio.wait_for(communicate.save(file_path), timeout=edge_timeout)
                if os.path.exists(file_path) and os.path.getsize(file_path) > 0:
                    _edge_tts_failure_count = 0
                    return True
            except Exception as e:
                _edge_tts_failure_count += 1
                err_type = type(e).__name__
                err_msg = str(e)

                if _edge_tts_failure_count >= 2:
                    _edge_tts_disabled_until = now + 600
                    logger.warning(
                        f"Edge-TTS gặp sự cố [{err_type}: {err_msg}]. "
                        "Tạm thời chuyển hẳn sang gTTS trong 10 phút để đọc tức thì, không bị trễ."
                    )
                else:
                    logger.warning(f"Edge-TTS phản hồi chậm hoặc lỗi [{err_type}], chuyển ngay sang gTTS...")

    audio = await asyncio.to_thread(_generate_gtts_sync, text, Config.TTS_LANG)
    if not audio:
        return False
    with open(file_path, "wb") as output:
        output.write(audio)
    return True


async def create_tts_audio(text: str, *, already_cleaned: bool = False) -> tuple[str | None, bool]:
    """Chuyển văn bản thành file mp3; trả về (đường_dẫn_file, is_cached)."""
    cleaned = text.strip() if already_cleaned else clean_text_for_tts(text)
    if not cleaned:
        return None, False

    should_cache = len(cleaned) <= 120
    if should_cache:
        voice_id = Config.EDGE_VOICE if (Config.TTS_ENGINE == "edge" and HAS_EDGE_TTS) else "gtts"
        rate_id = Config.EDGE_RATE if (Config.TTS_ENGINE == "edge" and HAS_EDGE_TTS) else "0"
        text_hash = hashlib.md5(f"{voice_id}_{rate_id}_{cleaned.lower()}".encode("utf-8")).hexdigest()[:16]
        cached_path = os.path.join(CACHE_DIR, f"tts_{text_hash}.mp3")

        if os.path.exists(cached_path) and os.path.getsize(cached_path) > 0:
            try:
                os.utime(cached_path, None)
            except OSError:
                pass
            logger.debug(f"Phát âm thanh từ cache: '{cleaned[:30]}'")
            return cached_path, True

        filepath = cached_path
    else:
        filename = f"tts_{uuid.uuid4().hex[:12]}.mp3"
        filepath = os.path.join(Config.TEMP_DIR, filename)

    pending_path = f"{filepath}.{uuid.uuid4().hex}.tmp"
    try:
        success = await _generate_tts_file(cleaned, pending_path)
        if success and os.path.getsize(pending_path) > 0:
            os.replace(pending_path, filepath)
            if should_cache:
                _prune_cache_if_needed()
            return filepath, should_cache
        return None, False
    except Exception as e:
        logger.error(f"Lỗi bất thường trong quá trình tạo âm thanh TTS: {e}")
        return None, False
    finally:
        try:
            os.remove(pending_path)
        except FileNotFoundError:
            pass
        except OSError:
            logger.debug("Không thể dọn file TTS đang tạo.", exc_info=True)


def cleanup_audio_file(file_path: str | None, is_cached: bool = False):
    """Xóa an toàn file âm thanh tạm sau khi phát xong (bỏ qua file cache)."""
    if is_cached:
        return
    if file_path and os.path.exists(file_path):
        try:
            os.remove(file_path)
            logger.debug(f"Đã dọn dẹp file âm thanh tạm: {file_path}")
        except OSError as e:
            logger.warning(f"Không thể xóa file tạm {file_path}: {e}")
