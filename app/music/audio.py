"""Bộ đệm PCM stereo và bộ trộn chuyển mạch không gián đoạn giữa Nhạc và TTS."""

import asyncio
import audioop
import subprocess
import sys
import threading
import time
from array import array
from collections import deque

import discord

from app.config import logger

# Mỗi khung Discord là 20 ms, stereo 48 kHz, PCM 16-bit.
PCM_FRAME_BYTES = 3840
PCM_SILENCE = bytes(PCM_FRAME_BYTES)
BUFFER_FRAMES = 40
START_FRAMES = 15
MAX_PCM_PEAK = 29_200


class BufferedMusicSource(discord.AudioSource):
    """Đọc FFmpeg riêng để luồng phát Discord có thể lấy khung đúng nhịp."""

    def __init__(self, original: discord.FFmpegPCMAudio, volume: float):
        self.original = original
        self.volume = volume
        self.buffering = True
        self._gain = 0.0
        self._frames: deque[bytes] = deque()
        self._condition = threading.Condition()
        self._closed = False
        self._finished = False
        self._current_error: Exception | None = None
        self._process = getattr(original, "_process", None)
        try:
            threading.Thread(target=self._fill_buffer, name="Music PCM buffer", daemon=True).start()
        except RuntimeError:
            original.cleanup()
            raise

    def _fill_buffer(self):
        error = None
        try:
            while True:
                with self._condition:
                    self._condition.wait_for(lambda: self._closed or len(self._frames) < BUFFER_FRAMES)
                    if self._closed:
                        break
                data = self.original.read()
                if not data:
                    error = getattr(self.original, "_current_error", None)
                    break
                with self._condition:
                    if self._closed:
                        break
                    self._frames.append(data)
                    self._condition.notify_all()
        except Exception as exc:
            error = exc
        finally:
            with self._condition:
                self._current_error = error
                self._finished = True
                self._condition.notify_all()
            try:
                self.original.cleanup()
            except Exception:
                logger.debug("Không dọn được FFmpeg sau khi đóng bộ đệm.", exc_info=True)

    def reset_fade(self) -> None:
        """Đặt lại hệ số khuếch đại về 0 để nhạc tăng âm lượng mượt khi tiếp tục."""
        with self._condition:
            self._gain = 0.0

    def wait_until_ready(self, timeout: float) -> bool:
        """Chờ luồng mới có dữ liệu trước khi chuyển sang vị trí tua."""
        with self._condition:
            self._condition.wait_for(
                lambda: self._closed or self._finished or len(self._frames) >= START_FRAMES,
                timeout=timeout,
            )
            return not self._closed and self._current_error is None and bool(self._frames) and (
                self._finished or len(self._frames) >= START_FRAMES
            )

    def read(self) -> bytes:
        with self._condition:
            if self._closed or (self._finished and not self._frames):
                return b""
            if not self._frames:
                self.buffering = True
                self._gain = 0.0
            if self.buffering and not self._finished and len(self._frames) < START_FRAMES:
                return PCM_SILENCE

            self.buffering = False
            data = self._frames.popleft()
            self._condition.notify_all()
        return self._apply_gain(data)

    def _apply_gain(self, frame: bytes) -> bytes:
        peak = audioop.max(frame, 2)
        with self._condition:
            volume = self.volume
            safe_gain = (MAX_PCM_PEAK - 1) / peak if peak else volume
            start_gain = min(self._gain, safe_gain)
            target = min(volume, safe_gain)
            if abs(target - start_gain) < 0.005:
                self._gain = target
                end_gain = target
                ramping = False
            else:
                end_gain = start_gain + (target - start_gain) * 0.55
                self._gain = end_gain
                ramping = True

        if not ramping:
            return audioop.mul(frame, 2, end_gain)

        samples = array("h", frame)
        if sys.byteorder != "little":
            samples.byteswap()
        step = (end_gain - start_gain) / (len(samples) // 2)
        gain = start_gain
        for index in range(0, len(samples), 2):
            samples[index] = int(samples[index] * gain)
            samples[index + 1] = int(samples[index + 1] * gain)
            gain += step
        if sys.byteorder != "little":
            samples.byteswap()
        return samples.tobytes()

    def cleanup(self):
        with self._condition:
            if self._closed:
                return
            self._closed = True
            self._frames.clear()
            self._condition.notify_all()

        if isinstance(self._process, subprocess.Popen) and self._process.poll() is None:
            try:
                self._process.kill()
            except OSError:
                logger.debug("Không kết thúc được tiến trình FFmpeg.", exc_info=True)


class SmartMusicAudioSource(discord.AudioSource):
    """Chuyển giữa nhạc và TTS trên luồng phát âm thanh của Discord."""

    def __init__(
        self,
        volume_source: BufferedMusicSource,
        start_seconds: float = 0.0,
        *,
        song: dict | None = None,
        on_advance=None,
    ):
        self._lock = threading.Lock()
        self._music_source: BufferedMusicSource | None = volume_source
        self._tts_source: discord.AudioSource | None = None
        self._tts_done_callback = None
        self._reading: discord.AudioSource | None = None
        self._retired = None
        self._closed = False
        self._ended = False
        self._music_paused = False
        self._tts_holding = False
        self._tts_hold_started_at: float | None = None
        self._had_tts_interrupt = False
        self._music_stopped = False
        self._frames_played = int(start_seconds * 50)
        self.active_song = song
        self._on_advance = on_advance
        self._next: tuple[dict, BufferedMusicSource] | None = None
        self._current_error: Exception | None = None
        self.last_frame_at = time.monotonic()

    @property
    def current_seconds(self) -> float:
        return self._frames_played * 0.02

    @property
    def music_paused(self) -> bool:
        with self._lock:
            return self._music_paused

    @property
    def is_tts_active(self) -> bool:
        with self._lock:
            return self._tts_source is not None or self._tts_holding

    @property
    def had_tts_interrupt(self) -> bool:
        with self._lock:
            return self._had_tts_interrupt

    def set_music_paused(self, paused: bool) -> None:
        """Tạm dừng hoặc tiếp tục chỉ riêng luồng nhạc mà không chặn TTS."""
        music_source = None
        with self._lock:
            was_paused = self._music_paused
            self._music_paused = bool(paused)
            if (
                was_paused
                and not self._music_paused
                and not self._closed
                and not self._ended
                and not self._music_stopped
            ):
                music_source = self._music_source
                self.last_frame_at = time.monotonic()
        if music_source is not None:
            reset_fade = getattr(music_source, "reset_fade", None)
            if callable(reset_fade):
                reset_fade()

    def begin_tts_hold(self) -> bool:
        """Giữ nhạc ở trạng thái im lặng trong lúc chuẩn bị và đọc chuỗi TTS."""
        next_source = None
        with self._lock:
            if self._closed or self._ended or (self._music_stopped and not self._tts_holding):
                return False
            if not self._tts_holding:
                self._tts_holding = True
                self._tts_hold_started_at = time.monotonic()
            self._had_tts_interrupt = True
            if self._next is not None:
                _, next_source = self._next
                self._next = None
        if next_source is not None:
            self._dispose((next_source, None))
        return True

    def end_tts_hold(self) -> float:
        """Nhả cổng giữ TTS để nhạc fade-in trở lại, trả về số giây đã giữ."""
        held = 0.0
        music_source = None
        with self._lock:
            was_holding = self._tts_holding
            if was_holding and self._tts_hold_started_at is not None:
                held = max(0.0, time.monotonic() - self._tts_hold_started_at)
            self._tts_holding = False
            self._tts_hold_started_at = None
            if was_holding and not self._music_stopped and not self._closed and not self._ended:
                music_source = self._music_source
        if music_source is not None:
            reset_fade = getattr(music_source, "reset_fade", None)
            if callable(reset_fade):
                reset_fade()
        return held

    def stop_music_only(self) -> bool:
        """Dừng và thu hồi nguồn nhạc nhưng giữ TTS đang phát nếu có."""
        next_source = None
        with self._lock:
            self._music_stopped = True
            retired = self._retire_locked(self._music_source)
            self._music_source = None
            if self._next is not None:
                _, next_source = self._next
                self._next = None
            tts_active = self._tts_source is not None or self._tts_holding
        self._dispose(retired)
        if next_source is not None:
            self._dispose((next_source, None))
        return tts_active

    def set_volume(self, volume: float):
        with self._lock:
            if self._music_source is not None:
                self._music_source.volume = volume
            if self._next is not None:
                self._next[1].volume = volume

    def stage_next(self, previous: dict, song: dict, source: BufferedMusicSource) -> bool:
        with self._lock:
            if (
                self._closed
                or self._ended
                or self._music_stopped
                or self._music_paused
                or self._tts_holding
                or self._tts_source is not None
                or self._next is not None
                or self.active_song is not previous
            ):
                return False
            self._next = song, source
            return True

    def discard_next(self, song: dict | None = None):
        with self._lock:
            if self._next is None or (song is not None and self._next[0] is not song):
                return
            _, source = self._next
            self._next = None
        source.cleanup()

    def _retire_locked(self, source, callback=None):
        if source is None:
            return None
        if source is self._reading:
            self._retired = (source, callback)
            return None
        return source, callback

    @staticmethod
    def _dispose(retired):
        if retired is None:
            return
        source, callback = retired
        try:
            source.cleanup()
        except Exception:
            logger.debug("Không dọn được nguồn âm thanh.", exc_info=True)
        finally:
            if callback is not None:
                callback()

    async def replace_music_stream(
        self,
        new_source: BufferedMusicSource,
        seek_seconds: float,
        *,
        previous_song: dict | None = None,
    ) -> bool:
        with self._lock:
            replaced = not self._closed and not self._ended and not self._music_stopped and self.active_song is previous_song
            if replaced:
                retired = self._retire_locked(self._music_source)
                self._music_source = new_source
                self._frames_played = int(seek_seconds * 50)
                self.last_frame_at = time.monotonic()
            else:
                retired = (new_source, None)
        if retired is not None:
            await asyncio.to_thread(self._dispose, retired)
        return replaced

    async def inject_tts_stream(self, tts_source: discord.AudioSource, done_callback) -> bool:
        with self._lock:
            injected = (
                not self._closed
                and not self._ended
                and (not self._music_stopped or self._tts_holding or self._tts_source is not None)
            )
            if injected:
                retired = self._retire_locked(self._tts_source, self._tts_done_callback)
                self._tts_source = tts_source
                self._tts_done_callback = done_callback
                self._had_tts_interrupt = True
            else:
                retired = (tts_source, None)
        if retired is not None:
            await asyncio.to_thread(self._dispose, retired)
        return injected

    async def remove_tts_stream(self, source: discord.AudioSource):
        with self._lock:
            if source is not self._tts_source:
                return
            retired = self._retire_locked(source, self._tts_done_callback)
            self._tts_source = None
            self._tts_done_callback = None
        if retired is not None:
            await asyncio.to_thread(self._dispose, retired)

    def read(self) -> bytes:
        while True:
            advanced = False
            with self._lock:
                if self._closed or self._ended:
                    return b""
                tts_source = self._tts_source
                if tts_source is not None:
                    source = tts_source
                elif self._tts_holding:
                    self.last_frame_at = time.monotonic()
                    return PCM_SILENCE
                elif self._music_stopped:
                    self._ended = True
                    return b""
                elif self._music_paused:
                    self.last_frame_at = time.monotonic()
                    return PCM_SILENCE
                else:
                    source = self._music_source
                    if source is None:
                        self._ended = True
                        return b""
                self._reading = source

            error = None
            try:
                data = source.read()
            except Exception as exc:
                data = b""
                error = exc

            with self._lock:
                self._reading = None
                retired, self._retired = self._retired, None
                if retired is None:
                    if data:
                        if tts_source is not None or not getattr(source, "buffering", False):
                            self.last_frame_at = time.monotonic()
                            if tts_source is None:
                                self._frames_played += 1
                        return data
                    if tts_source is None:
                        pcm_source = getattr(source, "original", None)
                        self._current_error = (
                            error
                            or getattr(source, "_current_error", None)
                            or getattr(pcm_source, "_current_error", None)
                        )
                        if self._tts_holding or self._tts_source is not None:
                            self._music_source = None
                            self._music_stopped = True
                            retired = (source, None)
                        elif self._current_error is not None or self._next is None:
                            self._ended = True
                            return b""
                        else:
                            self.active_song, self._music_source = self._next
                            self._next = None
                            self._frames_played = 0
                            self._had_tts_interrupt = False
                            self.last_frame_at = time.monotonic()
                            retired = (source, None)
                            advanced = True
                    else:
                        retired = (source, self._tts_done_callback)
                        self._tts_source = None
                        self._tts_done_callback = None

            if advanced and self._on_advance is not None:
                self._on_advance(self)
            if error is not None and tts_source is not None:
                logger.warning("Lỗi khi đọc âm thanh TTS: %s", error)
            self._dispose(retired)

    def is_opus(self) -> bool:
        return False

    def cleanup(self):
        with self._lock:
            self._closed = True
            self._tts_holding = False
            self._tts_hold_started_at = None
            tts = self._retire_locked(self._tts_source, self._tts_done_callback)
            music = self._retire_locked(self._music_source)
            self._tts_source = None
            self._tts_done_callback = None
            self._music_source = None
        self._dispose(tts)
        self._dispose(music)
        self.discard_next()
