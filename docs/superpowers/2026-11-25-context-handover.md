# Bàn giao Ngữ cảnh: Kiến trúc Gói `app/`, Ổn định Voice 24/7 & Lệnh Slash (`/`) Tiếng Việt

**Cập nhật lần cuối:** 2026-11-25  
**Trạng thái:** Đã hoàn tất ổn định Voice 24/7, tái cấu trúc toàn bộ mã nguồn sang gói `app/` (Phương án 1), xóa bỏ các tệp dư thừa (`player_card.py`, `web_player.py`) và triển khai hệ thống gợi ý lệnh Slash (`/`) tiếng Việt.

---

## 1. Tổng quan Kiến trúc Hiện tại

Dự án tuân thủ cấu trúc phân lớp gọn gàng bên trong gói `app/`, giữ thư mục gốc sạch sẽ và tương thích 100% với `run.sh` trên Android 9 Termux:

| Đường dẫn | Trách nhiệm duy nhất |
|---|---|
| `bot.py` | Entrypoint mỏng cho `run.sh`: khóa đơn tiến trình (`bot.pid`), kiểm tra cấu hình và khởi chạy `app.client.run_client()`. |
| `app/config.py` | Neo `ROOT_DIR` tại thư mục gốc dự án; đọc/ghi `.env`, `guild_settings.json` và cấu hình `RotatingFileHandler` cho `bot.log`. |
| `app/client.py` | Khởi tạo `discord.Client` (`intents.members = False`, `intents.presences = False`), nạp `libopus`, đồng bộ Slash Commands theo từng server (`sync_guild_commands`), lắng nghe sự kiện Gateway / Message / Voice. |
| `app/commands.py` | Danh mục lệnh tập trung (`COMMAND_CATALOG`), đăng ký toàn bộ Slash Commands (`/`) kèm mô tả tiếng Việt trên `BotCommandTree`, kiểm tra `ALLOWED_USER_IDS` + tách kênh nhạc, và xử lý tương thích / gợi ý gần đúng cho dấu `!`. |
| `app/responder.py` | `CommandResponder` hợp nhất thao tác `defer()` / `reply()` giữa `discord.Interaction` (`/`) và `discord.Message` (`!`), kèm `resolve_member_voice_channel()` tìm phòng Voice không cần `Intents.members`. |
| `app/session.py` | `GuildVoiceSession` (hàng đợi TTS, chờ khôi phục ngắn `<= 5.0s`, vòng giám sát phòng chờ 24/7, báo cáo chẩn đoán `/voice`) và `VoiceManager`. |
| `app/voice/connection.py` | `ManagedVoiceConnectionState` (`OP 7 RESUME` ngầm không rời phòng, vá cờ `_disconnected` cho `4014`, đón `OP 24 DAVE_PREPARE_EPOCH`, chống ghi đè mã `4022`), `ManagedVoiceClient` và `GuildVoiceConnection`. |
| `app/tts/normalizer.py` | Từ điển viết tắt / Teencode tiếng Việt và hàm `clean_text_for_tts()`. |
| `app/tts/engine.py` | Gọi Microsoft Edge-TTS (kèm circuit breaker 10 phút khi lỗi mạng), dự phòng `gTTS` và quản lý bộ nhớ đệm `temp_audio/cache/`. |
| `app/music/audio.py` | `BufferedMusicSource` (đệm PCM 0.8s, giới hạn đỉnh chống vỡ tiếng) và `SmartMusicAudioSource` (trộn TTS chèn lên nhạc). |
| `app/music/youtube.py` | Tìm kiếm 5 bài, trích xuất stream `yt-dlp`, nạp Playlist và gợi ý Autoplay Radio Mix. |
| `app/music/player.py` | `MusicPlayerMixin`: vòng lặp phát nhạc, tua thời gian (`seek`), nạp trước bài kế (`prefetch`), điều chỉnh âm lượng. |
| `app/music/views.py` | Embed bảng phát nhạc, `MusicControlView`, `QueueEditor` và `SearchSelectView`. |
| `tests/` | `test_music_audio.py`, `test_tts_and_commands.py`, `test_voice_recovery.py` bảo vệ toàn bộ luồng âm thanh, Voice 24/7 và hệ thống lệnh `/` + `!`. |

---

## 2. Cơ chế Lệnh Slash (`/`) & Tương thích (`!`)

1. **Gợi ý nổi trực tiếp trên thanh chat Discord:** Khi gõ dấu `/`, Discord hiện danh sách toàn bộ 20 lệnh (`/help`, `/voice`, `/ping`, `/play`, `/p`, `/seek`, `/vol`, `/pause`, `/resume`, `/skip`, `/stop`, `/loop`, `/autoplay`, `/queue`, `/set`, `/setread`, `/setmusic`, `/setvoice`, `/limit`, `/teencode`) cùng mô tả lệnh và mô tả từng ô nhập bằng tiếng Việt.
2. **Tự động `defer()` chống quá hạn 3 giây:** Các lệnh cần gọi mạng hoặc FFmpeg (`/play`, `/p`, `/seek`, `/queue`) tự gọi `defer()` trước khi trích xuất để không bao giờ dính lỗi `Unknown interaction`.
3. **Xử lý khi thiếu scope `applications.commands`:** Nếu bot từng được mời bằng URL cũ thiếu quyền `applications.commands`, `sync_guild_commands` bắt `discord.Forbidden` an toàn và in sẵn link mời lại vào `bot.log`.
4. **Lớp tương thích dấu `!`:** Các lệnh `!` cũ vẫn hoạt động bình thường; gõ riêng dấu `!` sẽ hiện bảng hướng dẫn lệnh tiếng Việt, gõ nhầm lệnh (ví dụ `!pl`) sẽ gợi ý lệnh đúng gần nhất (`/play`) và tuyệt đối không đọc nhầm câu lệnh thành tiếng TTS.

---

## 3. Lệnh Kiểm tra & Triển khai Nhanh

```bash
# Kiểm tra toàn bộ test suite (Windows / Termux)
python -m unittest discover -s tests -v

# Khởi chạy trên Termux
bash run.sh
```

**Hồ sơ thiết kế & kế hoạch liên quan:**
- Đặc tả Voice 24/7: `docs/superpowers/specs/2026-11-24-voice-247-stability-design.md`
- Kế hoạch Voice 24/7: `docs/superpowers/plans/2026-11-24-voice-247-stability-and-diagnostics.md`
- Đặc tả Refactor `app/` & Slash `/`: `docs/superpowers/specs/2026-11-25-source-refactor-and-slash-commands-design.md`
- Kế hoạch Refactor `app/` & Slash `/`: `docs/superpowers/plans/2026-11-25-source-refactor-and-slash-commands.md`
- Bản chụp mã gốc trước từng đợt thay đổi: `.superpowers/sdd/*/baseline/`
