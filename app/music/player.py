"""Vòng lặp phát nhạc YouTube Music, tua thời gian (Seek), nạp trước bài kế (Prefetch) và điều khiển phát."""

import asyncio
import time

import discord

from app.config import Config, logger
from app.music.audio import BufferedMusicSource, SmartMusicAudioSource
from app.music.views import MusicControlView, SearchSelectView, build_player_embed
from app.music.youtube import (
    HAS_YTDL,
    build_ffmpeg_options,
    extract_related_song,
    extract_youtube_info,
    extract_youtube_playlist,
    format_duration,
    is_pure_playlist_url,
    parse_time_to_seconds,
    search_youtube_videos,
)
from app.responder import CommandResponder, ensure_responder, resolve_member_voice_channel

PLAYBACK_STALL_TIMEOUT = 20.0
SEEK_BUFFER_TIMEOUT = 5.0
NEXT_TRACK_WINDOW = 8.0
PREMATURE_EOF_MIN_DURATION = 15
PREMATURE_EOF_MARGIN_SECONDS = 5.0


class MusicPlayerMixin:
    """Quản lý trạng thái và vòng đời phát nhạc của một GuildVoiceSession."""

    def _init_music_state(self):
        self.music_queue: list[dict] = []
        self.current_music: dict | None = None
        self.smart_source: SmartMusicAudioSource | None = None
        self.player_message: discord.Message | None = None
        self._player_lock = asyncio.Lock()
        self._player_update = asyncio.Event()
        self._controls: MusicControlView | None = None
        self.music_task: asyncio.Task | None = None
        self.ui_updater_task: asyncio.Task | None = None
        self.prefetch_task: asyncio.Task | None = None
        self._next_attempt: dict | None = None
        self._pending_seek_task: asyncio.Task | None = None
        self._pending_seek_seconds: int | None = None
        self._seek_version = 0
        self._seeking_version: int | None = None
        self.played_history_ids: set[str] = set()

        self.volume: float = 0.5
        self.is_looping: bool = False
        self.autoplay: bool = True
        self.tts_while_music: bool = True
        self._skip_music = asyncio.Event()
        self._resume_seconds = 0.0
        self._music_paused: bool = False
        self._stop_music_requested: bool = False
        self._tts_idle = asyncio.Event()
        self._tts_idle.set()

    @property
    def is_playing_music(self) -> bool:
        task = self.music_task
        return task is not None and not task.done() and not task.cancelling()

    @property
    def is_music_paused(self) -> bool:
        return self._music_paused

    def _is_tts_active(self) -> bool:
        return not self._tts_idle.is_set() or (
            self.smart_source is not None and self.smart_source.is_tts_active
        )

    def set_music_paused(self, paused: bool) -> bool:
        """Đồng bộ trạng thái tạm dừng nhạc mà không đóng băng TTS đang phát."""
        target = bool(paused)
        previous = self._music_paused
        self._music_paused = target
        source = self.smart_source
        if source is not None:
            source.set_music_paused(target)
        vc = self.guild.voice_client
        if vc is not None:
            if target:
                if not self._is_tts_active() and not vc.is_paused():
                    vc.pause()
            elif vc.is_paused():
                vc.resume()
        return previous != target

    def get_current_playback_seconds(self) -> float:
        if self._pending_seek_seconds is not None:
            return self._pending_seek_seconds
        if self.smart_source is not None:
            return self.smart_source.current_seconds
        return self._resume_seconds

    def apply_volume(self, new_volume: float):
        self.volume = max(0.05, min(1.5, new_volume))
        if self.smart_source is not None:
            self.smart_source.set_volume(self.volume)

    def trigger_debounced_seek(self, target_sec: int):
        """Gom nhịp tua thông minh (Debounce 0.25s) khi bấm nút ⏪ / ⏩ liên tiếp."""
        if self._pending_seek_task is not None:
            self._pending_seek_task.cancel()
        if self.smart_source is None:
            return
        self._seek_version += 1
        self._pending_seek_seconds = target_sec

        async def _do_seek():
            try:
                await asyncio.sleep(0.25)
                await self.seek_to_seconds(target_sec)
            finally:
                if self._pending_seek_task is asyncio.current_task():
                    self._pending_seek_seconds = None
                    self.request_player_update()

        self._pending_seek_task = asyncio.create_task(_do_seek())

    def request_player_update(self):
        if self._is_closing:
            return
        self._player_update.set()
        if self.ui_updater_task is None or self.ui_updater_task.done():
            self.ui_updater_task = asyncio.create_task(self._ui_updater_loop())

    async def refresh_player_ui(self, fallback_channel=None):
        async with self._player_lock:
            if self._is_closing:
                return

            song = self.current_music if self.is_playing_music else None
            if song is None and self.player_message is None:
                return

            if song is None:
                panel = {"content": "⏹️ Chưa phát nhạc. Dùng `/play` để thêm bài.", "embed": None, "view": None}
            else:
                if self._controls is None:
                    self._controls = MusicControlView(self)
                self._controls._sync_button_states()
                panel = {"content": None, "embed": build_player_embed(self), "view": self._controls}

            try:
                if self.player_message is not None:
                    try:
                        self.player_message = await self.player_message.edit(**panel)
                        return
                    except (discord.NotFound, discord.Forbidden):
                        self.player_message = None

                if song is not None:
                    channel = song.get("channel") or fallback_channel
                    if channel is not None:
                        self.player_message = await channel.send(**panel)
            except discord.HTTPException:
                logger.debug("[%s] Không cập nhật được bảng phát.", self.guild.name, exc_info=True)

    async def _resolve_user_target_voice(self, responder: CommandResponder):
        """Kiểm tra phòng Voice của người gọi lệnh (hỗ trợ cả khi tắt Intents.members)."""
        user_voice = resolve_member_voice_channel(self.guild, responder.user)
        if user_voice is not None:
            return user_voice

        if not Config.REQUIRE_USER_IN_VOICE:
            g_cfg = Config.get_guild_config(self.guild.id)
            v_id = g_cfg.get("voice_channel_id", 0)
            if v_id:
                ch = self.guild.get_channel(v_id)
                if ch and isinstance(ch, (discord.VoiceChannel, discord.StageChannel)):
                    return ch

        await responder.reply(
            "⚠️ Bạn cần tham gia một phòng Voice bất kỳ trong server để bot nhảy vào phát nhạc nhé!",
            ephemeral=True,
        )
        return None

    async def add_music(self, target, query: str, force_first: bool = False):
        """Thêm bài hát, tìm kiếm 5 kết quả hoặc nạp cả Playlist YouTube vào hàng đợi."""
        responder = ensure_responder(target)
        if not HAS_YTDL:
            await responder.reply(
                "❌ Chưa cài đặt thư viện `yt-dlp`.\n"
                "👉 Hãy mở Termux và gõ: `pip install yt-dlp` để kích hoạt tính năng phát nhạc.",
                ephemeral=True,
            )
            return

        query = query.strip()
        if not query:
            await responder.reply(
                "⚠️ Vui lòng nhập link YouTube hoặc tên bài hát.\n"
                "• Tìm chọn 5 bài: `/play <tên bài hát>`\n"
                "• Phát thẳng bài đầu: `/p <tên bài hát>`",
                ephemeral=True,
            )
            return

        target_channel = await self._resolve_user_target_voice(responder)
        if not target_channel:
            return

        await responder.defer()

        vc = await self.connection.ensure(target_channel)
        if vc is None or not vc.is_connected():
            await responder.reply("❌ Bot không thể kết nối vào Voice Room.")
            return
        self.last_active_time = time.monotonic()

        is_url = query.startswith(("http://", "https://"))

        if is_url and is_pure_playlist_url(query):
            status_msg = await responder.reply("📋 Đang nạp danh sách phát từ Playlist YouTube...")
            title, songs = await extract_youtube_playlist(query, max_items=30)
            if not songs:
                await status_msg.edit(content="❌ Không thể trích xuất Playlist hoặc Playlist không có video hợp lệ.")
                return

            for s in songs:
                s["requester"] = responder.user
                s["channel"] = responder.channel

            self.music_queue.extend(songs)
            await status_msg.edit(content=f"📑 **Đã nạp Playlist:** `{title}` (**{len(songs)} bài**)")

            if not self.is_playing_music:
                self._start_music_playback()
            else:
                self._trigger_prefetch()
                await self.refresh_player_ui()
            return

        if not is_url and not force_first:
            status_msg = await responder.reply(f"🔎 Đang tìm: **`{query}`**...")
            results = await search_youtube_videos(query, max_results=5)
            if not results:
                await status_msg.edit(content="❌ Không tìm thấy kết quả phù hợp trên YouTube.")
                return

            embed = discord.Embed(
                title=f"🔎 Chọn bài hát: {query[:180]}",
                color=0xFF0033,
            )
            lines = []
            for idx, r in enumerate(results[:5], start=1):
                dur_str = format_duration(r.get("duration", 0))
                lines.append(f"`{idx}.` `[{dur_str}]` **{r['title']}** — *{r.get('uploader', 'YouTube')}*")
            embed.description = "\n".join(lines)

            view = SearchSelectView(self, results, responder.user, responder.channel)
            await status_msg.edit(content=None, embed=embed, view=view)
            return

        status_msg = await responder.reply("⏳ Đang tải luồng âm thanh...")
        await self.enqueue_and_play_song(
            query,
            responder.user,
            responder.channel,
            status_msg,
            keep_status_on_start=responder.is_interaction,
        )

    async def enqueue_and_play_song(
        self,
        query: str,
        requester,
        channel,
        status_msg=None,
        *,
        keep_status_on_start: bool = False,
    ):
        """Trích xuất thông tin bài hát và đưa vào hàng đợi hoặc phát ngay."""
        if self._is_closing:
            return
        song_info = await extract_youtube_info(query)
        if self._is_closing:
            return
        if not song_info or not song_info.get("stream_url"):
            if status_msg:
                await status_msg.edit(
                    content="❌ Không tìm thấy bài hát hoặc video không hỗ trợ phát âm thanh.",
                    embed=None,
                    view=None,
                )
            return

        song_info["requester"] = requester
        song_info["channel"] = channel
        dur_str = format_duration(song_info.get("duration", 0))

        if self.is_playing_music:
            self.music_queue.append(song_info)
            if status_msg:
                await status_msg.edit(
                    content=f"📝 **Đã thêm vào TIẾP THEO (#{len(self.music_queue)}):** `{song_info['title']}` `[{dur_str}]`",
                    embed=None,
                    view=None,
                )
            self._trigger_prefetch()
            await self.refresh_player_ui()
        else:
            self.music_queue.append(song_info)
            if status_msg:
                if keep_status_on_start:
                    try:
                        await status_msg.edit(
                            content=f"▶️ **Đang phát:** `{song_info['title']}` `[{dur_str}]`",
                            embed=None,
                            view=None,
                        )
                    except Exception:
                        pass
                else:
                    try:
                        await status_msg.delete()
                    except Exception:
                        pass
            self._start_music_playback()

    def _trigger_prefetch(self):
        if self.music_queue and (self.prefetch_task is None or self.prefetch_task.done()):
            song = self.music_queue[0]
            if not song.get("stream_url") or time.time() - song.get("fetched_at", 0) > 600:
                self.prefetch_task = asyncio.create_task(self._prefetch_next_song(song))

    async def _prefetch_next_song(self, song: dict):
        if song.get("stream_url") and time.time() - song.get("fetched_at", 0) <= 600:
            return
        query = song.get("webpage_url") or song.get("title")
        if query:
            fresh = await extract_youtube_info(query)
            if fresh and fresh.get("stream_url"):
                song.update({key: value for key, value in fresh.items() if value})

    def _make_music_buffer(self, stream_url: str, seconds: float = 0.0) -> BufferedMusicSource:
        audio = discord.FFmpegPCMAudio(stream_url, **build_ffmpeg_options(seek_seconds=seconds))
        return BufferedMusicSource(audio, volume=self.volume)

    def _maybe_prepare_next(self, source: SmartMusicAudioSource):
        current = self.current_music
        if (
            current is None
            or self.is_looping
            or self.is_music_paused
            or self._is_tts_active()
            or not self.music_queue
            or self._skip_music.is_set()
            or self._seeking_version is not None
        ):
            return
        duration = current.get("duration") or 0
        if duration <= 0 or source.active_song is not current or source.current_seconds + NEXT_TRACK_WINDOW < duration:
            return
        song = self.music_queue[0]
        if self._next_attempt is song or (self.prefetch_task is not None and not self.prefetch_task.done()):
            return
        self._next_attempt = song
        self.prefetch_task = asyncio.create_task(self._prepare_next_stream(source, current, song))

    async def _prepare_next_stream(self, source: SmartMusicAudioSource, current: dict, song: dict):
        buffered = None
        try:
            await self._prefetch_next_song(song)
            if (
                self.smart_source is not source
                or not song.get("stream_url")
                or self.is_music_paused
                or self._is_tts_active()
            ):
                return
            buffered = self._make_music_buffer(song["stream_url"])
            if not await asyncio.to_thread(buffered.wait_until_ready, SEEK_BUFFER_TIMEOUT):
                return
            if (
                not self.music_queue
                or self.music_queue[0] is not song
                or self.is_looping
                or self.is_music_paused
                or self._is_tts_active()
                or self._skip_music.is_set()
            ):
                return
            buffered.volume = self.volume
            if source.stage_next(current, song, buffered):
                buffered = None
        except Exception:
            logger.debug("[%s] Không đệm được bài kế tiếp.", self.guild.name, exc_info=True)
        finally:
            if buffered is not None:
                await asyncio.to_thread(buffered.cleanup)

    def _discard_prefetch(self):
        if self.prefetch_task is not None and not self.prefetch_task.done() and not self.prefetch_task.cancelling():
            self.prefetch_task.cancel()
        self._next_attempt = None
        if self.smart_source is not None:
            self.smart_source.discard_next()

    def toggle_repeat(self):
        self.is_looping = not self.is_looping
        if self.is_looping:
            self._discard_prefetch()

    def remove_queued_song(self, song: dict) -> bool:
        if self.smart_source is not None:
            self.smart_source.discard_next(song)
            self._adopt_active_song(self.smart_source)
        for index, track in enumerate(self.music_queue):
            if track is song:
                self.music_queue.pop(index)
                if self._next_attempt is song:
                    self._discard_prefetch()
                self.request_player_update()
                return True
        return False

    async def seek_to_seconds(self, target_seconds: int) -> bool:
        """Tua bài hát đang phát tới đúng mốc giây (Seek) mà không làm đứt quãng trình phát."""
        song = self.current_music
        source = self.smart_source
        if not self.is_playing_music or song is None or source is None:
            return False

        if self.connection.connected_client() is None:
            return False
        self._discard_prefetch()
        self._seek_version += 1
        seek_version = self._seeking_version = self._seek_version

        duration = int(song.get("duration") or 0)
        if duration > 0:
            target_seconds = max(0, min(duration - 2, target_seconds))
        else:
            target_seconds = max(0, target_seconds)

        buffered = None
        try:
            stream_url = song.get("stream_url")
            if not stream_url or time.time() - song.get("fetched_at", 0) > 900:
                fresh = await extract_youtube_info(song.get("webpage_url") or song.get("title"))
                if not fresh or not fresh.get("stream_url"):
                    return False
                if self._seek_version != seek_version or self.smart_source is not source or self._skip_music.is_set():
                    return False
                song["stream_url"] = stream_url = fresh["stream_url"]
                song["fetched_at"] = time.time()

            buffered = self._make_music_buffer(stream_url, target_seconds)
            if not await asyncio.to_thread(buffered.wait_until_ready, SEEK_BUFFER_TIMEOUT):
                return False
            if self.smart_source is not source or self._seek_version != seek_version or self._skip_music.is_set():
                return False
            buffered.volume = self.volume
            replacement, buffered = buffered, None
            if await source.replace_music_stream(replacement, seek_seconds=target_seconds, previous_song=song):
                self.last_active_time = time.monotonic()
                return True
        except Exception as e:
            logger.error(f"Lỗi khi tua bài hát tới {target_seconds}s: {e}")
        finally:
            if buffered is not None:
                await asyncio.to_thread(buffered.cleanup)
            if self._seeking_version == seek_version:
                self._seeking_version = None
        return False

    async def _ui_updater_loop(self):
        while not self._is_closing:
            self._player_update.clear()
            await self.refresh_player_ui()
            if not self.is_playing_music and not self._player_update.is_set():
                return
            try:
                await asyncio.wait_for(self._player_update.wait(), timeout=15.0)
            except asyncio.TimeoutError:
                pass

    def _start_music_playback(self):
        if self._is_closing or (self.music_task is not None and not self.music_task.done()):
            return
        self._stop_music_requested = False
        self.music_task = asyncio.create_task(self._music_playback_loop())
        self.music_task.add_done_callback(self._music_playback_done)

    def _music_playback_done(self, task: asyncio.Task):
        if not task.cancelled():
            error = task.exception()
            if error is not None:
                logger.error("[%s] Lỗi trình phát nhạc.", self.guild.name, exc_info=error)
        if task is not self.music_task:
            return
        self.music_task = None
        if self.music_queue:
            self._start_music_playback()

    def skip_current_music(self):
        self._skip_music.set()
        self._music_paused = False
        self._discard_prefetch()
        vc = self.guild.voice_client
        source = self.smart_source
        if source is not None and vc is not None and getattr(vc, "source", None) is source:
            if not source.stop_music_only():
                vc.stop()

    def stop_music_playback(self, *, force: bool = False):
        self._stop_music_requested = True
        self.music_queue.clear()
        self.is_looping = False
        self._music_paused = False
        self.skip_current_music()
        if (
            (force or not self._is_tts_active())
            and self.music_task is not None
            and not self.music_task.done()
            and not self.music_task.cancelling()
        ):
            self.music_task.cancel()

    def _set_current_song(self, song: dict):
        self.current_music = song
        self._resume_seconds = 0.0
        self._music_paused = False
        song_id = song.get("id")
        if song_id:
            if len(self.played_history_ids) >= 50:
                self.played_history_ids.clear()
            self.played_history_ids.add(song_id)
        self.request_player_update()

    def _cancel_pending_seek(self):
        self._seek_version += 1
        task = self._pending_seek_task
        if task is not None and not task.done() and not task.cancelling():
            task.cancel()
        self._pending_seek_task = None
        self._pending_seek_seconds = None

    def _adopt_active_song(self, source: SmartMusicAudioSource):
        song = source.active_song
        if self.smart_source is not source or song is None or song is self.current_music:
            return
        for index, queued in enumerate(self.music_queue):
            if queued is song:
                self.music_queue.pop(index)
                break
        self._next_attempt = None
        self._cancel_pending_seek()
        self._set_current_song(song)
        self._trigger_prefetch()

    async def _music_playback_loop(self):
        loop_current = False
        self._stop_music_requested = False
        try:
            while not self._is_closing:
                self._skip_music.clear()
                if self._stop_music_requested:
                    break
                if loop_current and self.is_looping:
                    song = self.current_music
                elif self.music_queue:
                    song = self.music_queue.pop(0)
                elif self.autoplay and self.current_music:
                    channel = self.current_music.get("channel")
                    song = await extract_related_song(self.current_music, self.played_history_ids)
                    if self._stop_music_requested or self._is_closing:
                        break
                    if self.music_queue:
                        song = self.music_queue.pop(0)
                    elif song and song.get("stream_url"):
                        song.update(requester=None, channel=channel)
                    else:
                        break
                else:
                    break

                self._set_current_song(song)

                try:
                    completed = await self._play_song(song)
                    loop_current = completed and not self._skip_music.is_set() and not self._stop_music_requested
                finally:
                    pending_seek = self._pending_seek_task
                    self._cancel_pending_seek()
                    if pending_seek is not None:
                        await asyncio.gather(pending_seek, return_exceptions=True)
                    self.last_active_time = time.monotonic()
        finally:
            self.current_music = None
            self._resume_seconds = 0.0
            self.is_looping = False
            self._music_paused = False
            self._stop_music_requested = False
            self.request_player_update()
            logger.info("[%s] Đã kết thúc phát nhạc.", self.guild.name)

    async def _wait_for_music_voice(self) -> discord.VoiceClient | None:
        while not self._skip_music.is_set() and not self._is_closing:
            vc = self.connection.connected_client()
            target = self.connection.requested_channel
            if vc is not None and (target is None or vc.channel.id == target.id):
                return vc
            if target is None:
                return None
            vc = await self.connection.ensure(target)
            if vc is not None:
                return vc
            try:
                await asyncio.wait_for(self._skip_music.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass
        return None

    async def _play_song(self, song: dict) -> bool:
        paused = self.is_music_paused
        refreshed_after_error = False
        while not self._skip_music.is_set() and not self._is_closing:
            vc = await self._wait_for_music_voice()
            if vc is None:
                return False

            stream_url = song.get("stream_url")
            if not stream_url or time.time() - song.get("fetched_at", 0) > 900:
                fresh = await extract_youtube_info(song.get("webpage_url") or song.get("title"))
                if self._skip_music.is_set() or self._is_closing:
                    return False
                if self.connection.connected_client() is not vc:
                    continue
                if not fresh or not fresh.get("stream_url"):
                    logger.warning("[%s] Không lấy được luồng âm thanh cho %s.", self.guild.name, song.get("title"))
                    if song.get("channel") is not None:
                        try:
                            await song["channel"].send(
                                f"⚠️ Không thể lấy luồng âm thanh cho bài: `{song.get('title')}`, bỏ qua..."
                            )
                        except discord.HTTPException:
                            pass
                    return False
                song.update({key: value for key, value in fresh.items() if value})
                stream_url = song["stream_url"]

            paused, lost_voice, error, had_tts_interrupt = await self._play_music_stream(vc, stream_url, paused)
            if self.current_music is not None and self.current_music is not song:
                song = self.current_music
                refreshed_after_error = False
            if self._skip_music.is_set() or self._is_closing:
                return False
            if lost_voice or self.connection.connected_client() is not vc:
                logger.info(
                    "[%s] Đợi phục hồi Voice cho bài đang phát ở %.1f giây.",
                    self.guild.name,
                    self._resume_seconds,
                )
                continue
            if error is None:
                duration = float(song.get("duration") or 0)
                if (
                    had_tts_interrupt
                    and duration >= PREMATURE_EOF_MIN_DURATION
                    and self._resume_seconds < duration - PREMATURE_EOF_MARGIN_SECONDS
                    and not refreshed_after_error
                ):
                    logger.info(
                        "[%s] Luồng nhạc kết thúc sớm ở %.1f/%.0fs sau khi đọc TTS, đang làm mới URL...",
                        self.guild.name,
                        self._resume_seconds,
                        duration,
                    )
                    refreshed_after_error = True
                    song["stream_url"] = None
                    continue
                return True
            logger.warning("[%s] Âm thanh bị gián đoạn ở %.1fs: %s", self.guild.name, self._resume_seconds, error)
            if refreshed_after_error:
                return False
            refreshed_after_error = True
            song["stream_url"] = None
        return False

    async def _wait_for_tts_idle(self) -> bool:
        """Chờ TTS phát xong trước khi thay nguồn âm thanh trên VoiceClient."""
        while not self._tts_idle.is_set() and not self._skip_music.is_set() and not self._is_closing:
            tts_wait = asyncio.create_task(self._tts_idle.wait())
            skip_wait = asyncio.create_task(self._skip_music.wait())
            try:
                await asyncio.wait({tts_wait, skip_wait}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in (tts_wait, skip_wait):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(tts_wait, skip_wait, return_exceptions=True)
        return self._tts_idle.is_set() and not self._skip_music.is_set() and not self._is_closing

    async def _play_music_stream(self, vc: discord.VoiceClient, stream_url: str, paused: bool = False):
        loop = asyncio.get_running_loop()
        finished = asyncio.Event()
        error: Exception | None = None
        source = None
        lost_voice = False
        had_tts_interrupt = False

        def on_finished(playback_error):
            def mark_finished():
                nonlocal error
                error = playback_error
                finished.set()

            if not loop.is_closed():
                loop.call_soon_threadsafe(mark_finished)

        def on_advance(active_source):
            if not loop.is_closed():
                loop.call_soon_threadsafe(self._adopt_active_song, active_source)

        try:
            if not await self._wait_for_tts_idle():
                return self.is_music_paused, False, None, False
            if self.connection.connected_client() is not vc:
                return self.is_music_paused, True, None, False

            paused = self.is_music_paused
            if vc.is_playing() or vc.is_paused():
                vc.stop()

            source = SmartMusicAudioSource(
                self._make_music_buffer(stream_url, self._resume_seconds),
                self._resume_seconds,
                song=self.current_music,
                on_advance=on_advance,
            )
            source.set_music_paused(paused)
            vc.play(source, after=on_finished)
            self.smart_source = source
            if paused and not self._is_tts_active():
                vc.pause()
            self.request_player_update()
            self._trigger_prefetch()
            if not paused and not self._is_tts_active():
                self._maybe_prepare_next(source)

            paused, lost_voice = await self._watch_music_stream(vc, source, finished, paused)
        except Exception as exc:
            error = exc
        finally:
            if source is not None:
                had_tts_interrupt = source.had_tts_interrupt
                self._adopt_active_song(source)
                self._resume_seconds = source.current_seconds
                if not finished.is_set() and vc.source is source:
                    vc.stop()
                self._discard_prefetch()
                self.smart_source = None
                await asyncio.to_thread(source.cleanup)

        return paused, lost_voice, error, had_tts_interrupt

    async def _watch_music_stream(self, vc, source, finished, paused):
        last_active = time.monotonic()
        while not finished.is_set() and not self._is_closing and (not self._skip_music.is_set() or source.is_tts_active):
            try:
                await asyncio.wait_for(finished.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass
            if finished.is_set() or self._is_closing or (self._skip_music.is_set() and not source.is_tts_active):
                break

            now = time.monotonic()
            if self.connection.connected_client() is not vc:
                if not self.connection.waiting_for_resume():
                    return self.is_music_paused, True
                last_active = now
                continue

            paused = self.is_music_paused
            if paused or source.is_tts_active:
                last_active = now
                if self._next_attempt is not None:
                    self._discard_prefetch()
            elif now - max(last_active, source.last_frame_at) >= PLAYBACK_STALL_TIMEOUT:
                raise TimeoutError("FFmpeg không cấp khung âm thanh mới")
            else:
                self._maybe_prepare_next(source)
        return self.is_music_paused, False

    async def seek_command(self, target, time_arg: str):
        """Lệnh /seek (!seek / !tua) <phút:giây> để tua nhanh bài hát."""
        responder = ensure_responder(target)
        if not self.is_playing_music or not self.current_music:
            await responder.reply("⚠️ Hiện tại không có bài hát nào đang phát để tua.", ephemeral=True)
            return

        target_sec = parse_time_to_seconds(time_arg)
        if target_sec is None:
            await responder.reply("⚠️ Cú pháp tua nhạc: `/seek 1:30` hoặc `/seek 90`.", ephemeral=True)
            return

        await responder.defer()
        ok = await self.seek_to_seconds(target_sec)
        if ok:
            await self.refresh_player_ui()
            await responder.reply(f"⏩ Đã tua tới **`{format_duration(target_sec)}`**. ", delete_after=5.0)
        else:
            await responder.reply("❌ Không thể tua bài hát này.")

    async def skip_music(self, target):
        responder = ensure_responder(target)
        if not self.is_playing_music or not self.current_music:
            await responder.reply("⚠️ Hiện tại không có bài hát nào đang phát.", ephemeral=True)
            return

        title = self.current_music["title"]
        self.skip_current_music()
        await responder.reply(f"⏭️ Đã bỏ qua: `{title}`", delete_after=5.0)

    async def stop_music(self, target):
        responder = ensure_responder(target)
        if not self.is_playing_music and not self.music_queue:
            await responder.reply("⚠️ Hiện tại không có bài hát nào đang phát.", ephemeral=True)
            return

        self.stop_music_playback()
        await responder.reply("⏹️ Đã dừng phát nhạc và xóa danh sách chờ.")

    async def pause_music(self, target):
        responder = ensure_responder(target)
        vc = self.guild.voice_client
        if not vc or not self.is_playing_music:
            await responder.reply("⚠️ Hiện không có bài hát nào đang phát.", ephemeral=True)
            return

        changed = self.set_music_paused(True)
        await responder.reply("⏸️ Đã tạm dừng bài hát.", delete_after=5.0)
        if changed:
            await self.refresh_player_ui()

    async def resume_music(self, target):
        responder = ensure_responder(target)
        vc = self.guild.voice_client
        if not vc or not self.is_playing_music:
            await responder.reply("⚠️ Hiện không có bài hát nào đang phát.", ephemeral=True)
            return

        changed = self.set_music_paused(False)
        await responder.reply("▶️ Đã tiếp tục phát nhạc.", delete_after=5.0)
        if changed:
            await self.refresh_player_ui()

    async def set_volume(self, target, vol_str: str = ""):
        responder = ensure_responder(target)
        vol_str = str(vol_str).strip()
        if not vol_str:
            await responder.reply(f"🔊 Âm lượng hiện tại: **{int(round(self.volume * 100))}%**.")
            return

        try:
            val = int(vol_str)
            if val < 5 or val > 150:
                await responder.reply("⚠️ Nhập âm lượng từ 5 đến 150 (Ví dụ: `/vol 50`).", ephemeral=True)
                return

            self.apply_volume(val / 100.0)
            await responder.reply(f"🔊 Âm lượng: **{val}%**", delete_after=5.0)
            await self.refresh_player_ui()
        except ValueError:
            await responder.reply("⚠️ Vui lòng nhập số hợp lệ từ 5 đến 150. Ví dụ: `/vol 50`", ephemeral=True)

    async def toggle_loop(self, target):
        responder = ensure_responder(target)
        self.toggle_repeat()
        status = "BẬT 🔁" if self.is_looping else "TẮT ➡️"
        await responder.reply(f"Lặp lại bài hát: **{status}**", delete_after=5.0)
        await self.refresh_player_ui()

    async def toggle_autoplay(self, target):
        responder = ensure_responder(target)
        self.autoplay = not self.autoplay
        status = "BẬT 📻" if self.autoplay else "TẮT ➡️"
        await responder.reply(f"Tự động phát (Autoplay): **{status}**", delete_after=5.0)
        await self.refresh_player_ui()

    async def show_queue(self, target):
        await self.now_playing(target)

    async def now_playing(self, target):
        responder = ensure_responder(target)
        if not self.is_playing_music or not self.current_music:
            await responder.reply("📭 Hiện tại không có bài hát nào đang phát.", ephemeral=True)
            return

        await responder.defer(ephemeral=responder.is_interaction)
        await self.refresh_player_ui(fallback_channel=responder.channel)
        if self.player_message is not None:
            await responder.reply(f"[Mở bảng phát nhạc]({self.player_message.jump_url})", delete_after=15)
        else:
            await responder.reply("Chưa mở được bảng phát nhạc.")
