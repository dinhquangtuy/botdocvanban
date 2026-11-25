# Modular `app/` Refactor & Vietnamese Slash Commands (`/`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Tái cấu trúc mã nguồn sang gói `app/` chia theo mảng chức năng dễ bảo trì, xóa hẳn `player_card.py` & `web_player.py`, và bổ sung hệ thống lệnh Slash (`/`) có gợi ý + mô tả tiếng Việt trực tiếp trên Discord (kèm tương thích & gợi ý thông minh cho dấu `!`).

**Architecture:** Tách toàn bộ logic nghiệp vụ vào `app/` (`config`, `voice/connection`, `tts/normalizer`, `tts/engine`, `music/audio`, `music/youtube`, `music/views`, `music/player`, `session`, `commands`, `client`), chỉ giữ `bot.py` mỏng ở thư mục gốc làm điểm khởi chạy cho `run.sh`. Mọi lệnh `/` và `!` dùng chung một danh mục mô tả tiếng Việt (`COMMAND_CATALOG`) và lớp phản hồi thống nhất (`CommandResponder`) để không lặp logic.

**Tech Stack:** Python 3.10+, `discord.py[voice]>=2.7.1,<2.8` (`discord.app_commands`), `unittest` (`IsolatedAsyncioTestCase`).

**Spec:** `docs/superpowers/specs/2026-11-25-source-refactor-and-slash-commands-design.md`

## Global Constraints

- Tương thích `discord.py[voice]>=2.7.1,<2.8`, không sửa `site-packages`, không cài thêm thư viện ngoài.
- Giữ `intents.members = False` và `intents.presences = False` để tiết kiệm RAM trên Android 9 Termux.
- `run.sh` vẫn chạy `python bot.py` từ thư mục gốc; `.env`, `guild_settings.json`, `bot.log`, `bot.pid`, và `temp_audio/` bắt buộc giữ nguyên ở thư mục gốc (`ROOT_DIR`).
- Xóa hẳn `player_card.py` và `web_player.py`; không để còn tệp `.py` nghiệp vụ dư thừa ở thư mục gốc ngoài `bot.py` và `test_voice_termux.py`.
- Thư mục dự án không có `.git`; cuối mỗi task luôn xác minh bằng `py_compile` + `python -m unittest discover -s tests -v`.

## Review Focus

1. Chuyển `config.py` vào `app/config.py` → `ROOT_DIR` phải trỏ về thư mục gốc dự án (`e:\Code\BotDocVanBan`), tuyệt đối không tạo `.env`, `guild_settings.json`, `bot.log` hay `temp_audio/` bên trong `app/`.
2. Gọi lệnh `/play`, `/p`, `/seek` trên Discord khi `yt-dlp` / `FFmpeg` mất >3 giây → `CommandResponder` phải `defer()` trước khi trích xuất để không bị lỗi hết hạn Interaction 3 giây của Discord.
3. Khi tách riêng `music_channel_id != read_channel_id`:
   - Gọi `/voice`, `/set*`, `/limit`, `/teencode`, `/help` ở kênh đọc TTS phải chạy bình thường.
   - Gọi `/play`, `/skip`... ở kênh đọc TTS phải từ chối lịch sự (ephemeral) nhắc sang kênh nhạc.
   - Gõ riêng dấu `!` hoặc gõ nhầm lệnh `!pl` ở bất kỳ kênh được phép nào phải hiện gợi ý lệnh + mô tả tiếng Việt và **không bao giờ** bị đọc thành tiếng TTS.
4. Khi `Config.ALLOWED_USER_IDS` bật whitelist → Người ngoài danh sách gọi bất kỳ lệnh `/` hay `!` nào đều phải bị chặn.
5. Khi `on_ready` chạy lại nhiều lần do rớt mạng hoặc bot thiếu scope `applications.commands` (`discord.Forbidden`) → Chỉ đồng bộ `CommandTree` một lần cho mỗi server và bắt lỗi `Forbidden` êm ái kèm link cấp quyền trong `bot.log`, không làm văng tiến trình.

---

### Task 1: Khởi tạo gói nền tảng `app/config.py`, `app/voice/`, `app/tts/` và `app/music/`

**Files:**
- Create: `e:\Code\BotDocVanBan\app\__init__.py`
- Create: `e:\Code\BotDocVanBan\app\config.py`
- Create: `e:\Code\BotDocVanBan\app\voice\__init__.py`
- Create: `e:\Code\BotDocVanBan\app\voice\connection.py`
- Create: `e:\Code\BotDocVanBan\app\tts\__init__.py`
- Create: `e:\Code\BotDocVanBan\app\tts\normalizer.py`
- Create: `e:\Code\BotDocVanBan\app\tts\engine.py`
- Create: `e:\Code\BotDocVanBan\app\music\__init__.py`
- Create: `e:\Code\BotDocVanBan\app\music\audio.py`
- Create: `e:\Code\BotDocVanBan\app\music\youtube.py`
- Test: `e:\Code\BotDocVanBan\tests\test_music_audio.py`, `e:\Code\BotDocVanBan\tests\test_tts_and_commands.py`

**Interfaces:**
- Produces:
  - `app.config`: `ROOT_DIR`, `GUILD_SETTINGS_FILE`, `Config`, `setup_logger`, `logger`.
  - `app.voice.connection`: `VoiceChannel`, `safe_ping_ms`, `has_human_listeners`, `ManagedVoiceConnectionState`, `ManagedVoiceClient`, `GuildVoiceConnection`.
  - `app.tts`: `MULTI_WORD_TEENCODE`, `SINGLE_WORD_TEENCODE`, `normalize_vietnamese_chat`, `clean_text_for_tts`, `CACHE_DIR`, `MAX_CACHE_FILES`, `HAS_EDGE_TTS`, `create_tts_audio`, `cleanup_audio_file`.
  - `app.music.audio`: `PCM_FRAME_BYTES`, `PCM_SILENCE`, `BUFFER_FRAMES`, `START_FRAMES`, `MAX_PCM_PEAK`, `BufferedMusicSource`, `SmartMusicAudioSource`.
  - `app.music.youtube`: `HAS_YTDL`, `build_ffmpeg_options`, `format_duration`, `parse_time_to_seconds`, `is_pure_playlist_url`, `extract_youtube_info`, `search_youtube_videos`, `extract_youtube_playlist`, `extract_related_song`.

- [x] **Step 1: Viết bài test đang fail kiểm tra đường dẫn `ROOT_DIR` của `app.config`, tách `app.tts.normalizer`/`engine` và `app.music.audio`**
- [x] **Step 2: Chạy test để xác nhận FAIL (`ModuleNotFoundError: No module named 'app'`)**
  - Run: `$env:PYTHONIOENCODING='utf-8'; python -m unittest tests.test_music_audio tests.test_tts_and_commands -v`
  - Expected: FAIL / `ModuleNotFoundError` vì gói `app` chưa tồn tại.
- [x] **Step 3: Tạo `app/config.py` (neo `ROOT_DIR` về gốc dự án), `app/voice/connection.py`, `app/tts/normalizer.py` + `engine.py`, và `app/music/audio.py` + `youtube.py`**
- [x] **Step 4: Chạy test xác nhận các module nền tảng `app.*` PASS**
  - Run: `$env:PYTHONIOENCODING='utf-8'; python -m unittest tests.test_music_audio tests.test_tts_and_commands -v`
  - Expected: `OK` (exit code `0`).

---

### Task 2: Tách `GuildVoiceSession` thành `app/music/views.py`, `app/music/player.py`, `app/session.py` kèm `CommandResponder`

**Files:**
- Create: `e:\Code\BotDocVanBan\app\responder.py`
- Create: `e:\Code\BotDocVanBan\app\music\views.py`
- Create: `e:\Code\BotDocVanBan\app\music\player.py`
- Create: `e:\Code\BotDocVanBan\app\session.py`
- Test: `e:\Code\BotDocVanBan\tests\test_tts_and_commands.py`

**Interfaces:**
- Consumes: các module từ Task 1 (`app.config`, `app.voice.connection`, `app.tts`, `app.music.audio`, `app.music.youtube`).
- Produces:
  - `app.responder.CommandResponder`: lớp bọc thống nhất `from_message(message)` và `from_interaction(interaction)` cung cấp thuộc tính `guild`, `channel`, `user`, cùng các hàm `defer()`, `reply(content=None, *, embed=None, view=None, ephemeral=False, delete_after=None)` (trả đối tượng tin nhắn hỗ trợ `.edit()` / `.delete()`).
  - `app.music.views`: `render_progress_bar`, `render_volume_bar`, `build_player_embed`, `MusicControlView`, `QueueEditor`, `SearchResultSelect`, `SearchSelectView`.
  - `app.music.player.MusicPlayerMixin`: toàn bộ trạng thái, vòng lặp phát nhạc, prefetch, seek, âm lượng, và các hàm điều khiển nhạc nhận `CommandResponder | discord.Message`.
  - `app.session`: `TTS_QUEUE_SIZE`, `TTS_MAX_AGE`, `GuildVoiceSession(MusicPlayerMixin)` và `VoiceManager`.

- [x] **Step 1: Viết bài test đang fail cho `CommandResponder` (cả `Interaction` defer/edit lẫn `Message` reply) và `app.session.GuildVoiceSession` / `VoiceManager`**
- [x] **Step 2: Chạy test để xác nhận FAIL (`ModuleNotFoundError: No module named 'app.session'`)**
  - Run: `$env:PYTHONIOENCODING='utf-8'; python -m unittest tests.test_tts_and_commands -v`
  - Expected: FAIL do chưa có `app.responder`, `app.music.views`, `app.music.player`, `app.session`.
- [x] **Step 3: Cài đặt `app/responder.py`, `app/music/views.py`, `app/music/player.py` và `app/session.py`**
- [x] **Step 4: Chạy test xác nhận PASS**
  - Run: `$env:PYTHONIOENCODING='utf-8'; python -m unittest tests.test_music_audio tests.test_tts_and_commands -v`
  - Expected: `OK` (exit code `0`).

---

### Task 3: Xây dựng danh mục lệnh Slash (`/`) tiếng Việt + gợi ý lệnh `!` trong `app/commands.py`, `app/client.py` và rút gọn `bot.py`

**Files:**
- Create: `e:\Code\BotDocVanBan\app\commands.py`
- Create: `e:\Code\BotDocVanBan\app\client.py`
- Modify: `e:\Code\BotDocVanBan\bot.py`
- Delete: `e:\Code\BotDocVanBan\player_card.py`, `e:\Code\BotDocVanBan\web_player.py`, `e:\Code\BotDocVanBan\config.py`, `e:\Code\BotDocVanBan\music_audio.py`, `e:\Code\BotDocVanBan\music_manager.py`, `e:\Code\BotDocVanBan\tts_engine.py`, `e:\Code\BotDocVanBan\voice_connection.py`, `e:\Code\BotDocVanBan\voice_manager.py`
- Modify: `e:\Code\BotDocVanBan\tests\test_voice_recovery.py`, `e:\Code\BotDocVanBan\README.md`, `e:\Code\BotDocVanBan\docs\superpowers\2026-11-25-context-handover.md`

**Interfaces:**
- Consumes: `CommandResponder`, `GuildVoiceSession`, `VoiceManager`, `Config`, `clean_text_for_tts`.
- Produces:
  - `app.commands`:
    - `COMMAND_CATALOG: tuple[CommandSpec, ...]` chứa toàn bộ lệnh tiếng Việt.
    - `build_help_text(prefix: str = "/") -> str` và `build_unknown_command_hint(raw_cmd: str) -> str`.
    - `BotCommandController(client, voice_manager)`: đăng ký toàn bộ Slash Commands (`/help`, `/voice`, `/ping`, `/play`, `/p`, `/seek`, `/vol`, `/pause`, `/resume`, `/skip`, `/stop`, `/loop`, `/autoplay`, `/queue`, `/set`, `/setread`, `/setmusic`, `/setvoice`, `/limit`, `/teencode`) trên `CommandTree` kèm mô tả tiếng Việt + kiểm tra `ALLOWED_USER_IDS` & kênh nhạc riêng, đồng thời xử lý tương thích lệnh `!` (gửi `!` trống hiện bảng gợi ý tiếng Việt; gõ sai `!pl` gợi ý lệnh gần nhất; không đọc thành TTS).
  - `app.client`: `client`, `tree`, `voice_manager`, `command_controller`, `sync_guild_commands(guild)` (chống sync lặp + bắt `discord.Forbidden`), các sự kiện Discord và `run_client()`.
  - `bot.py`: giữ mỏng ở thư mục gốc (`PID_FILE`, `ALREADY_RUNNING`, `acquire_instance_lock`, nạp Opus, `main()`, và re-export `client`, `voice_manager`, `on_message`, `on_resumed`, `on_voice_state_update` từ `app.client`).

- [x] **Step 1: Viết các bài test đang fail cho đăng ký Slash Commands tiếng Việt, chặn whitelist/kênh nhạc trên `Interaction`, đồng bộ `sync_guild_commands` (chống lặp & bắt `Forbidden`), và gợi ý tiếng Việt khi gõ `!` hoặc gõ nhầm `!pl`**
- [x] **Step 2: Chạy test để xác nhận FAIL (`ModuleNotFoundError: No module named 'app.commands'`)**
  - Run: `$env:PYTHONIOENCODING='utf-8'; python -m unittest tests.test_tts_and_commands -v`
  - Expected: FAIL do chưa có `app.commands` và `app.client`.
- [x] **Step 3: Cài đặt `app/commands.py`, `app/client.py`, rút gọn `bot.py`, cập nhật `tests/test_voice_recovery.py`, xóa các tệp cũ ở gốc (`player_card.py`, `web_player.py` và các module gốc đã chuyển vào `app/`), cập nhật `README.md` & tài liệu ngữ cảnh**
- [x] **Step 4: Chạy kiểm tra cú pháp và toàn bộ test suite dự án**
  - Run: `$env:PYTHONIOENCODING='utf-8'; Get-ChildItem -Path e:\Code\BotDocVanBan -Filter *.py -Recurse | Where-Object { $_.FullName -notmatch '\\\.superpowers\\' } | ForEach-Object { python -m py_compile $_.FullName; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE } }; python -m unittest discover -s e:\Code\BotDocVanBan\tests -v`
  - Expected: Toàn bộ bài test báo `OK` (exit code `0`), thư mục gốc chỉ còn `bot.py` và `test_voice_termux.py`.
