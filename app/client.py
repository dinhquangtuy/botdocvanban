"""Khởi tạo Discord Client, đồng bộ Slash Commands (/), lắng nghe sự kiện Gateway / Tin nhắn / Voice."""

import asyncio
import logging
import signal
import socket

import aiohttp
import discord

from app.commands import BotCommandController, build_unknown_command_hint
from app.config import Config, logger
from app.responder import resolve_member_voice_channel
from app.session import VoiceManager
from app.tts import clean_text_for_tts


def load_opus_if_needed() -> None:
    """Tự động nạp libopus cho Android Termux hoặc Linux nếu chưa nạp."""
    if discord.opus.is_loaded():
        return
    for opus_lib in (
        "/data/data/com.termux/files/usr/lib/libopus.so",
        "libopus.so.0",
        "libopus.so",
    ):
        try:
            discord.opus.load_opus(opus_lib)
            logger.info(f"Đã nạp thành công thư viện âm thanh Opus: {opus_lib}")
            break
        except Exception:
            pass


load_opus_if_needed()

# Giới hạn tối đa 100 tin nhắn trong RAM và tắt members/presences để tiết kiệm bộ nhớ Termux
intents = discord.Intents.default()
intents.message_content = True
intents.guilds = True
intents.voice_states = True

client = discord.Client(intents=intents, max_messages=100)
voice_manager = VoiceManager(client)
command_controller = BotCommandController(client, lambda: voice_manager)
tree = command_controller.tree
_synced_guild_ids: set[int] = set()


def _capture_gateway_dns_failure(record: logging.LogRecord) -> bool:
    """Ghi nhận lỗi không phân giải được DNS khi Main Gateway thử kết nối lại."""
    if record.funcName == "connect" and record.exc_info:
        error = record.exc_info[1]
        dns_error = error.os_error if isinstance(error, aiohttp.ClientConnectorError) else error
        if isinstance(dns_error, socket.gaierror):
            voice_manager.record_gateway_dns_failure(type(error).__name__)
    return True


logging.getLogger("discord.client").addFilter(_capture_gateway_dns_failure)


async def sync_guild_commands(guild: discord.Guild) -> None:
    """Đồng bộ Slash Commands (/) theo từng server để hiện khung gợi ý tiếng Việt tức thì."""
    if guild.id in _synced_guild_ids:
        return
    try:
        tree.copy_global_to(guild=guild)
        await tree.sync(guild=guild)
        _synced_guild_ids.add(guild.id)
        logger.info(f"[{guild.name}] Đã đồng bộ bảng gợi ý lệnh Slash (/) tiếng Việt.")
    except discord.Forbidden:
        _synced_guild_ids.add(guild.id)
        app_id = getattr(client.user, "id", None)
        invite_hint = (
            discord.utils.oauth_url(
                app_id,
                permissions=discord.Permissions(3147776),
                scopes=("bot", "applications.commands"),
            )
            if app_id
            else "cấp thêm quyền applications.commands trong OAuth2 URL Generator"
        )
        logger.warning(
            "[%s] Chưa đồng bộ được lệnh '/' vì bot thiếu quyền 'applications.commands'. "
            "Các lệnh '!' vẫn dùng bình thường; để bật khung gợi ý '/', hãy mở link cấp quyền: %s",
            guild.name,
            invite_hint,
        )
    except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
        logger.warning("[%s] Tạm thời chưa đồng bộ được lệnh Slash (/): %s", guild.name, exc)


@client.event
async def on_ready():
    """Sự kiện khi bot kết nối thành công tới Discord."""
    logger.info("=" * 60)
    logger.info(f"BOT ĐÃ ĐĂNG NHẬP THÀNH CÔNG: {client.user} (ID: {client.user.id})")
    logger.info(f"- Kênh đọc văn bản (TTS): {Config.TARGET_TEXT_CHANNEL_ID}")
    if Config.TARGET_MUSIC_CHANNEL_ID != 0:
        logger.info(f"- Kênh điều khiển nhạc riêng: {Config.TARGET_MUSIC_CHANNEL_ID}")
    else:
        logger.info("- Kênh điều khiển nhạc: Dùng chung với kênh đọc văn bản (chưa đặt TARGET_MUSIC_CHANNEL_ID)")
    logger.info(
        f"- Giới hạn ký tự: {'Không giới hạn' if Config.MAX_MESSAGE_LENGTH <= 0 else f'{Config.MAX_MESSAGE_LENGTH} ký tự'}"
    )
    logger.info(
        f"- Giọng đọc TTS: {Config.TTS_ENGINE.upper()} ({Config.EDGE_VOICE if Config.TTS_ENGINE == 'edge' else Config.TTS_LANG})"
    )
    logger.info(f"- Dịch Teencode: {'BẬT' if Config.ENABLE_TEENCODE_NORMALIZER else 'TẮT'}")
    logger.info("- Hệ thống gợi ý lệnh Slash (/) tiếng Việt: BẬT")
    logger.info(f"- Danh sách cho phép (Whitelist): {len(Config.ALLOWED_USER_IDS)} người dùng")
    voice_manager.gateway_ready()
    for guild in list(client.guilds):
        await sync_guild_commands(guild)
    logger.info("=" * 60)
    logger.info("Bot đã sẵn sàng phục vụ! Gõ '/' trên Discord để xem gợi ý lệnh tiếng Việt.")


@client.event
async def on_message(message: discord.Message):
    """Lắng nghe tin nhắn đọc TTS và tương thích lệnh ! trên từng Server."""
    if message.author.bot or not message.guild:
        return

    if Config.ALLOWED_USER_IDS and message.author.id not in Config.ALLOWED_USER_IDS:
        logger.debug(f"Bỏ qua tin nhắn từ {message.author}: không nằm trong danh sách được phép.")
        return

    raw_content = message.content.strip()
    is_command = raw_content.startswith("!")

    # Các lệnh toàn cục (!, !help, !voice, !set*, !limit, !teencode) dùng được ở mọi kênh.
    if is_command and await command_controller.handle_global_prefix_command(message, raw_content):
        return

    g_cfg = Config.get_guild_config(message.guild.id)
    read_cid = g_cfg["read_channel_id"]
    music_cid = g_cfg["music_channel_id"]

    if music_cid != 0 and music_cid != read_cid:
        if message.channel.id == music_cid:
            if is_command:
                logger.info(f"[{message.guild.name}] Nhận lệnh nhạc từ [{message.author.display_name}]: {raw_content}")
                await command_controller.handle_music_or_unknown_prefix(message, raw_content)
            return

        if read_cid != 0 and message.channel.id != read_cid:
            return

        if is_command:
            known_music_heads = {
                "!play", "!p", "!seek", "!tua", "!skip", "!s", "!next",
                "!stop", "!pause", "!resume", "!vol", "!volume", "!v",
                "!loop", "!repeat", "!autoplay", "!ap", "!queue", "!q", "!np", "!nowplaying",
            }
            head = raw_content.split(maxsplit=1)[0].lower()
            try:
                if head in known_music_heads:
                    await message.reply(
                        f"🎵 Vui lòng sang kênh <#{music_cid}> để dùng lệnh phát nhạc nhé! Kênh này chỉ dùng để đọc chữ.",
                        delete_after=5.0,
                    )
                else:
                    await message.reply(build_unknown_command_hint(raw_content), delete_after=10.0)
            except Exception:
                pass
            return
    else:
        if read_cid != 0 and message.channel.id != read_cid:
            return
        if is_command:
            logger.info(f"[{message.guild.name}] Nhận lệnh từ [{message.author.display_name}]: {raw_content}")
            await command_controller.handle_music_or_unknown_prefix(message, raw_content)
            return

    tts_text = clean_text_for_tts(message.clean_content)
    if not tts_text:
        return

    user_voice = resolve_member_voice_channel(message.guild, message.author)
    if user_voice is None:
        if Config.REQUIRE_USER_IN_VOICE or g_cfg["voice_channel_id"] == 0:
            logger.debug(f"Bỏ qua tin từ [{message.author.display_name}]: người gửi chưa vào phòng voice nào.")
            if Config.NOTIFY_WHEN_NOT_IN_VOICE:
                try:
                    await message.reply(
                        "Bạn cần vào một phòng Voice bất kỳ để bot nhảy vào đọc tin nhắn nhé!",
                        delete_after=5.0,
                    )
                except Exception:
                    pass
            return

    logger.info(f"[{message.guild.name}] Đọc tin từ [{message.author.display_name}]: {tts_text[:40]}...")
    await voice_manager.handle_message(message, tts_text)


@client.event
async def on_resumed():
    logger.info("Discord Main Gateway đã RESUME kết nối thành công.")
    voice_manager.gateway_ready()


@client.event
async def on_disconnect():
    voice_manager.gateway_disconnected()


@client.event
async def on_guild_available(guild: discord.Guild):
    voice_manager.wake_voice_monitor(guild)


@client.event
async def on_guild_join(guild: discord.Guild):
    voice_manager.wake_voice_monitor(guild)
    await sync_guild_commands(guild)


@client.event
async def on_guild_remove(guild: discord.Guild):
    _synced_guild_ids.discard(guild.id)
    await voice_manager.remove_guild(guild)


@client.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    """Theo dõi thay đổi trạng thái Voice để ghi nhận nguyên nhân rời phòng và đánh thức bộ giám sát 24/7."""
    if client.user is not None and member.id == client.user.id and before.channel != after.channel:
        if before.channel is not None and after.channel is None:
            session = voice_manager.get_session(member.guild)
            reason = session.connection.consume_disconnect_reason()
            expected_leave = session.connection.consume_expected_leave()
            if reason is None:
                if expected_leave:
                    voice_manager.wake_voice_monitor(member.guild)
                    return
                reason = (
                    "chưa có mã đóng từ Voice WS (có thể do mất phiên Main Gateway "
                    "hoặc thao tác ngắt thủ công trên Discord, ping: N/A)"
                )
                session.connection.record_disconnect(reason)
                session.connection.consume_disconnect_reason()
            logger.warning(
                "[%s] Bot đã rời phòng Voice [%s] — Nguyên nhân: %s",
                member.guild.name,
                before.channel.name,
                reason,
            )
        elif before.channel is not None and after.channel is not None:
            logger.info(
                "[%s] Bot chuyển phòng Voice: [%s] -> [%s]",
                member.guild.name,
                before.channel.name,
                after.channel.name,
            )
        voice_manager.wake_voice_monitor(member.guild)


async def run_client() -> int:
    """Chạy Discord Gateway và dọn sạch các phiên Voice khi thoát."""
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    def signal_handler():
        logger.info("Nhận tín hiệu dừng từ người dùng (Ctrl+C hoặc SIGTERM), đang tắt bot an toàn...")
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, signal_handler)
        except (NotImplementedError, AttributeError):
            pass

    exit_code = 0
    bot_task = asyncio.create_task(client.start(Config.DISCORD_TOKEN))
    stop_task = asyncio.create_task(stop_event.wait())

    try:
        done, _ = await asyncio.wait([bot_task, stop_task], return_when=asyncio.FIRST_COMPLETED)

        if not stop_event.is_set():
            exit_code = 1
            if bot_task in done and not bot_task.cancelled():
                exc = bot_task.exception()
                if exc:
                    logger.error(f"Bot bị dừng bất thường do lỗi: {exc}", exc_info=exc)
                else:
                    logger.warning("Bot bị ngắt kết nối gateway Discord ngoài ý muốn.")
    except Exception as e:
        logger.error(f"Lỗi ngoại lệ trong quá trình chạy bot: {e}", exc_info=True)
        exit_code = 1
    finally:
        stop_task.cancel()
        try:
            await voice_manager.shutdown_all()
        finally:
            try:
                if not client.is_closed():
                    await client.close()
            finally:
                bot_task.cancel()
                await asyncio.gather(bot_task, stop_task, return_exceptions=True)
        logger.info("Bot đã được đóng an toàn.")
    return exit_code
