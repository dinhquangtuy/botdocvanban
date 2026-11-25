"""Trích xuất, tìm kiếm, nạp Playlist và gợi ý Autoplay từ YouTube / YouTube Music qua yt-dlp."""

import asyncio
import time
from urllib.parse import parse_qs, urlparse

from app.config import logger

try:
    import yt_dlp

    HAS_YTDL = True
except ImportError:
    HAS_YTDL = False
    logger.info("Chưa phát hiện gói 'yt-dlp'. Tính năng phát nhạc YouTube sẽ cần 'pip install yt-dlp'.")

YTDL_OPTIONS = {
    "format": "bestaudio[ext=webm]/bestaudio[ext=m4a]/bestaudio/best",
    "noplaylist": True,
    "quiet": True,
    "no_warnings": True,
    "default_search": "ytsearch1",
    "source_address": "0.0.0.0",
    "nocheckcertificate": True,
    "ignoreerrors": False,
    "logtostderr": False,
    "skip_download": True,
    "socket_timeout": 10,
    "extractor_retries": 1,
}

YTDL_SEARCH_OPTIONS = {
    "format": "bestaudio[ext=webm]/bestaudio[ext=m4a]/bestaudio/best",
    "extract_flat": True,
    "noplaylist": True,
    "quiet": True,
    "no_warnings": True,
    "source_address": "0.0.0.0",
    "nocheckcertificate": True,
    "ignoreerrors": True,
    "logtostderr": False,
    "skip_download": True,
    "socket_timeout": 10,
    "extractor_retries": 1,
}

YTDL_PLAYLIST_OPTIONS = {
    "format": "bestaudio[ext=webm]/bestaudio[ext=m4a]/bestaudio/best",
    "extract_flat": "in_playlist",
    "noplaylist": False,
    "quiet": True,
    "no_warnings": True,
    "source_address": "0.0.0.0",
    "nocheckcertificate": True,
    "ignoreerrors": True,
    "logtostderr": False,
    "skip_download": True,
    "socket_timeout": 10,
    "extractor_retries": 1,
}

FFMPEG_BASE_BEFORE_OPTIONS = (
    "-rw_timeout 12000000 -reconnect 1 -reconnect_streamed 1 "
    "-reconnect_on_network_error 1 -reconnect_delay_max 5"
)
FFMPEG_MUSIC_OPTIONS = {
    "before_options": FFMPEG_BASE_BEFORE_OPTIONS,
    "options": "-vn -nostats -hide_banner -loglevel fatal",
}


def build_ffmpeg_options(seek_seconds: float = 0.0) -> dict:
    """Tạo tham số FFmpeg có hỗ trợ tua (Seek) tới đúng mốc giây được chọn."""
    if seek_seconds > 0:
        before = f"-ss {seek_seconds:.3f} {FFMPEG_BASE_BEFORE_OPTIONS}"
    else:
        before = FFMPEG_BASE_BEFORE_OPTIONS
    return {
        "before_options": before,
        "options": FFMPEG_MUSIC_OPTIONS["options"],
    }


def format_duration(seconds: int | float | None) -> str:
    """Định dạng số giây sang chuỗi thời gian MM:SS hoặc HH:MM:SS."""
    if not seconds or seconds <= 0:
        return "00:00"
    total = int(seconds)
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def parse_time_to_seconds(time_str: str) -> int | None:
    """Chuyển chuỗi thời gian ('90', '1:30', '01:02:03') thành tổng số giây."""
    raw = time_str.strip()
    if not raw:
        return None
    if raw.isdigit():
        return int(raw)
    parts = raw.split(":")
    try:
        if len(parts) == 2:
            return int(parts[0]) * 60 + int(parts[1])
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    except ValueError:
        return None
    return None


def is_pure_playlist_url(query: str) -> bool:
    """Phân biệt link Playlist thực sự với link bài hát đơn lẻ có kèm Radio Mix (?v=...&list=RD...)."""
    if not query.startswith(("http://", "https://")):
        return False
    try:
        parsed = urlparse(query)
        qs = parse_qs(parsed.query)
        list_id = qs.get("list", [""])[0]
        video_id = qs.get("v", [""])[0]
        if not list_id:
            return False
        if "playlist" in parsed.path:
            return True
        if video_id and list_id.startswith("RD"):
            return False
        return True
    except Exception:
        return "list=" in query and "playlist" in query


def _pick_best_thumbnail(entry: dict) -> str:
    thumb = entry.get("thumbnail")
    if thumb:
        return thumb
    thumbs = entry.get("thumbnails")
    if isinstance(thumbs, list) and thumbs:
        for t in reversed(thumbs):
            if isinstance(t, dict) and t.get("url"):
                return t["url"]
    vid = entry.get("id")
    if vid:
        return f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
    return ""


def _extract_youtube_sync(query: str) -> dict | None:
    if not HAS_YTDL:
        return None
    try:
        search_query = query if query.startswith(("http://", "https://")) else f"ytsearch1:{query}"
        with yt_dlp.YoutubeDL(YTDL_OPTIONS) as ydl:
            data = ydl.extract_info(search_query, download=False)
            if not data:
                return None

            if "entries" in data:
                entries = [e for e in data["entries"] if e]
                if not entries:
                    return None
                entry = entries[0]
            else:
                entry = data

            vid = entry.get("id", "")
            webpage_url = entry.get("webpage_url") or (
                f"https://www.youtube.com/watch?v={vid}" if vid else query
            )

            return {
                "id": vid,
                "title": entry.get("title", "Không rõ tiêu đề"),
                "uploader": (
                    entry.get("artist")
                    or entry.get("creator")
                    or entry.get("uploader")
                    or entry.get("channel")
                    or "YouTube Music"
                ),
                "stream_url": entry.get("url"),
                "webpage_url": webpage_url,
                "duration": int(entry.get("duration") or 0),
                "thumbnail": _pick_best_thumbnail(entry),
                "fetched_at": time.time(),
            }
    except Exception as e:
        logger.error(f"Lỗi trích xuất YouTube: {e}")
        return None


def _search_youtube_sync(query: str, max_results: int = 5) -> list[dict]:
    if not HAS_YTDL:
        return []
    try:
        with yt_dlp.YoutubeDL(YTDL_SEARCH_OPTIONS) as ydl:
            data = ydl.extract_info(f"ytsearch{max_results}:{query}", download=False)
            if not data or "entries" not in data:
                return []

            results = []
            for entry in data["entries"]:
                if not entry:
                    continue
                vid = entry.get("id", "")
                url = entry.get("url") or entry.get("webpage_url") or (
                    f"https://www.youtube.com/watch?v={vid}" if vid else ""
                )
                if url and not url.startswith("http"):
                    url = f"https://www.youtube.com/watch?v={url}"

                results.append(
                    {
                        "id": vid,
                        "title": entry.get("title", "Không rõ tiêu đề"),
                        "uploader": entry.get("uploader") or entry.get("channel") or "YouTube",
                        "stream_url": None,
                        "webpage_url": url,
                        "duration": int(entry.get("duration") or 0),
                        "thumbnail": _pick_best_thumbnail(entry),
                        "fetched_at": 0,
                    }
                )
            return results
    except Exception as e:
        logger.error(f"Lỗi tìm kiếm danh sách YouTube: {e}")
        return []


def _extract_playlist_sync(query: str, max_items: int = 30) -> tuple[str, list[dict]]:
    if not HAS_YTDL:
        return "", []
    try:
        opts = dict(YTDL_PLAYLIST_OPTIONS)
        opts["playlist_items"] = f"1-{max_items}"
        with yt_dlp.YoutubeDL(opts) as ydl:
            data = ydl.extract_info(query, download=False)
            if not data:
                return "", []

            playlist_title = data.get("title", "Playlist YouTube")
            entries = data.get("entries", [])
            songs = []
            for entry in entries:
                if not entry:
                    continue
                vid = entry.get("id", "")
                song_url = entry.get("url") or entry.get("webpage_url")
                if song_url and not song_url.startswith("http"):
                    song_url = f"https://www.youtube.com/watch?v={vid or song_url}"

                songs.append(
                    {
                        "id": vid,
                        "title": entry.get("title", "Không rõ tiêu đề"),
                        "uploader": entry.get("uploader") or entry.get("channel") or "YouTube Music",
                        "stream_url": None,
                        "webpage_url": song_url,
                        "duration": int(entry.get("duration") or 0),
                        "thumbnail": _pick_best_thumbnail(entry),
                        "fetched_at": 0,
                    }
                )
            return playlist_title, songs
    except Exception as e:
        logger.error(f"Lỗi trích xuất Playlist: {e}")
        return "", []


def _extract_related_sync(current_song: dict, history_ids: set[str]) -> dict | None:
    if not HAS_YTDL or not current_song:
        return None

    vid = current_song.get("id", "")
    title = current_song.get("title", "")
    uploader = current_song.get("uploader", "")

    if vid:
        mix_url = f"https://www.youtube.com/watch?v={vid}&list=RD{vid}"
        try:
            opts = dict(YTDL_PLAYLIST_OPTIONS)
            opts["playlist_items"] = "1-12"
            with yt_dlp.YoutubeDL(opts) as ydl:
                data = ydl.extract_info(mix_url, download=False)
                if data and "entries" in data:
                    for entry in data["entries"]:
                        if not entry:
                            continue
                        cand_id = entry.get("id", "")
                        if cand_id and cand_id != vid and cand_id not in history_ids:
                            cand_url = f"https://www.youtube.com/watch?v={cand_id}"
                            full_info = _extract_youtube_sync(cand_url)
                            if full_info and full_info.get("stream_url"):
                                return full_info
        except Exception as e:
            logger.debug(f"Không lấy được Radio Mix cho {vid}, chuyển sang tìm kiếm liên quan: {e}")

    search_q = f"{uploader} {title} official audio" if uploader and uploader != "YouTube Music" else f"{title} nhạc liên quan"
    candidates = _search_youtube_sync(search_q, max_results=6)
    for cand in candidates:
        cand_id = cand.get("id", "")
        if cand_id and cand_id != vid and cand_id not in history_ids:
            full_info = _extract_youtube_sync(cand["webpage_url"])
            if full_info and full_info.get("stream_url"):
                return full_info

    return None


async def extract_youtube_info(query: str) -> dict | None:
    return await asyncio.to_thread(_extract_youtube_sync, query)


async def search_youtube_videos(query: str, max_results: int = 5) -> list[dict]:
    return await asyncio.to_thread(_search_youtube_sync, query, max_results)


async def extract_youtube_playlist(query: str, max_items: int = 30) -> tuple[str, list[dict]]:
    return await asyncio.to_thread(_extract_playlist_sync, query, max_items)


async def extract_related_song(current_song: dict, history_ids: set[str]) -> dict | None:
    return await asyncio.to_thread(_extract_related_sync, current_song, set(history_ids))
