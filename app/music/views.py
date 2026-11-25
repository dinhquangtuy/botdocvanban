"""Giao diện Embed, nút bấm điều khiển phát nhạc, trình quản lý hàng đợi và chọn bài YouTube."""

from typing import TYPE_CHECKING

import discord

from app.config import Config
from app.music.youtube import format_duration

if TYPE_CHECKING:
    from app.session import GuildVoiceSession


def render_progress_bar(current_sec: float, total_sec: float, length: int = 14) -> str:
    """Tạo thanh tiến trình cho bảng phát nhạc: ━━━━●─────────"""
    if total_sec <= 0:
        return "━" * length
    ratio = max(0.0, min(1.0, current_sec / total_sec))
    pos = min(length - 1, int(round(ratio * (length - 1))))
    filled = "━" * pos
    empty = "─" * (length - 1 - pos)
    return f"{filled}●{empty}"


def render_volume_bar(volume_float: float, length: int = 10) -> str:
    """Tạo thanh kéo âm lượng: ━━━━●─────"""
    ratio = max(0.0, min(1.0, volume_float / 1.0))
    pos = min(length - 1, int(round(ratio * (length - 1))))
    filled = "━" * pos
    empty = "─" * (length - 1 - pos)
    return f"{filled}●{empty}"


def build_player_embed(session: "GuildVoiceSession") -> discord.Embed:
    song = session.current_music or {}
    title = song.get("title", "Không rõ tiêu đề")
    webpage_url = song.get("webpage_url", "")
    duration = int(song.get("duration") or 0)
    cur_sec = session.get_current_playback_seconds()
    if duration > 0 and cur_sec > duration:
        cur_sec = float(duration)

    vc = session.guild.voice_client
    is_paused = bool(vc and vc.is_paused())
    state_icon = "⏸️" if is_paused else "▶️"
    t_bar = render_progress_bar(cur_sec, duration, length=15)
    v_bar = render_volume_bar(min(1.0, session.volume), length=8)
    vol_pct = int(round(session.volume * 100))

    modes = []
    if session.is_looping:
        modes.append("🔁 Lặp")
    if session.autoplay:
        modes.append("📻 Autoplay")
    if session.tts_while_music:
        modes.append("🗣️ Đọc chat")
    mode_str = " • ".join(modes) if modes else "Tắt chế độ phụ"

    desc = (
        f"{state_icon} `{format_duration(cur_sec)} {t_bar} {format_duration(duration)}`\n"
        f"🔊 `{vol_pct:>3}% {v_bar}`   •   {mode_str}"
    )
    if song.get("uploader"):
        desc = f"{discord.utils.escape_markdown(str(song['uploader'])[:120])}\n{desc}"

    embed = discord.Embed(
        title=f"🎵 {title[:240]}",
        url=webpage_url if webpage_url.startswith("http") else None,
        description=desc,
        color=0x455A64,
    )
    thumbnail = song.get("thumbnail") or ""
    if thumbnail.startswith(("https://", "http://")):
        embed.set_thumbnail(url=thumbnail)

    queue = session.music_queue
    next_tracks = [
        f"{i}. {discord.utils.escape_markdown(str(track.get('title') or 'Bài hát')[:90])}"
        for i, track in enumerate(queue[:4], 1)
    ]
    if len(queue) > 4:
        next_tracks.append(f"Và {len(queue) - 4} bài khác")
    embed.add_field(name="Tiếp theo", value="\n".join(next_tracks) or "Hàng đợi trống", inline=False)
    return embed


class _ProtectedMusicView(discord.ui.View):
    """Áp dụng danh sách ALLOWED_USER_IDS cho toàn bộ nút bấm và menu chọn nhạc."""

    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        if Config.ALLOWED_USER_IDS and interaction.user.id not in Config.ALLOWED_USER_IDS:
            await interaction.response.send_message(
                "⛔ Bạn không nằm trong danh sách được phép sử dụng bot.",
                ephemeral=True,
            )
            return False
        return True


class MusicControlView(_ProtectedMusicView):
    """Điều khiển tin nhắn phát nhạc của server."""

    def __init__(self, session: "GuildVoiceSession"):
        super().__init__(timeout=None)
        self.session = session
        self._sync_button_states()

    def _sync_button_states(self):
        vc = self.session.guild.voice_client
        is_paused = bool(vc and vc.is_paused())
        for child in self.children:
            cid = getattr(child, "custom_id", None)
            if cid == "btn_pause":
                child.emoji = "▶️" if is_paused else "⏸️"
                child.style = discord.ButtonStyle.success if is_paused else discord.ButtonStyle.secondary
            elif cid == "btn_loop":
                child.style = discord.ButtonStyle.success if self.session.is_looping else discord.ButtonStyle.secondary
            elif cid == "btn_autoplay":
                child.style = discord.ButtonStyle.success if self.session.autoplay else discord.ButtonStyle.secondary
            elif cid == "btn_tts":
                child.style = discord.ButtonStyle.success if self.session.tts_while_music else discord.ButtonStyle.secondary
            elif cid == "btn_queue":
                child.disabled = not self.session.music_queue

    async def _update(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self.session.request_player_update()

    @discord.ui.button(emoji="⏪", style=discord.ButtonStyle.secondary, custom_id="btn_rw15", row=0)
    async def rewind_15s(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self.session.is_playing_music:
            await interaction.response.send_message("Không có bài hát nào đang phát.", ephemeral=True)
            return
        target = max(0, int(self.session.get_current_playback_seconds() - 15))
        self.session.trigger_debounced_seek(target)
        await self._update(interaction)

    @discord.ui.button(emoji="⏸️", style=discord.ButtonStyle.secondary, custom_id="btn_pause", row=0)
    async def pause_resume(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc = self.session.guild.voice_client
        if not vc or not self.session.is_playing_music:
            await interaction.response.send_message("Không có bài hát nào đang phát.", ephemeral=True)
            return

        if vc.is_paused():
            vc.resume()
        elif vc.is_playing():
            vc.pause()

        await self._update(interaction)

    @discord.ui.button(emoji="⏩", style=discord.ButtonStyle.secondary, custom_id="btn_ff15", row=0)
    async def fast_forward_15s(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self.session.is_playing_music:
            await interaction.response.send_message("Không có bài hát nào đang phát.", ephemeral=True)
            return
        cur = self.session.get_current_playback_seconds()
        dur = int((self.session.current_music or {}).get("duration") or 0)
        target = int(cur + 15)
        if dur > 0 and target >= dur - 2:
            self.session.skip_current_music()
            await interaction.response.defer()
            return

        self.session.trigger_debounced_seek(target)
        await self._update(interaction)

    @discord.ui.button(emoji="⏭️", style=discord.ButtonStyle.primary, custom_id="btn_skip", row=0)
    async def skip(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self.session.is_playing_music:
            await interaction.response.send_message("Không có bài hát nào đang phát.", ephemeral=True)
            return

        self.session.skip_current_music()
        await interaction.response.defer()

    @discord.ui.button(emoji="⏹️", style=discord.ButtonStyle.danger, custom_id="btn_stop", row=0)
    async def stop(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.session.stop_music_playback()
        await self._update(interaction)

    @discord.ui.button(emoji="🔉", style=discord.ButtonStyle.secondary, custom_id="btn_voldown", row=1)
    async def vol_down(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.session.apply_volume(self.session.volume - 0.15)
        await self._update(interaction)

    @discord.ui.button(emoji="🔊", style=discord.ButtonStyle.secondary, custom_id="btn_volup", row=1)
    async def vol_up(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.session.apply_volume(self.session.volume + 0.15)
        await self._update(interaction)

    @discord.ui.button(emoji="🔁", style=discord.ButtonStyle.secondary, custom_id="btn_loop", row=1)
    async def toggle_loop_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.session.toggle_repeat()
        await self._update(interaction)

    @discord.ui.button(emoji="📻", style=discord.ButtonStyle.secondary, custom_id="btn_autoplay", row=1)
    async def toggle_autoplay_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.session.autoplay = not self.session.autoplay
        await self._update(interaction)

    @discord.ui.button(emoji="🗣️", style=discord.ButtonStyle.secondary, custom_id="btn_tts", row=1)
    async def toggle_tts_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.session.tts_while_music = not self.session.tts_while_music
        await self._update(interaction)

    @discord.ui.button(label="Hàng đợi", style=discord.ButtonStyle.secondary, custom_id="btn_queue", row=2)
    async def open_queue(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self.session.music_queue:
            await interaction.response.send_message("Hàng đợi trống.", ephemeral=True)
            return
        editor = QueueEditor(self.session)
        await interaction.response.send_message(editor.summary(), view=editor, ephemeral=True)


class QueueEditor(_ProtectedMusicView):
    """Menu riêng để xóa bài khỏi mọi trang của hàng đợi."""

    page_size = 20

    def __init__(self, session: "GuildVoiceSession"):
        super().__init__(timeout=120)
        self.session = session
        self.page = 0
        self._reload()

    def _reload(self):
        queue = self.session.music_queue
        self.last_page = max(0, (len(queue) - 1) // self.page_size)
        self.page = min(self.page, self.last_page)
        offset = self.page * self.page_size
        self.songs = {str(id(song)): song for song in queue[offset : offset + self.page_size]}
        self.remove_song.options = [
            discord.SelectOption(label=f"{index}. {str(song.get('title') or 'Bài hát')[:90]}", value=key)
            for index, (key, song) in enumerate(self.songs.items(), offset + 1)
        ]
        self.previous_page.disabled = self.page == 0
        self.next_page.disabled = self.page >= self.last_page

    def summary(self) -> str:
        return f"Hàng đợi · Trang {self.page + 1}/{self.last_page + 1} · {len(self.session.music_queue)} bài"

    async def _show_page(self, interaction: discord.Interaction, status: str = ""):
        self._reload()
        content = "\n".join(filter(None, (status, self.summary() if self.songs else "Hàng đợi trống.")))
        await interaction.response.edit_message(content=content, view=self if self.songs else None)

    @discord.ui.select(placeholder="Chọn bài cần xóa", row=0)
    async def remove_song(self, interaction: discord.Interaction, select: discord.ui.Select):
        song = self.songs.get(select.values[0])
        removed = song is not None and self.session.remove_queued_song(song)
        status = "Đã xóa bài khỏi hàng đợi." if removed else "Bài này đã rời hàng đợi."
        await self._show_page(interaction, status)

    @discord.ui.button(label="Trang trước", row=1)
    async def previous_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page = max(0, self.page - 1)
        await self._show_page(interaction)

    @discord.ui.button(label="Trang sau", row=1)
    async def next_page(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page += 1
        await self._show_page(interaction)


class SearchResultSelect(discord.ui.Select):
    """Menu thả xuống cho phép người dùng chọn đúng bài hát trong 5 kết quả tìm kiếm."""

    def __init__(self, session: "GuildVoiceSession", results: list[dict], requester, channel):
        self.session = session
        self.results = results
        self.requester = requester
        self.channel = channel

        options = []
        for idx, item in enumerate(results[:5]):
            dur_str = format_duration(item.get("duration", 0))
            title = item.get("title", "Bài hát")
            uploader = item.get("uploader", "YouTube")
            options.append(
                discord.SelectOption(
                    label=f"{idx + 1}. {title[:80]}",
                    value=str(idx),
                    description=f"⏱️ {dur_str}  •  🎤 {uploader[:60]}",
                    emoji="🎵",
                )
            )

        super().__init__(
            placeholder="🎵 Chọn bài hát bạn muốn mở từ danh sách 5 kết quả...",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer()
        idx = int(self.values[0])
        chosen = self.results[idx]
        await interaction.edit_original_response(
            content=f"⏳ Đang tải: **`{chosen['title']}`**...",
            embed=None,
            view=None,
        )
        await self.session.enqueue_and_play_song(
            chosen.get("webpage_url") or chosen.get("title"),
            requester=self.requester,
            channel=self.channel,
            status_msg=interaction.message,
            keep_status_on_start=True,
        )


class SearchSelectView(_ProtectedMusicView):
    """View hiển thị 5 kết quả tìm kiếm kèm nút Phát ngay bài #1."""

    def __init__(self, session: "GuildVoiceSession", results: list[dict], requester, channel):
        super().__init__(timeout=60.0)
        self.session = session
        self.results = results
        self.requester = requester
        self.channel = channel
        self.add_item(SearchResultSelect(session, results, requester, channel))

    @discord.ui.button(label="Phát ngay #1", emoji="▶️", style=discord.ButtonStyle.success, row=1)
    async def play_first(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        chosen = self.results[0]
        await interaction.edit_original_response(
            content=f"⏳ Đang tải: **`{chosen['title']}`**...",
            embed=None,
            view=None,
        )
        await self.session.enqueue_and_play_song(
            chosen.get("webpage_url") or chosen.get("title"),
            requester=self.requester,
            channel=self.channel,
            status_msg=interaction.message,
            keep_status_on_start=True,
        )

    @discord.ui.button(emoji="✖️", style=discord.ButtonStyle.secondary, row=1)
    async def cancel_search(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content="❌ Đã hủy tìm kiếm.", embed=None, view=None)
