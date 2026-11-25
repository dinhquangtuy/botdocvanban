"""Danh mục lệnh tiếng Việt, đăng ký Slash Commands (/) và xử lý tương thích/gợi ý lệnh (!)."""

from dataclasses import dataclass
from difflib import get_close_matches
from typing import Literal

import discord
from discord import app_commands

from app.config import Config, logger
from app.responder import CommandResponder, ensure_responder, resolve_member_voice_channel
from app.session import VoiceManager


@dataclass(frozen=True)
class CommandSpec:
    slash: str
    syntax: str
    category: str
    description: str
    bang_aliases: tuple[str, ...] = ()
    is_global: bool = False


COMMAND_CATALOG: tuple[CommandSpec, ...] = (
    # --- Nhóm Chẩn đoán & Trợ giúp (dùng được ở mọi kênh) ---
    CommandSpec(
        slash="help",
        syntax="/help",
        category="Chẩn đoán & Trợ giúp",
        description="Xem bảng tổng hợp toàn bộ lệnh và hướng dẫn sử dụng tiếng Việt",
        bang_aliases=("!help", "!h"),
        is_global=True,
    ),
    CommandSpec(
        slash="voice",
        syntax="/voice",
        category="Chẩn đoán & Trợ giúp",
        description="Kiểm tra kết nối Voice 24/7, độ trễ mạng và lý do ngắt gần nhất",
        bang_aliases=("!voice", "!status", "!ping"),
        is_global=True,
    ),
    CommandSpec(
        slash="ping",
        syntax="/ping",
        category="Chẩn đoán & Trợ giúp",
        description="Xem nhanh độ trễ mạng và trạng thái kết nối Voice 24/7 hiện tại",
        bang_aliases=(),
        is_global=True,
    ),
    # --- Nhóm Cấu hình Server (dùng được ở mọi kênh) ---
    CommandSpec(
        slash="set",
        syntax="/set",
        category="Cấu hình Server",
        description="Xem cấu hình kênh đọc TTS, kênh nhạc và phòng chờ 24/7 của server",
        bang_aliases=("!set",),
        is_global=True,
    ),
    CommandSpec(
        slash="setread",
        syntax="/setread",
        category="Cấu hình Server",
        description="Đặt kênh văn bản hiện tại làm Kênh Đọc Văn Bản (TTS) của server",
        bang_aliases=("!setread", "!settts", "!setdoc", "!set read", "!set text", "!set tts"),
        is_global=True,
    ),
    CommandSpec(
        slash="setmusic",
        syntax="/setmusic",
        category="Cấu hình Server",
        description="Đặt kênh văn bản hiện tại làm Kênh Điều Khiển Nhạc riêng của server",
        bang_aliases=("!setmusic", "!setnhac", "!set music", "!set nhac"),
        is_global=True,
    ),
    CommandSpec(
        slash="setvoice",
        syntax="/setvoice",
        category="Cấu hình Server",
        description="Đặt phòng Voice bạn đang ngồi làm Phòng Chờ 24/7 cố định của server",
        bang_aliases=("!setvoice", "!set voice", "!setroom"),
        is_global=True,
    ),
    CommandSpec(
        slash="limit",
        syntax="/limit [số_ký_tự]",
        category="Cấu hình Server",
        description="Xem hoặc đặt giới hạn số ký tự đọc tin nhắn TTS (0 = không giới hạn)",
        bang_aliases=("!limit", "!setlimit"),
        is_global=True,
    ),
    CommandSpec(
        slash="teencode",
        syntax="/teencode [on|off]",
        category="Cấu hình Server",
        description="Xem hoặc bật/tắt tự động dịch từ viết tắt và Teencode tiếng Việt",
        bang_aliases=("!teencode", "!setteencode"),
        is_global=True,
    ),
    # --- Nhóm Phát nhạc YouTube Music ---
    CommandSpec(
        slash="play",
        syntax="/play <tên bài hoặc link>",
        category="Phát nhạc YouTube",
        description="Tìm chọn 5 bài hát trên YouTube hoặc nạp link bài hát / Playlist",
        bang_aliases=("!play",),
    ),
    CommandSpec(
        slash="p",
        syntax="/p <tên bài hoặc link>",
        category="Phát nhạc YouTube",
        description="Phát thẳng bài hát đầu tiên tìm được trên YouTube không qua bảng chọn",
        bang_aliases=("!p",),
    ),
    CommandSpec(
        slash="seek",
        syntax="/seek <phút:giây>",
        category="Phát nhạc YouTube",
        description="Tua bài hát đang phát tới mốc thời gian bất kỳ (ví dụ: 1:30)",
        bang_aliases=("!seek", "!tua"),
    ),
    CommandSpec(
        slash="vol",
        syntax="/vol [5-150]",
        category="Phát nhạc YouTube",
        description="Xem hoặc điều chỉnh âm lượng phát nhạc từ 5% đến 150%",
        bang_aliases=("!vol", "!volume", "!v"),
    ),
    CommandSpec(
        slash="pause",
        syntax="/pause",
        category="Phát nhạc YouTube",
        description="Tạm dừng bài hát đang phát",
        bang_aliases=("!pause",),
    ),
    CommandSpec(
        slash="resume",
        syntax="/resume",
        category="Phát nhạc YouTube",
        description="Tiếp tục phát bài hát đang tạm dừng",
        bang_aliases=("!resume",),
    ),
    CommandSpec(
        slash="skip",
        syntax="/skip",
        category="Phát nhạc YouTube",
        description="Bỏ qua bài hát hiện tại để chuyển sang bài kế tiếp",
        bang_aliases=("!skip", "!s", "!next"),
    ),
    CommandSpec(
        slash="stop",
        syntax="/stop",
        category="Phát nhạc YouTube",
        description="Dừng phát nhạc và xóa sạch toàn bộ danh sách chờ",
        bang_aliases=("!stop",),
    ),
    CommandSpec(
        slash="loop",
        syntax="/loop",
        category="Phát nhạc YouTube",
        description="Bật hoặc tắt chế độ lặp lại bài hát hiện tại",
        bang_aliases=("!loop", "!repeat"),
    ),
    CommandSpec(
        slash="autoplay",
        syntax="/autoplay",
        category="Phát nhạc YouTube",
        description="Bật hoặc tắt tự động phát nhạc liên quan (YouTube Radio Mix)",
        bang_aliases=("!autoplay", "!ap"),
    ),
    CommandSpec(
        slash="queue",
        syntax="/queue",
        category="Phát nhạc YouTube",
        description="Mở lại bảng điều khiển phát nhạc và quản lý danh sách chờ",
        bang_aliases=("!queue", "!q", "!np", "!nowplaying"),
    ),
)

GLOBAL_SLASH_NAMES = frozenset(spec.slash for spec in COMMAND_CATALOG if spec.is_global)
MUSIC_SLASH_NAMES = frozenset(spec.slash for spec in COMMAND_CATALOG if not spec.is_global)


def build_help_text() -> str:
    """Sinh bảng hướng dẫn tiếng Việt đầy đủ từ danh mục lệnh duy nhất."""
    sections: dict[str, list[str]] = {}
    for spec in COMMAND_CATALOG:
        if spec.slash == "ping":
            continue
        sections.setdefault(spec.category, []).append(f"• `{spec.syntax}` : {spec.description}")

    blocks = [
        "📖 **DANH SÁCH LỆNH DISCORD BOT (TIẾNG VIỆT)**\n"
        "💡 *Mẹo: Gõ dấu **`/`** trên thanh chat để Discord tự bật khung gợi ý lệnh & mô tả tiếng Việt!*"
    ]
    for category, lines in sections.items():
        blocks.append(f"\n**🔹 {category}:**\n" + "\n".join(lines))
    return "\n".join(blocks)


def build_unknown_command_hint(raw_cmd: str) -> str:
    """Gợi ý các lệnh gần giống kèm mô tả tiếng Việt khi người dùng gõ nhầm lệnh !"""
    token = raw_cmd.strip().split()[0].lower().lstrip("!/")
    lookup: dict[str, CommandSpec] = {}
    for spec in COMMAND_CATALOG:
        lookup[spec.slash] = spec
        for alias in spec.bang_aliases:
            clean_alias = alias.lstrip("!").split()[0]
            lookup.setdefault(clean_alias, spec)

    matches = get_close_matches(token, list(lookup.keys()), n=3, cutoff=0.45)
    seen: list[CommandSpec] = []
    for key in matches:
        spec = lookup[key]
        if spec not in seen:
            seen.append(spec)

    if seen:
        suggestions = "\n".join(f"• `{spec.syntax}` — {spec.description}" for spec in seen)
        return (
            f"❓ Không nhận diện được lệnh `{raw_cmd.split()[0]}`. Có phải bạn muốn dùng:\n"
            f"{suggestions}\n"
            "💡 *Gõ dấu **`/`** trên ô chat để chọn lệnh có gợi ý trực tiếp, hoặc gõ `/help` để xem tất cả.*"
        )

    return (
        f"❓ Không rõ lệnh `{raw_cmd.split()[0]}`.\n"
        "💡 *Hãy gõ dấu **`/`** trên thanh chat để hiện danh sách gợi ý lệnh tiếng Việt, hoặc dùng `/help` (`!help`).*"
    )


class BotCommandTree(app_commands.CommandTree):
    """Kiểm tra quyền truy cập (whitelist) và phân kênh nhạc riêng tập trung cho mọi Slash Command."""

    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        if interaction.guild is None:
            await interaction.response.send_message(
                "⚠️ Bot chỉ nhận lệnh bên trong máy chủ (Server).",
                ephemeral=True,
            )
            return False

        if Config.ALLOWED_USER_IDS and interaction.user.id not in Config.ALLOWED_USER_IDS:
            await interaction.response.send_message(
                "⛔ Bạn không nằm trong danh sách được phép sử dụng bot.",
                ephemeral=True,
            )
            return False

        cmd_name = getattr(interaction.command, "name", "")
        if cmd_name in MUSIC_SLASH_NAMES:
            g_cfg = Config.get_guild_config(interaction.guild.id)
            read_cid = g_cfg["read_channel_id"]
            music_cid = g_cfg["music_channel_id"]
            channel_id = getattr(interaction, "channel_id", None) or getattr(
                getattr(interaction, "channel", None), "id", 0
            )
            if music_cid != 0 and music_cid != read_cid and channel_id != music_cid:
                await interaction.response.send_message(
                    f"🎵 Vui lòng sang kênh <#{music_cid}> để dùng lệnh phát nhạc nhé! Kênh này chỉ dùng để đọc chữ.",
                    ephemeral=True,
                )
                return False

        return True

    async def on_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        if isinstance(error, app_commands.CheckFailure):
            return
        logger.exception("Lỗi khi xử lý Slash Command /%s:", getattr(interaction.command, "name", "?"), exc_info=error)
        responder = CommandResponder.from_interaction(interaction)
        try:
            await responder.reply("❌ Đã xảy ra lỗi khi thực hiện lệnh. Vui lòng thử lại sau.", ephemeral=True)
        except Exception:
            pass


class BotCommandController:
    """Điều phối thống nhất cả Slash Commands (/) và các lệnh văn bản (!) tương thích ngược."""

    def __init__(self, client: discord.Client, voice_manager):
        self.client = client
        self._voice_manager_ref = voice_manager
        self.tree = BotCommandTree(client)
        self._register_slash_commands()

    @property
    def voice_manager(self) -> VoiceManager:
        ref = self._voice_manager_ref
        return ref() if callable(ref) else ref

    # =========================================================================
    # NGHIỆP VỤ CẤU HÌNH DÙNG CHUNG CHO CẢ / VÀ !
    # =========================================================================
    async def execute_help(self, target) -> None:
        responder = ensure_responder(target)
        await responder.reply(build_help_text(), ephemeral=responder.is_interaction)

    async def execute_limit(self, target, raw_arg: str | None = None) -> None:
        responder = ensure_responder(target)
        guild = responder.guild
        sub = (raw_arg or "").strip().lower()
        if sub in ("0", "none", "off", "khong", "ko", "unlimited"):
            Config.update_config_key("MAX_MESSAGE_LENGTH", "0")
            logger.info(f"[{guild.name}] Đã đặt giới hạn tin nhắn: KHÔNG GIỚI HẠN bởi {responder.user.display_name}")
            await responder.reply(
                "✅ **Đã tắt giới hạn độ dài tin nhắn (KHÔNG GIỚI HẠN)!**\n"
                "• Từ bây giờ bot sẽ đọc toàn bộ nội dung tin nhắn, không giới hạn số lượng từ hay ký tự."
            )
            return
        if sub.isdigit():
            val = int(sub)
            Config.update_config_key("MAX_MESSAGE_LENGTH", str(val))
            logger.info(f"[{guild.name}] Đã đặt giới hạn tin nhắn: {val} ký tự bởi {responder.user.display_name}")
            await responder.reply(
                f"✅ **Đã đặt giới hạn độ dài tin nhắn:** `{val}` ký tự!\n"
                f"• Tin nhắn dài hơn {val} ký tự sẽ được cắt ngắn gọn khi đọc."
            )
            return

        cur = (
            "Không giới hạn (đọc hết toàn bộ tin nhắn)"
            if Config.MAX_MESSAGE_LENGTH <= 0
            else f"{Config.MAX_MESSAGE_LENGTH} ký tự"
        )
        await responder.reply(
            f"📏 **Giới hạn độ dài tin nhắn hiện tại:** **{cur}**\n"
            "• Dùng `/limit 0` để đọc **không giới hạn** số từ/ký tự.\n"
            "• Dùng `/limit <số>` (ví dụ: `/limit 500`) để đặt giới hạn theo số ký tự."
        )

    async def execute_teencode(self, target, raw_arg: str | None = None) -> None:
        responder = ensure_responder(target)
        guild = responder.guild
        sub = (raw_arg or "").strip().lower()
        if sub in ("off", "tat", "0", "false"):
            Config.update_config_key("ENABLE_TEENCODE_NORMALIZER", "false")
            logger.info(f"[{guild.name}] Đã TẮT dịch teencode bởi {responder.user.display_name}")
            await responder.reply(
                "✅ **Đã TẮT bộ dịch Teencode!**\n"
                "• Từ bây giờ bot sẽ **đọc nguyên văn** từng chữ người nhắn viết, không tự động chuyển đổi từ viết tắt nữa."
            )
            return
        if sub in ("on", "bat", "1", "true"):
            Config.update_config_key("ENABLE_TEENCODE_NORMALIZER", "true")
            logger.info(f"[{guild.name}] Đã BẬT dịch teencode bởi {responder.user.display_name}")
            await responder.reply(
                "✅ **Đã BẬT bộ dịch Teencode!**\n"
                "• Bot sẽ tự động chuyển đổi từ viết tắt và teencode tiếng Việt thành từ chuẩn khi đọc."
            )
            return

        status_text = (
            "**BẬT** (Tự dịch teencode)"
            if Config.ENABLE_TEENCODE_NORMALIZER
            else "**TẮT** (Đọc nguyên văn người nhắn viết)"
        )
        await responder.reply(
            f"📝 **Trạng thái dịch Teencode hiện tại:** {status_text}\n"
            "• Dùng `/teencode off` để tắt (đọc nguyên văn người nhắn viết).\n"
            "• Dùng `/teencode on` để bật dịch teencode."
        )

    async def execute_setread(self, target) -> None:
        responder = ensure_responder(target)
        guild = responder.guild
        g_cfg = Config.get_guild_config(guild.id)
        old_cid = g_cfg["read_channel_id"]
        cid = responder.channel.id
        Config.set_guild_channel(guild.id, guild.name, "read_channel_id", cid)
        logger.info(f"[Server: {guild.name}] Đã đổi Kênh Đọc Văn Bản (TTS) -> #{responder.channel.name} ({cid})")
        old_note = f" (Đã ngừng đọc ở kênh cũ <#{old_cid}>)" if (old_cid and old_cid != cid) else ""
        await responder.reply(
            f"✅ **Đã chuyển Kênh Đọc Văn Bản (TTS) sang <#{cid}>!{old_note}**\n"
            "• Bạn nhắn chữ ở kênh này ➔ Bạn đang ngồi ở phòng Voice nào, bot sẽ **tự động nhảy sang phòng Voice đó** để đọc!\n"
            f"• *(Đã lưu riêng cho server **{guild.name}**)*"
        )

    async def execute_setmusic(self, target) -> None:
        responder = ensure_responder(target)
        guild = responder.guild
        cid = responder.channel.id
        Config.set_guild_channel(guild.id, guild.name, "music_channel_id", cid)
        logger.info(f"[Server: {guild.name}] Đã đổi Kênh Điều Khiển Nhạc -> #{responder.channel.name} ({cid})")
        await responder.reply(
            f"🎵 **Đã chuyển Kênh Điều Khiển Nhạc sang <#{cid}>!**\n"
            "• Gõ `/play`, `/p`, `/seek`, `/skip`... tại kênh này ➔ Bạn đang ngồi ở phòng Voice nào, bot sẽ **tự nhảy vào phòng đó** phát nhạc!\n"
            f"• *(Đã lưu riêng cho server **{guild.name}**)*"
        )

    async def execute_setvoice(self, target) -> None:
        responder = ensure_responder(target)
        guild = responder.guild
        user_voice = resolve_member_voice_channel(guild, responder.user)
        if not user_voice:
            await responder.reply(
                "⚠️ Bạn cần vào ngồi trong một phòng Voice trước rồi mới dùng `/setvoice` nhé!",
                ephemeral=True,
            )
            return
        vid = user_voice.id
        Config.set_guild_channel(guild.id, guild.name, "voice_channel_id", vid)
        Config.update_config_key("STAY_IN_VOICE_247", "true")
        self.voice_manager.wake_voice_monitor(guild)
        logger.info(f"[Server: {guild.name}] Đã đặt Phòng Voice 24/7 -> [{user_voice.name}] ({vid})")
        await responder.reply(
            f"🔊 **Đã đặt `{user_voice.name}` (<#{vid}>) làm Phòng Chờ 24/7 của server `{guild.name}`!**\n"
            "• Khi có người nhắn ở phòng Voice khác, bot vẫn tự nhảy sang phục vụ; khi phòng đó vắng người, bot tự quay về phòng 24/7 này."
        )

    async def execute_show_settings(self, target) -> None:
        responder = ensure_responder(target)
        guild = responder.guild
        g_cfg = Config.get_guild_config(guild.id)
        read_ch = f"<#{g_cfg['read_channel_id']}>" if g_cfg["read_channel_id"] else "*Chưa đặt*"
        music_ch = (
            f"<#{g_cfg['music_channel_id']}>"
            if g_cfg["music_channel_id"]
            else f"*Dùng chung với kênh đọc chữ ({read_ch})*"
        )
        voice_ch = f"<#{g_cfg['voice_channel_id']}>" if g_cfg["voice_channel_id"] else "*Tự động theo người nhắn*"
        teencode_status = (
            "BẬT (Tự dịch teencode)"
            if Config.ENABLE_TEENCODE_NORMALIZER
            else "TẮT (Đọc nguyên văn người nhắn viết)"
        )
        limit_status = (
            "Không giới hạn (đọc hết tin nhắn)"
            if Config.MAX_MESSAGE_LENGTH <= 0
            else f"{Config.MAX_MESSAGE_LENGTH} ký tự"
        )
        await responder.reply(
            f"⚙️ **CẤU HÌNH CỦA SERVER `{guild.name}`:**\n"
            f"• 🗣️ **Kênh Đọc Văn Bản (TTS):** {read_ch}\n"
            f"• 🎵 **Kênh Điều Khiển Nhạc:** {music_ch}\n"
            f"• 🔊 **Phòng Chờ Voice 24/7:** {voice_ch}\n"
            f"• 📝 **Dịch Teencode:** {teencode_status}\n"
            f"• 📏 **Giới hạn độ dài:** {limit_status}\n"
            "• 🏃 **Tự nhảy theo phòng Voice của người nhắn:** **BẬT**\n\n"
            "💡 **Lệnh đổi cấu hình nhanh (gõ `/` để hiện gợi ý):**\n"
            "• `/setread` : Chuyển kênh đọc văn bản sang kênh hiện tại\n"
            "• `/setmusic` : Chuyển kênh điều khiển nhạc sang kênh hiện tại\n"
            "• `/setvoice` : Đặt phòng Voice bạn đang ngồi làm phòng chờ 24/7\n"
            "• `/limit` : Đặt giới hạn số ký tự đọc (`0` = không giới hạn)\n"
            "• `/teencode` : Bật/tắt tự động dịch teencode tiếng Việt\n"
            "• `/voice` : Xem trạng thái kết nối Voice 24/7 & lý do ngắt gần nhất"
        )

    # =========================================================================
    # ĐĂNG KÝ SLASH COMMANDS (/) TIẾNG VIỆT
    # =========================================================================
    def _register_slash_commands(self) -> None:
        tree = self.tree

        @tree.command(name="help", description="Xem bảng tổng hợp toàn bộ lệnh và hướng dẫn sử dụng tiếng Việt")
        async def slash_help(interaction: discord.Interaction):
            await self.execute_help(interaction)

        @tree.command(name="voice", description="Kiểm tra kết nối Voice 24/7, độ trễ mạng và lý do ngắt gần nhất")
        async def slash_voice(interaction: discord.Interaction):
            await self.voice_manager.show_voice_status(interaction)

        @tree.command(name="ping", description="Xem nhanh độ trễ mạng và trạng thái kết nối Voice 24/7 hiện tại")
        async def slash_ping(interaction: discord.Interaction):
            await self.voice_manager.show_voice_status(interaction)

        @tree.command(name="set", description="Xem cấu hình kênh đọc TTS, kênh nhạc và phòng chờ 24/7 của server")
        async def slash_set(interaction: discord.Interaction):
            await self.execute_show_settings(interaction)

        @tree.command(name="setread", description="Đặt kênh văn bản hiện tại làm Kênh Đọc Văn Bản (TTS) của server")
        async def slash_setread(interaction: discord.Interaction):
            await self.execute_setread(interaction)

        @tree.command(name="setmusic", description="Đặt kênh văn bản hiện tại làm Kênh Điều Khiển Nhạc riêng của server")
        async def slash_setmusic(interaction: discord.Interaction):
            await self.execute_setmusic(interaction)

        @tree.command(name="setvoice", description="Đặt phòng Voice bạn đang ngồi làm Phòng Chờ 24/7 cố định của server")
        async def slash_setvoice(interaction: discord.Interaction):
            await self.execute_setvoice(interaction)

        @tree.command(name="limit", description="Xem hoặc đặt giới hạn số ký tự đọc tin nhắn TTS (0 = không giới hạn)")
        @app_commands.describe(so_ky_tu="Số ký tự tối đa muốn đọc (nhập 0 để đọc hết không giới hạn)")
        async def slash_limit(
            interaction: discord.Interaction,
            so_ky_tu: app_commands.Range[int, 0, 4000] | None = None,
        ):
            raw = str(so_ky_tu) if so_ky_tu is not None else ""
            await self.execute_limit(interaction, raw)

        @tree.command(name="teencode", description="Xem hoặc bật/tắt tự động dịch từ viết tắt và Teencode tiếng Việt")
        @app_commands.describe(che_do="Chọn Bật hoặc Tắt bộ dịch Teencode tiếng Việt")
        @app_commands.choices(
            che_do=[
                app_commands.Choice(name="Bật dịch từ viết tắt & Teencode", value="on"),
                app_commands.Choice(name="Tắt (đọc nguyên văn tin nhắn)", value="off"),
            ]
        )
        async def slash_teencode(
            interaction: discord.Interaction,
            che_do: Literal["on", "off"] | None = None,
        ):
            await self.execute_teencode(interaction, che_do)

        @tree.command(name="play", description="Tìm chọn 5 bài hát trên YouTube hoặc nạp link bài hát / Playlist")
        @app_commands.describe(tu_khoa_hoac_link="Tên bài hát cần tìm (hiện 5 kết quả chọn) hoặc link YouTube / Playlist")
        async def slash_play(interaction: discord.Interaction, tu_khoa_hoac_link: str):
            session = self.voice_manager.get_session(interaction.guild)
            await session.add_music(interaction, tu_khoa_hoac_link, force_first=False)

        @tree.command(name="p", description="Phát thẳng bài hát đầu tiên tìm được trên YouTube không qua bảng chọn")
        @app_commands.describe(tu_khoa_hoac_link="Tên bài hát hoặc link YouTube muốn phát thẳng ngay lập tức")
        async def slash_p(interaction: discord.Interaction, tu_khoa_hoac_link: str):
            session = self.voice_manager.get_session(interaction.guild)
            await session.add_music(interaction, tu_khoa_hoac_link, force_first=True)

        @tree.command(name="seek", description="Tua bài hát đang phát tới mốc thời gian bất kỳ (ví dụ: 1:30)")
        @app_commands.describe(thoi_gian="Mốc thời gian cần tua tới (ví dụ: 1:30 hoặc 90)")
        async def slash_seek(interaction: discord.Interaction, thoi_gian: str):
            session = self.voice_manager.get_session(interaction.guild)
            await session.seek_command(interaction, thoi_gian)

        @tree.command(name="vol", description="Xem hoặc điều chỉnh âm lượng phát nhạc từ 5% đến 150%")
        @app_commands.describe(muc_am_luong="Mức âm lượng từ 5 đến 150% (bỏ trống để xem âm lượng hiện tại)")
        async def slash_vol(
            interaction: discord.Interaction,
            muc_am_luong: app_commands.Range[int, 5, 150] | None = None,
        ):
            session = self.voice_manager.get_session(interaction.guild)
            raw = str(muc_am_luong) if muc_am_luong is not None else ""
            await session.set_volume(interaction, raw)

        @tree.command(name="pause", description="Tạm dừng bài hát đang phát")
        async def slash_pause(interaction: discord.Interaction):
            session = self.voice_manager.get_session(interaction.guild)
            await session.pause_music(interaction)

        @tree.command(name="resume", description="Tiếp tục phát bài hát đang tạm dừng")
        async def slash_resume(interaction: discord.Interaction):
            session = self.voice_manager.get_session(interaction.guild)
            await session.resume_music(interaction)

        @tree.command(name="skip", description="Bỏ qua bài hát hiện tại để chuyển sang bài kế tiếp")
        async def slash_skip(interaction: discord.Interaction):
            session = self.voice_manager.get_session(interaction.guild)
            await session.skip_music(interaction)

        @tree.command(name="stop", description="Dừng phát nhạc và xóa sạch toàn bộ danh sách chờ")
        async def slash_stop(interaction: discord.Interaction):
            session = self.voice_manager.get_session(interaction.guild)
            await session.stop_music(interaction)

        @tree.command(name="loop", description="Bật hoặc tắt chế độ lặp lại bài hát hiện tại")
        async def slash_loop(interaction: discord.Interaction):
            session = self.voice_manager.get_session(interaction.guild)
            await session.toggle_loop(interaction)

        @tree.command(name="autoplay", description="Bật hoặc tắt tự động phát nhạc liên quan (YouTube Radio Mix)")
        async def slash_autoplay(interaction: discord.Interaction):
            session = self.voice_manager.get_session(interaction.guild)
            await session.toggle_autoplay(interaction)

        @tree.command(name="queue", description="Mở lại bảng điều khiển phát nhạc và quản lý danh sách chờ")
        async def slash_queue(interaction: discord.Interaction):
            session = self.voice_manager.get_session(interaction.guild)
            await session.show_queue(interaction)

    # =========================================================================
    # TƯƠNG THÍCH LỆNH ! & GỢI Ý LỆNH KHI GÕ ! HOẶC GÕ NHẦM
    # =========================================================================
    async def handle_global_prefix_command(self, message: discord.Message, raw_content: str) -> bool:
        """Xử lý các lệnh ! dùng được ở mọi kênh (cấu hình, chẩn đoán, trợ giúp, dấu ! đơn)."""
        lower = raw_content.lower().strip()
        if lower == "!":
            await self.execute_help(message)
            return True

        parts = lower.split(maxsplit=1)
        head = parts[0]
        arg = parts[1].strip() if len(parts) > 1 else ""

        if head in ("!help", "!h"):
            await self.execute_help(message)
            return True

        if head in ("!voice", "!status", "!ping"):
            await self.voice_manager.show_voice_status(message)
            return True

        if head in ("!limit", "!setlimit"):
            await self.execute_limit(message, arg)
            return True

        if head in ("!teencode", "!setteencode"):
            await self.execute_teencode(message, arg)
            return True

        if lower in ("!setread", "!settts", "!setdoc", "!set read", "!set text", "!set tts"):
            await self.execute_setread(message)
            return True

        if lower in ("!setmusic", "!setnhac", "!set music", "!set nhac"):
            await self.execute_setmusic(message)
            return True

        if lower in ("!setvoice", "!set voice", "!setroom"):
            await self.execute_setvoice(message)
            return True

        if lower == "!set":
            await self.execute_show_settings(message)
            return True

        return False

    async def handle_music_or_unknown_prefix(self, message: discord.Message, raw_content: str) -> None:
        """Xử lý các lệnh nhạc ! hoặc trả về gợi ý lệnh tiếng Việt gần nhất khi gõ sai."""
        parts = raw_content.strip().split(maxsplit=1)
        cmd = parts[0].lower()
        args = parts[1].strip() if len(parts) > 1 else ""
        session = self.voice_manager.get_session(message.guild)

        if cmd == "!play":
            await session.add_music(message, args, force_first=False)
        elif cmd == "!p":
            await session.add_music(message, args, force_first=True)
        elif cmd in ("!seek", "!tua"):
            await session.seek_command(message, args)
        elif cmd in ("!skip", "!s", "!next"):
            await session.skip_music(message)
        elif cmd == "!stop":
            await session.stop_music(message)
        elif cmd == "!pause":
            await session.pause_music(message)
        elif cmd == "!resume":
            await session.resume_music(message)
        elif cmd in ("!vol", "!volume", "!v"):
            await session.set_volume(message, args)
        elif cmd in ("!loop", "!repeat"):
            await session.toggle_loop(message)
        elif cmd in ("!autoplay", "!ap"):
            await session.toggle_autoplay(message)
        elif cmd in ("!queue", "!q"):
            await session.show_queue(message)
        elif cmd in ("!np", "!nowplaying"):
            await session.now_playing(message)
        else:
            await message.reply(build_unknown_command_hint(raw_content), delete_after=15.0)
