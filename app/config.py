"""
Module quản lý cấu hình và thiết lập hệ thống ghi log.
Tương thích hoàn toàn với Python 3.10+ trên Android Termux.
Tối ưu hóa dung lượng log tối đa, chống tràn bộ nhớ điện thoại.
"""

import json
import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from dotenv import load_dotenv

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_FILE = os.path.join(ROOT_DIR, ".env")
GUILD_SETTINGS_FILE = os.path.join(ROOT_DIR, "guild_settings.json")

# Tải biến môi trường từ file .env ở thư mục gốc dự án (nếu có)
load_dotenv(ENV_FILE)


class Config:
    DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip()

    # ID kênh văn bản chỉ để đọc TTS
    _target_channel = os.getenv("TARGET_TEXT_CHANNEL_ID", "0").strip()
    try:
        TARGET_TEXT_CHANNEL_ID = int(_target_channel)
    except ValueError:
        TARGET_TEXT_CHANNEL_ID = 0

    # ID kênh văn bản riêng chuyên nhận lệnh phát nhạc (/play, /skip, UI nhạc...)
    _music_channel = os.getenv("TARGET_MUSIC_CHANNEL_ID", "0").strip()
    try:
        TARGET_MUSIC_CHANNEL_ID = int(_music_channel)
    except ValueError:
        TARGET_MUSIC_CHANNEL_ID = 0

    # Danh sách ID người dùng được phép (whitelist)
    _allowed_raw = os.getenv("ALLOWED_USER_IDS", "").strip()
    ALLOWED_USER_IDS: set[int] = set()
    if _allowed_raw:
        for uid in _allowed_raw.split(","):
            uid = uid.strip()
            if uid.isdigit():
                ALLOWED_USER_IDS.add(int(uid))

    # Giới hạn ký tự tin nhắn (0 hoặc âm = không giới hạn số từ/ký tự)
    try:
        MAX_MESSAGE_LENGTH = int(os.getenv("MAX_MESSAGE_LENGTH", "0"))
    except ValueError:
        MAX_MESSAGE_LENGTH = 0

    # Cho phép chuyển voice room khi người dùng ở phòng khác
    ALLOW_SWITCH_CHANNEL = os.getenv("ALLOW_SWITCH_CHANNEL", "true").lower() in ("true", "1", "yes")

    # =========================================================================
    # CHẾ ĐỘ TREO PHÒNG 24/7
    # =========================================================================
    STAY_IN_VOICE_247 = os.getenv("STAY_IN_VOICE_247", "false").lower() in ("true", "1", "yes")

    _voice_channel = os.getenv("TARGET_VOICE_CHANNEL_ID", "0").strip()
    try:
        TARGET_VOICE_CHANNEL_ID = int(_voice_channel)
    except ValueError:
        TARGET_VOICE_CHANNEL_ID = 0

    REQUIRE_USER_IN_VOICE = os.getenv("REQUIRE_USER_IN_VOICE", "true").lower() in ("true", "1", "yes")
    NOTIFY_WHEN_NOT_IN_VOICE = os.getenv("NOTIFY_WHEN_NOT_IN_VOICE", "false").lower() in ("true", "1", "yes")

    try:
        AUTO_DISCONNECT_SECONDS = int(os.getenv("AUTO_DISCONNECT_SECONDS", "180"))
    except ValueError:
        AUTO_DISCONNECT_SECONDS = 180

    # =========================================================================
    # CẤU HÌNH BỘ GIỌNG ĐỌC (TTS ENGINE) & TEENCODE
    # =========================================================================
    TTS_ENGINE = os.getenv("TTS_ENGINE", "gtts").lower().strip()
    EDGE_VOICE = os.getenv("EDGE_VOICE", "vi-VN-HoaiMyNeural").strip()
    EDGE_RATE = os.getenv("EDGE_RATE", "+10%").strip()
    TTS_LANG = os.getenv("TTS_LANG", "vi").strip()
    ENABLE_TEENCODE_NORMALIZER = os.getenv("ENABLE_TEENCODE_NORMALIZER", "false").lower() in ("true", "1", "yes")

    # Thư mục chứa file âm thanh tạm thời tại gốc dự án
    TEMP_DIR = os.path.join(ROOT_DIR, "temp_audio")

    # =========================================================================
    # CẤU HÌNH GHI LOG & CHỐNG PHÌNH BỘ NHỚ
    # =========================================================================
    LOG_TO_FILE = os.getenv("LOG_TO_FILE", "true").lower() in ("true", "1", "yes")

    try:
        LOG_MAX_BYTES = int(os.getenv("LOG_MAX_BYTES", str(256 * 1024)))
    except ValueError:
        LOG_MAX_BYTES = 256 * 1024

    try:
        LOG_BACKUP_COUNT = int(os.getenv("LOG_BACKUP_COUNT", "1"))
    except ValueError:
        LOG_BACKUP_COUNT = 1

    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper().strip()

    # Lưu cấu hình riêng theo từng Server (Multi-Server)
    _guild_settings: dict[str, dict] = {}
    if os.path.exists(GUILD_SETTINGS_FILE):
        try:
            with open(GUILD_SETTINGS_FILE, "r", encoding="utf-8") as _f:
                _guild_settings = json.load(_f)
        except Exception:
            _guild_settings = {}

    @classmethod
    def get_guild_config(cls, guild_id: int) -> dict:
        """
        Lấy cấu hình kênh của riêng từng Server (guild_id).
        Nếu Server chưa đặt riêng bằng /setread, /setmusic, /setvoice thì dùng giá trị mặc định trong .env.
        """
        gid = str(guild_id)
        data = cls._guild_settings.get(gid, {})
        return {
            "read_channel_id": int(data.get("read_channel_id", cls.TARGET_TEXT_CHANNEL_ID) or 0),
            "music_channel_id": int(data.get("music_channel_id", cls.TARGET_MUSIC_CHANNEL_ID) or 0),
            "voice_channel_id": int(data.get("voice_channel_id", cls.TARGET_VOICE_CHANNEL_ID) or 0),
        }

    @classmethod
    def set_guild_channel(cls, guild_id: int, guild_name: str, field_key: str, channel_id: int):
        """
        Lưu cấu hình kênh riêng cho từng Server vào guild_settings.json
        (field_key: 'read_channel_id', 'music_channel_id', hoặc 'voice_channel_id').
        """
        gid = str(guild_id)
        if gid not in cls._guild_settings:
            cls._guild_settings[gid] = {
                "guild_name": guild_name,
                "read_channel_id": cls.TARGET_TEXT_CHANNEL_ID,
                "music_channel_id": cls.TARGET_MUSIC_CHANNEL_ID,
                "voice_channel_id": cls.TARGET_VOICE_CHANNEL_ID,
            }
        cls._guild_settings[gid]["guild_name"] = guild_name
        cls._guild_settings[gid][field_key] = int(channel_id)

        try:
            with open(GUILD_SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(cls._guild_settings, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logging.getLogger("DiscordTTSBot").error(f"Không thể lưu guild_settings.json: {e}")

        env_map = {
            "read_channel_id": "TARGET_TEXT_CHANNEL_ID",
            "music_channel_id": "TARGET_MUSIC_CHANNEL_ID",
            "voice_channel_id": "TARGET_VOICE_CHANNEL_ID",
        }
        if field_key in env_map:
            cls.update_channel_config(env_map[field_key], channel_id)

    @classmethod
    def validate(cls):
        """Kiểm tra tính hợp lệ cơ bản của cấu hình trước khi chạy."""
        errors = []
        if not cls.DISCORD_TOKEN or cls.DISCORD_TOKEN == "your_bot_token_here":
            errors.append("Thiếu DISCORD_TOKEN trong file .env! Hãy điền token của bạn.")
        return errors

    @classmethod
    def _write_env_entry(cls, env_key: str, formatted_value: str) -> bool:
        try:
            lines = []
            found = False
            if os.path.exists(ENV_FILE):
                with open(ENV_FILE, "r", encoding="utf-8") as f:
                    lines = f.readlines()

            new_lines = []
            for line in lines:
                stripped = line.strip()
                if not stripped.startswith("#") and "=" in stripped:
                    k = stripped.split("=", 1)[0].strip()
                    if k == env_key:
                        new_lines.append(f"{env_key}={formatted_value}\n")
                        found = True
                        continue
                new_lines.append(line)

            if not found:
                if new_lines and not new_lines[-1].endswith("\n"):
                    new_lines[-1] += "\n"
                new_lines.append(f"{env_key}={formatted_value}\n")

            with open(ENV_FILE, "w", encoding="utf-8") as f:
                f.writelines(new_lines)
            return True
        except Exception as e:
            logging.getLogger("DiscordTTSBot").error(f"Không thể ghi vào file .env cho {env_key}: {e}")
            return False

    @classmethod
    def update_config_key(cls, env_key: str, value: str) -> bool:
        """Cập nhật trực tiếp giá trị cấu hình trong RAM và lưu vĩnh viễn vào file .env."""
        if env_key == "ENABLE_TEENCODE_NORMALIZER":
            cls.ENABLE_TEENCODE_NORMALIZER = value.lower() in ("true", "1", "yes")
        elif env_key == "STAY_IN_VOICE_247":
            cls.STAY_IN_VOICE_247 = value.lower() in ("true", "1", "yes")
        elif env_key == "MAX_MESSAGE_LENGTH":
            try:
                cls.MAX_MESSAGE_LENGTH = int(value)
            except ValueError:
                pass
        return cls._write_env_entry(env_key, value)

    @classmethod
    def update_channel_config(cls, env_key: str, channel_id: int) -> bool:
        """Cập nhật trực tiếp ID kênh ngay lập tức trong RAM và lưu vĩnh viễn vào file .env."""
        setattr(cls, env_key, int(channel_id))
        return cls._write_env_entry(env_key, f'"{channel_id}"')


def setup_logger():
    """Cấu hình logger với RotatingFileHandler dung lượng nhỏ, chống phình to bộ nhớ điện thoại."""
    logger = logging.getLogger("DiscordTTSBot")

    level = getattr(logging, Config.LOG_LEVEL, logging.INFO)
    logger.setLevel(level)

    if not logger.handlers:
        formatter = logging.Formatter(
            "[%(asctime)s] [%(levelname)s]: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )

        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

        if Config.LOG_TO_FILE:
            log_file = os.path.join(ROOT_DIR, "bot.log")
            try:
                file_handler = RotatingFileHandler(
                    log_file,
                    maxBytes=Config.LOG_MAX_BYTES,
                    backupCount=Config.LOG_BACKUP_COUNT,
                    encoding="utf-8",
                )
                file_handler.setFormatter(formatter)
                logger.addHandler(file_handler)
            except Exception as e:
                logger.warning(f"Không thể khởi tạo file log ({e}), chỉ ghi log ra console.")

        discord_logger = logging.getLogger("discord")
        discord_logger.setLevel(logging.WARNING)
        discord_logger.addHandler(console_handler)
        if Config.LOG_TO_FILE and "file_handler" in locals():
            discord_logger.addHandler(file_handler)

    return logger


logger = setup_logger()
