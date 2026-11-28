"""Điều phối phiên âm thanh (TTS + Voice 24/7 + Nhạc) cho từng máy chủ Discord."""

import asyncio
import time
from datetime import datetime

import discord

from app.config import Config, logger
from app.music.player import MusicPlayerMixin
from app.responder import ensure_responder, resolve_member_voice_channel
from app.tts import cleanup_audio_file, create_tts_audio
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

    async def _playback_worker(self):
        while not self._is_closing:
            text, author, created_at = await self.queue.get()
            self._tts_busy = True
            try:
                await self._read_chat_message(text, author, created_at)
            except Exception:
                logger.exception("[%s] Lỗi khi đọc tin nhắn.", self.guild.name)
            finally:
                self._tts_busy = False
                self.queue.task_done()

    async def _read_chat_message(self, text: str, author, created_at: float):
        if time.monotonic() - created_at >= TTS_MAX_AGE:
            return
        if self.is_playing_music and not self.tts_while_music:
            return

        target = resolve_member_voice_channel(self.guild, author)
        if target is None and not Config.REQUIRE_USER_IN_VOICE:
            target = self._configured_voice_channel()
        if not isinstance(target, (discord.VoiceChannel, discord.StageChannel)):
            return

        remaining_age = TTS_MAX_AGE - (time.monotonic() - created_at)
        if remaining_age <= 0:
            return
        vc = await self.connection.ensure(target, wait_recovery=min(5.0, remaining_age))
        if vc is None or time.monotonic() - created_at >= TTS_MAX_AGE:
            return

        audio_path, is_cached = await create_tts_audio(text)
        if not audio_path:
            return

        try:
            vc = self.connection.connected_client()
            if vc is None or vc.channel.id != target.id or time.monotonic() - created_at >= TTS_MAX_AGE:
                return
            if vc.is_paused() or (self.is_playing_music and not self.tts_while_music):
                return

            await self._play_tts_audio(vc, audio_path, timeout=max(30.0, len(text) * 0.4))
            self.last_active_time = time.monotonic()
        finally:
            cleanup_audio_file(audio_path, is_cached)

    async def _play_tts_audio(self, vc: discord.VoiceClient, audio_path: str, timeout: float):
        loop = asyncio.get_running_loop()
        finished = asyncio.Event()

        def on_finished(error=None):
            if error:
                logger.warning("[%s] Lỗi FFmpeg TTS: %s", self.guild.name, error)
            if not loop.is_closed():
                loop.call_soon_threadsafe(finished.set)

        audio = discord.FFmpegPCMAudio(audio_path, options="-vn -nostats -loglevel error -threads 1")
        music = self.smart_source
        if music is not None and vc.is_playing():
            try:
                if await music.inject_tts_stream(audio, on_finished):
                    await asyncio.wait_for(finished.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                logger.warning("[%s] Hết thời gian phát TTS chèn vào nhạc.", self.guild.name)
            finally:
                await music.remove_tts_stream(audio)
            return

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
            if not finished.is_set() and vc.source is audio:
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
