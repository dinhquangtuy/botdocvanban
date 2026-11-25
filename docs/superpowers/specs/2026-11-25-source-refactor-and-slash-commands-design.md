# Thiết kế Refactor Cấu trúc Mã nguồn (`app/`) & Hệ thống Lệnh Slash (`/`) Tiếng Việt

**Ngày:** 2026-11-25  
**Trạng thái:** Đã chốt phương án 1 theo yêu cầu người dùng

---

## 1. Mục đích & Lý do (Intent & Why)

Dự án bot Discord đọc văn bản tiếng Việt (TTS) & phát nhạc YouTube trên Android 9 Termux đã phát triển lên hơn 5.000 dòng Python nhưng toàn bộ mã nguồn nằm phẳng ở thư mục gốc, trong đó `voice_manager.py` phình lên **1.615 dòng** ôm đồm 5 trách nhiệm khác nhau, xử lý lệnh rải rác ở nhiều tệp, và tồn tại **1.032 dòng mã không còn sử dụng** (`player_card.py`, `web_player.py`). Đồng thời, người dùng muốn khi gõ lệnh trên Discord sẽ có **khung gợi ý lệnh và mô tả tiếng Việt trực tiếp**.

Thiết kế này giải quyết đồng thời hai mục tiêu:
1. **Tổ chức lại toàn bộ mã nguồn vào gói `app/` chia theo mảng chức năng** để mỗi tệp chỉ giữ một trách nhiệm rõ ràng, dễ đọc và dễ bảo trì lâu dài, xóa bỏ hoàn toàn hai tệp chết `player_card.py` và `web_player.py`.
2. **Triển khai hệ thống Slash Commands (`/`) bằng `discord.app_commands.CommandTree`** với đầy đủ mô tả lệnh và mô tả tham số bằng tiếng Việt (hiện khung gợi ý nổi ngay khi gõ `/`), đồng thời duy trì lớp tương thích nhẹ cho dấu `!` (chống đọc nhầm lệnh thành TTS và gợi ý lệnh gần đúng khi gõ nhầm).

---

## 2. Mục tiêu, Phi mục tiêu & Điều cần tránh

### Mục tiêu (Goals)
- Giữ nguyên cách vận hành trên Termux: `run.sh` vẫn gọi `python bot.py` ở thư mục gốc; vị trí `.env`, `guild_settings.json`, `bot.log`, `bot.pid`, `temp_audio/` không thay đổi.
- Xóa hẳn `player_card.py` và `web_player.py`.
- Chia gói `app/` theo đúng mảng nghiệp vụ: `config`, `voice`, `tts`, `music`, `session`, `commands`, `client`.
- Đăng ký đầy đủ các lệnh `/` có mô tả tiếng Việt, đồng bộ tức thì theo từng server (`guild sync` có chống lặp khi reconnect Gateway), và xử lý an toàn nếu bot thiếu quyền `applications.commands` (ghi cảnh báo kèm link cấp quyền vào `bot.log`).
- Giữ lớp tương thích `!` dùng chung logic với `/` để thói quen cũ vẫn hoạt động, gõ riêng `!` hoặc gõ sai `!lệnh` sẽ hiện gợi ý tiếng Việt và không bao giờ bị đọc thành tiếng TTS.
- Tách bộ kiểm thử `tests/` gọn gàng theo từng mảng, bảo toàn toàn bộ 34 kịch bản bảo vệ hiện có và bổ sung kiểm thử cho cấu trúc mới + lệnh `/` & gợi ý `!`.

### Phi mục tiêu (Non-Goals)
- Không thêm tính năng phát nhạc mới, không thêm thư viện ngoài `requirements.txt`.
- Không thay đổi định dạng lưu trữ của `.env` và `guild_settings.json`.

### Điều cần tránh (Anti-Goals)
- Không làm lệch đường dẫn tương đối (`__file__`) khiến `app/config.py` tạo nhầm `.env`, `guild_settings.json` hoặc `temp_audio/` bên trong thư mục con `app/`.
- Không để lệnh `/play`, `/p`, `/seek` quá hạn 3 giây của Discord Interaction (`Unknown interaction`) khi `yt-dlp` hoặc `FFmpeg` xử lý.
- Không gọi `tree.sync` toàn cục song song với `guild sync` gây nhân đôi lệnh `/` trên giao diện Discord, và không gọi `tree.sync` lặp lại mỗi lần Gateway chập chờn gây dính rate-limit.

---

## 3. Ràng buộc Kỹ thuật (Constraints)

- Python 3.10+ (kiểm thử trên Windows Python 3.13, chạy thực tế trên Termux Python 3.14).
- `discord.py[voice]>=2.7.1,<2.8`, không sửa `site-packages`, không cài thêm dependency mới.
- Giữ nguyên `intents.members = False` và `intents.presences = False` để tiết kiệm RAM trên Android 9 Termux.
- Thư mục dự án không có `.git`; sao lưu đầy đủ bản chụp gốc tại `.superpowers/sdd/2026-11-25-source-refactor-and-slash-commands/baseline/`.

---

## 4. Các Phương án Đã Cân nhắc (Approaches)

1. **Phương án 1 (Đã chọn):** Gom toàn bộ nghiệp vụ vào gói `app/` phân nhánh theo miền chức năng (`app/voice/`, `app/tts/`, `app/music/`, `app/config.py`, `app/session.py`, `app/commands.py`, `app/client.py`), giữ `bot.py` mỏng ở thư mục gốc làm điểm khởi chạy.
   - *Ưu điểm:* Thư mục gốc sạch sẽ, ranh giới từng tệp rõ ràng (100–630 dòng/tệp), dễ tìm và bảo trì.
   - *Đánh đổi:* Cập nhật đường dẫn `import` nội bộ và trong `tests/`.
2. **Phương án 2 (Loại bỏ):** Tách `voice_manager.py` thành nhiều tệp đặt phẳng ngay ở thư mục gốc.
   - *Lý do loại:* Khiến thư mục gốc phình lên 11–12 tệp `.py` nằm lẫn với dữ liệu chạy nền (`.env`, `bot.log`, `bot.pid`, `guild_settings.json`).

---

## 5. Kiến trúc Chi tiết Đã Chốt

### 5.1. Sơ đồ thư mục mới
```text
BotDocVanBan/
├── bot.py                      # Entrypoint mỏng (~70 dòng): khóa bot.pid, nạp Opus, chạy app
├── run.sh                      # Giữ nguyên
├── test_voice_termux.py        # Giữ nguyên script kiểm tra nhanh trên Termux
├── app/
│   ├── __init__.py
│   ├── config.py               # ROOT_DIR, Config (.env + guild_settings.json), setup_logger
│   ├── client.py               # Discord Client, CommandTree sync, sự kiện Gateway/Message/Voice
│   ├── commands.py             # Danh mục lệnh tiếng Việt, đăng ký Slash (/), định tuyến & gợi ý (!)
│   ├── session.py              # GuildVoiceSession (TTS + 24/7 + chẩn đoán) & VoiceManager
│   ├── voice/
│   │   ├── __init__.py
│   │   └── connection.py       # ManagedVoiceConnectionState, ManagedVoiceClient, GuildVoiceConnection
│   ├── tts/
│   │   ├── __init__.py
│   │   ├── normalizer.py       # Từ điển Teencode & clean_text_for_tts
│   │   └── engine.py           # Edge-TTS circuit breaker, fallback gTTS & LRU cache
│   └── music/
│       ├── __init__.py
│       ├── audio.py            # BufferedMusicSource & SmartMusicAudioSource
│       ├── youtube.py          # Tìm kiếm, trích xuất yt-dlp, Playlist & Autoplay Radio Mix
│       ├── views.py            # Thanh tiến trình, Embed bảng phát, MusicControlView, QueueEditor, SearchSelectView
│       └── player.py           # MusicPlayerMixin: vòng lặp phát nhạc, tua (seek), prefetch, âm lượng
└── tests/
    ├── helpers.py              # Stub/Fake dùng chung cho kiểm thử Voice & Music
    ├── test_music_audio.py     # Kiểm thử bộ đệm PCM & trộn luồng TTS/Nhạc
    ├── test_tts_and_commands.py# Kiểm thử chuẩn hóa Teencode, Slash (/), gợi ý lệnh (!) & phân quyền
    └── test_voice_recovery.py  # Kiểm thử kết nối Voice 24/7, RESUME, DAVE, 4014/4022, phiên nhạc & TTS
```

### 5.2. Cơ chế Lệnh Slash (`/`) & Tương thích (`!`) trong `app/commands.py`
- **Danh mục lệnh tập trung (`COMMAND_CATALOG`):** Lưu tên lệnh, bí danh `!`, cú pháp, nhóm lệnh (`Chẩn đoán & Trợ giúp`, `Cấu hình Server`, `Phát nhạc YouTube`) và mô tả tiếng Việt ngắn gọn để dùng chung cho:
  1. Đăng ký `@tree.command(...)` với mô tả tiếng Việt trên thanh gõ `/` của Discord.
  2. Sinh tự động nội dung `/help` (`!help` hoặc khi gõ riêng dấu `!`).
  3. Gợi ý lệnh gần đúng (`difflib.get_close_matches`) kèm mô tả tiếng Việt khi người dùng gõ nhầm lệnh `!` (ví dụ `!pl` -> gợi ý `/play` / `!play`).
- **Tách điều khiển khỏi `discord.Message`:** Các thao tác nhạc và cấu hình nhận đối tượng phản hồi thống nhất (`CommandResponder` bọc cả `discord.Interaction` lẫn `discord.Message`) để tránh lặp mã và tự động `defer()` cho các tác vụ chờ mạng (`/play`, `/p`, `/seek`).
- **Đồng bộ Slash Commands tức thì & an toàn:**
  - Trong `on_ready` và `on_guild_join`, gọi `sync_guild_commands(guild)` (chỉ đồng bộ 1 lần cho mỗi `guild.id` trong vòng đời tiến trình qua tập `_synced_guilds`) bằng `tree.copy_global_to(guild=guild)` + `await tree.sync(guild=guild)` để lệnh `/` hiện ngay lập tức trên Discord.
  - Nếu gặp `discord.Forbidden` (bot được mời từ cũ thiếu quyền `applications.commands`), ghi rõ cảnh báo tiếng Việt kèm URL mời lại (`scope=bot+applications.commands`) vào `bot.log` mà không làm sập bot.
