"""Điều phối phiên âm thanh (TTS + Voice 24/7 + Nhạc) cho từng máy chủ Discord."""

import asyncio
import time
from datetime import datetime

import discord

from app.config import Config, logger
from app.music.audio import SmartMusicAudioSource
from app.music.player import MusicPlayerMixin
from app.responder import ensure_responder, resolve_member_voice_channel
from app.tts import TTS_CHUNK_MAX_CHARS, cleanup_audio_file, create_tts_audio, split_text_for_tts
from app.voice.connection import GuildVoiceConnection, has_human_listeners, safe_ping_ms

TTS_QUEUE_SIZE = 20
TTS_MAX_AGE = 45.0


class GuildVoiceSession(MusicPlayerMixin):
    """Quản lý trạng thái Voice 24/7, hàng đợi TTS và trình phát nhạc cho từng Server."""

    def __init__(self, guild: discord.Guild, gateway_ready: asyncio.Event):
        self.guild = guild
        self.connection = GuildVoiceConnection(guild, gateway_ready)
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=TTS_QUEUE_SIZE)
        self.worker_task: asyncio.Task | None = None
        self._monitor_task: asyncio.Task | None = None
        self._monitor_wakeup = asyncio.Event()
        self.last_active_time = time.monotonic()
        self._tts_busy = False
        self._held_music_source: SmartMusicAudioSource | None = None
        self._is_closing = False
        self._init_music_state()

    async def enqueue_message(self, text: str, author):
        """Giữ các tin nhắn gần nhất khi hàng đợi TTS đầy."""
        if self._is_closing:
            return
        now = time.monotonic()
        if self.queue.full():
            self.queue.get_nowait()
            self.queue.task_done()
        self.queue.put_nowait((text, author, now))
        self.last_active_time = now

        if self.worker_task is None or self.worker_task.done():
            self.worker_task = asyncio.create_task(self._playback_worker())

    def _music_voice_channel(self) -> discord.VoiceChannel | discord.StageChannel | None:
        if not self.is_playing_music or self._stop_music_requested:
            return None
        vc = self.connection.connected_client()
        if vc is not None:
            return vc.channel
        return self.connection.requested_channel

    def _is_tts_eligible(self, target) -> bool:
        if not isinstance(target, (discord.VoiceChannel, discord.StageChannel)):
            return False
        if self.is_playing_music and not self._stop_music_requested:
            if not self.is_music_paused and not self.tts_while_music:
                return False
            music_ch = self._music_voice_channel()
            if music_ch is not None and target.id != music_ch.id:
                return False
        return True

    def _acquire_tts_hold(self, vc: discord.VoiceClient) -> SmartMusicAudioSource | None:
        music = self.smart_source
        if music is not None and getattr(vc, "source", None) is music and music.begin_tts_hold():
            if self._held_music_source is not None and self._held_music_source is not music:
                self._held_music_source.end_tts_hold()
            self._held_music_source = music
            return music
        return None

    def _release_tts_hold(self) -> None:
        if self._held_music_source is not None:
            self._held_music_source.end_tts_hold()
            self._held_music_source = None
        vc = self.connection.connected_client() or self.guild.voice_client
        if (
            self.is_playing_music
            and self.is_music_paused
            and vc is not None
            and getattr(vc, "source", None) is self.smart_source
            and not vc.is_paused()
        ):
            vc.pause()

    async def _playback_worker(self):
        while not self._is_closing:
            first_item = await self.queue.get()
            self._tts_busy = True
            self._tts_idle.clear()
            try:
                await self._drain_tts_burst(first_item)
            except Exception:
                logger.exception("[%s] Lỗi khi đọc tin nhắn.", self.guild.name)
            finally:
                self._release_tts_hold()
                self._tts_busy = False
                self._tts_idle.set()

    async def _drain_tts_burst(self, first_item: tuple) -> None:
        """Đọc liền mạch toàn bộ tin nhắn đang chờ trước khi nhả cổng giữ nhạc."""
        item = first_item
        while True:
            try:
                if not self._is_closing:
                    text, author, created_at = item
                    await self._read_chat_message(text, author, created_at)
            except Exception:
                logger.exception("[%s] Lỗi khi đọc tin nhắn.", self.guild.name)
            finally:
                self.queue.task_done()

            if self._is_closing:
                return
            try:
                item = self.queue.get_nowait()
            except asyncio.QueueEmpty:
                return

    async def _read_chat_message(self, text: str, author, created_at: float) -> None:
        if time.monotonic() - created_at >= TTS_MAX_AGE:
            return

        target = resolve_member_voice_channel(self.guild, author)
        if target is None and not Config.REQUIRE_USER_IN_VOICE:
            target = self._configured_voice_channel()
        if not self._is_tts_eligible(target):
            return

        remaining_age = TTS_MAX_AGE - (time.monotonic() - created_at)
        if remaining_age <= 0:
            return
        vc = await self.connection.ensure(target, wait_recovery=min(5.0, remaining_age))
        if vc is None or time.monotonic() - created_at >= TTS_MAX_AGE or not self._is_tts_eligible(target):
            return

        chunks = split_text_for_tts(text, max_chars=TTS_CHUNK_MAX_CHARS)
        if not chunks:
            return

        audio_path: str | None = None
        is_cached = False
        next_task: asyncio.Task | None = None
        try:
            audio_path, is_cached = await create_tts_audio(chunks[0], already_cleaned=True)
            for index, chunk in enumerate(chunks):
                if self._is_closing or not self._is_tts_eligible(target):
                    break

                if not audio_path:
                    if index + 1 < len(chunks):
                        audio_path, is_cached = await create_tts_audio(chunks[index + 1], already_cleaned=True)
                    continue

                vc = self.connection.connected_client()
                if vc is None or vc.channel.id != target.id:
                    music_ch = self._music_voice_channel()
                    if music_ch is not None and music_ch.id != target.id:
                        break
                    vc = await self.connection.ensure(target, wait_recovery=5.0)
                if vc is None or vc.channel.id != target.id or not self._is_tts_eligible(target):
                    break

                if index + 1 < len(chunks):
                    next_task = asyncio.create_task(
                        create_tts_audio(chunks[index + 1], already_cleaned=True)
                    )
                try:
                    self._acquire_tts_hold(vc)
                    await self._play_tts_audio(vc, audio_path, timeout=max(30.0, len(chunk) * 0.5))
                    self.last_active_time = time.monotonic()
                finally:
                    cleanup_audio_file(audio_path, is_cached)
                    audio_path = None
                    is_cached = False

                if next_task is not None:
                    if self._is_closing or not self._is_tts_eligible(target):
                        break
                    audio_path, is_cached = await next_task
                    next_task = None
        finally:
            if not self._tts_busy:
                self._release_tts_hold()
            if audio_path:
                cleanup_audio_file(audio_path, is_cached)
            if next_task is not None:
                if not next_task.done():
                    next_task.cancel()
                    await asyncio.gather(next_task, return_exceptions=True)
                if next_task.done() and not next_task.cancelled() and next_task.exception() is None:
                    prefetched_path, prefetched_cached = next_task.result()
                    cleanup_audio_file(prefetched_path, prefetched_cached)

    async def _play_tts_audio(self, vc: discord.VoiceClient, audio_path: str, timeout: float):
        loop = asyncio.get_running_loop()
        finished = asyncio.Event()

        def on_finished(error=None):
            if error:
                logger.warning("[%s] Lỗi FFmpeg TTS: %s", self.guild.name, error)
            if not loop.is_closed():
                loop.call_soon_threadsafe(finished.set)

        ffmpeg_options = "-vn -nostats -loglevel error -threads 1"
        audio = discord.FFmpegPCMAudio(audio_path, options=ffmpeg_options)
        music = self.smart_source
        if music is not None and getattr(vc, "source", None) is music:
            injected = await music.inject_tts_stream(audio, on_finished)
            if injected:
                try:
                    if vc.is_paused():
                        vc.resume()
                    await asyncio.wait_for(finished.wait(), timeout=timeout)
                except asyncio.TimeoutError:
                    logger.warning("[%s] Hết thời gian phát TTS chèn vào nhạc.", self.guild.name)
                finally:
                    await music.remove_tts_stream(audio)
                return
            if getattr(vc, "source", None) is music and (vc.is_playing() or vc.is_paused()):
                vc.stop()
            audio = discord.FFmpegPCMAudio(audio_path, options=ffmpeg_options)

        try:
            vc.play(audio, after=on_finished)
        except Exception:
            await asyncio.to_thread(audio.cleanup)
            raise

        try:
            await asyncio.wait_for(finished.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning("[%s] Hết thời gian phát TTS.", self.guild.name)
        finally:
            if not finished.is_set() and getattr(vc, "source", None) is audio:
                vc.stop()

    def build_voice_status_report(
        self,
        gateway_latency: float | None = None,
        *,
        gateway_dns_failure: str | None = None,
    ) -> str:
        """Tổng hợp bảng chẩn đoán trạng thái treo 24/7, ping và nguyên nhân ngắt gần nhất."""
        diag = self.connection.diagnostics()
        g_cfg = Config.get_guild_config(self.guild.id)
        standby_id = g_cfg.get("voice_channel_id", 0)
        standby_str = f"<#{standby_id}>" if standby_id else "*Chưa đặt*"
        stay_247_str = f"BẬT ({standby_str})" if Config.STAY_IN_VOICE_247 else f"TẮT ({standby_str})"

        cur_cid = diag["current_channel_id"]
        cur_name = diag["current_channel_name"]
        room_ref = f"<#{cur_cid}> (`{cur_name}`)" if cur_cid else (f"`{cur_name}`" if cur_name else "Không có")
        if diag["connected"]:
            state_str = f"🟢 Đang kết nối tại {room_ref}"
        elif diag["recovering"]:
            state_str = f"🟡 Đang khôi phục ngầm tại {room_ref}"
        else:
            state_str = "🔴 Chưa kết nối Voice"

        gw_ms = safe_ping_ms(gateway_latency)
        gw_str = f"{gw_ms}ms" if gw_ms is not None else "N/A"
        vc_ms = diag["voice_ping_ms"]
        vc_str = f"{vc_ms}ms" if vc_ms is not None else "N/A"
        dave_str = "Đang bật" if diag["dave_active"] else ("Chờ người vào phòng / Tắt" if diag["connected"] else "N/A")

        last_at = diag["last_disconnect_at"]
        last_reason = diag["last_disconnect_reason"]
        if last_at and last_reason:
            last_drop_str = f"`{last_at}` — {last_reason}"
        else:
            last_drop_str = "Chưa ghi nhận lần ngắt nào từ khi bật bot"

        report = (
            f"🩺 **CHẨN ĐOÁN KẾT NỐI VOICE 24/7 — `{self.guild.name}`**\n"
            f"• **Trạng thái hiện tại:** {state_str}\n"
            f"• **Chế độ treo 24/7:** {stay_247_str}\n"
            f"• **Độ trễ mạng:** Gateway `{gw_str}` • Voice WS `{vc_str}` • DAVE E2EE: `{dave_str}`\n"
            f"• **Tự phục hồi *(từ khi bật bot)*:** `{diag['resume_count']}` lần RESUME ngầm • `{diag['reconnect_count']}` lần nối lại phiên mới\n"
            f"• **Lần ngắt gần nhất:** {last_drop_str}"
        )
        if gateway_dns_failure:
            report += f"\n• **Lỗi DNS Main Gateway gần nhất:** {gateway_dns_failure}"
        return report

    async def show_voice_status(
        self,
        target,
        gateway_latency: float | None = None,
        *,
        gateway_dns_failure: str | None = None,
    ) -> None:
        responder = ensure_responder(target)
        await responder.reply(
            self.build_voice_status_report(
                gateway_latency=gateway_latency,
                gateway_dns_failure=gateway_dns_failure,
            )
        )

    def _configured_voice_channel(self):
        channel_id = Config.get_guild_config(self.guild.id)["voice_channel_id"]
        channel = self.guild.get_channel(channel_id) if channel_id else None
        if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
            return channel
        return None

    def wake_voice_monitor(self):
        if self._is_closing:
            return
        if self._monitor_task is None or self._monitor_task.done():
            self._monitor_task = asyncio.create_task(self._monitor_voice())
        self._monitor_wakeup.set()

    async def _monitor_voice(self):
        while not self._is_closing:
            self._monitor_wakeup.clear()
            try:
                standby = self._configured_voice_channel() if Config.STAY_IN_VOICE_247 else None
                await self.connection.maintain(standby, self._voice_is_busy, self._should_disconnect)
            except Exception:
                logger.exception("[%s] Lỗi theo dõi kết nối Voice.", self.guild.name)
            try:
                await asyncio.wait_for(self._monitor_wakeup.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                pass

    def _voice_is_busy(self) -> bool:
        return (
            self._is_closing
            or (self.music_task is not None and not self.music_task.done())
            or self._tts_busy
            or not self.queue.empty()
        )

    def _should_disconnect(self, vc: discord.VoiceClient) -> bool:
        if Config.STAY_IN_VOICE_247 or Config.AUTO_DISCONNECT_SECONDS <= 0:
            return False

        return (
            not has_human_listeners(vc.channel)
            or time.monotonic() - self.last_active_time >= Config.AUTO_DISCONNECT_SECONDS
        )

    async def close(self):
        self._is_closing = True
        self.stop_music_playback(force=True)
        tasks = (
            self._monitor_task,
            self.worker_task,
            self.music_task,
            self.ui_updater_task,
            self.prefetch_task,
            self._pending_seek_task,
        )
        pending = [task for task in tasks if task is not None]
        for task in pending:
            if not task.done() and not task.cancelling():
                task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        await self.connection.close()


class VoiceManager:
    """Quản lý tập trung các GuildVoiceSession trên toàn bộ máy chủ bot tham gia."""

    def __init__(self, bot: discord.Client):
        self.bot = bot
        self.sessions: dict[int, GuildVoiceSession] = {}
        self._gateway_ready = asyncio.Event()
        self._closing = False
        self._last_gateway_dns_failure: str | None = None

    def get_session(self, guild: discord.Guild) -> GuildVoiceSession:
        session = self.sessions.get(guild.id)
        if session is None:
            session = self.sessions[guild.id] = GuildVoiceSession(guild, self._gateway_ready)
        else:
            session.guild = guild
            session.connection.bind_guild(guild)
        return session

    async def handle_message(self, message: discord.Message, text: str):
        if self._closing:
            return
        session = self.get_session(message.guild)
        await session.enqueue_message(text, message.author)

    async def show_voice_status(self, target) -> None:
        responder = ensure_responder(target)
        session = self.get_session(responder.guild)
        await session.show_voice_status(
            responder,
            gateway_latency=getattr(self.bot, "latency", None),
            gateway_dns_failure=self._last_gateway_dns_failure,
        )

    def gateway_ready(self):
        if self._closing:
            return
        self._gateway_ready.set()
        for guild in self.bot.guilds:
            self.wake_voice_monitor(guild)

    def gateway_disconnected(self):
        if self._gateway_ready.is_set():
            logger.warning(
                "Discord Main Gateway mất kết nối (mạng chập chờn hoặc Discord yêu cầu kết nối lại). Đang chờ khôi phục..."
            )
        self._gateway_ready.clear()

    def record_gateway_dns_failure(self, error_name: str) -> None:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._last_gateway_dns_failure = f"`{timestamp}` — Không phân giải được tên máy chủ Discord (`{error_name}`)"

    def wake_voice_monitor(self, guild: discord.Guild):
        if not self._closing:
            self.get_session(guild).wake_voice_monitor()

    async def remove_guild(self, guild: discord.Guild):
        session = self.sessions.pop(guild.id, None)
        if session is not None:
            await session.close()

    async def shutdown_all(self):
        self._closing = True
        self._gateway_ready.clear()
        sessions = tuple(self.sessions.values())
        self.sessions.clear()
        await asyncio.gather(*(session.close() for session in sessions))
