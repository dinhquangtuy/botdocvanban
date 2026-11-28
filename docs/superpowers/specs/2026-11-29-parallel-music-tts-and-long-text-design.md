# Thiết kế: Nghe Nhạc & Đọc Văn Bản Song Song (Cùng Phòng Voice) + Đọc Trọn Vẹn Văn Bản Dài

**Ngày:** 2026-11-29  
**Trạng thái:** Chốt Phương án 1 để lập kế hoạch triển khai theo yêu cầu người dùng

---

## 1. Mục đích & Lý do (Intent & Why)

Hiện tại trên server thực tế, người dùng gặp hai vấn đề trực tiếp khi kết hợp phát nhạc YouTube và đọc văn bản tiếng Việt (TTS):
1. **Bị khóa đọc văn bản khi tạm dừng nhạc:** Bấm tạm dừng (`⏸️` / `/pause`) gọi `vc.pause()`, khiến `app/session.py` chặn toàn bộ tin nhắn TTS (`if vc.is_paused(): return`). Người dùng buộc phải bấm dừng & xóa sạch danh sách chờ nhạc (`⏹️` / `/stop`) thì bot mới chịu đọc văn bản lại. Ngoài ra, khi đang phát nhạc mà có nhiều tin nhắn TTS liên tiếp, hoặc bấm lệnh nhạc (`/play`, `⏸️`, `⏭️`, `⏹️`) giữa lúc đọc, nhạc dễ bị giật cục, đứt stream YouTube hoặc cắt ngang câu đang đọc; còn người ở phòng Voice khác nhắn vào kênh đọc chữ lại kéo luôn bot nhạc sang phòng kia.
2. **Văn bản dài không đọc hết:** `app/tts/engine.py` áp giới hạn cứng `15.0s` cho toàn bộ chuỗi request tuần tự của `gTTS` (mỗi ~100 ký tự một request), `edge-tts` dùng timeout ngắn `len * 0.02s`, và hàng đợi TTS dùng `TTS_MAX_AGE = 45.0s` — dẫn đến đoạn văn bản dài dễ timeout, mất hẳn hoặc bị cắt giữa chừng.

Thiết kế này nâng cấp kiến trúc hiện có (Phương án 1) để **Nhạc và TTS chạy song song ổn định trong cùng phòng Voice**, đồng thời **đọc trọn vẹn đoạn văn bản dài theo từng câu có nạp gối đầu (prefetch)**.

---

## 2. Mục tiêu, Phi mục tiêu & Điều cần tránh

### Mục tiêu (Goals)
- **Đang phát nhạc (`▶️`):** Có tin nhắn TTS từ người cùng Phòng Voice A -> tạm dừng hẳn tiếng nhạc tại đúng mốc giây đang phát, đọc trọn vẹn toàn bộ chuỗi tin nhắn/đoạn đang chờ, rồi tự động phát tiếp êm ái (fade-in) từ đúng đoạn đang dở.
- **Đang tạm dừng nhạc (`⏸️` / `/pause`):** Vẫn đọc TTS bình thường **mà không cần xóa hàng đợi nhạc** (kể cả khi nút `🗣️` đang tắt); đọc xong tự khóa lại trạng thái tạm dừng (không lọt nhạc, tiết kiệm CPU trên Android Termux).
- **Khóa Phòng Voice A khi đang có phiên nhạc:** Khi Phòng A đang phát hoặc đang tạm dừng nhạc, chỉ đọc tin nhắn của người đang ở Phòng A; bỏ qua tin nhắn từ phòng Voice khác để không giật bot hay làm đứt nhạc Phòng A.
- **Thao tác lệnh nhạc an toàn giữa lúc đọc:** `/play`, chuyển bài kế, `⏸️`, `▶️`, `⏭️`, `⏹️` không cắt ngang câu TTS đang đọc và không làm treo hàng đợi TTS.
- **Tự phục hồi luồng nhạc sau khi đọc lâu:** Nếu câu đọc dài khiến stream YouTube bị đóng sớm trước khi hết bài (`duration > 0` và `_resume_seconds < duration - 5.0`), trình phát tự làm mới stream và phát tiếp đúng `_resume_seconds` thay vì nhảy bài.
- **Đọc trọn vẹn văn bản dài:** Chia đoạn dài thành các đoạn theo ranh giới câu/mệnh đề (`<= 200` ký tự), tải gối đầu đoạn tiếp theo trong lúc đang đọc đoạn trước để phản hồi nhanh (~1s), không dính timeout 15 giây và không bị hết hạn giữa chừng các đoạn của cùng tin nhắn.

### Phi mục tiêu (Non-Goals)
- Không trộn hai luồng âm thanh cùng lúc kiểu hạ nhỏ tiếng nhạc dưới nền (ducking) — luôn dừng hẳn tiếng nhạc khi đọc.
- Không thêm thư viện ngoài `requirements.txt`, không sửa `site-packages`, không đổi cấu trúc `.env` hay `guild_settings.json`.
- Không hỗ trợ phát nhạc/TTS cùng lúc ở 2 phòng Voice khác nhau trong cùng một server (giới hạn giao thức Discord: 1 bot / 1 phòng Voice / server).

### Điều cần tránh (Anti-Goals)
- Không phát khung im lặng liên tục 50 gói/giây khi nhạc đang tạm dừng mà không có TTS (gây tốn CPU/pin và sáng vòng nói màu xanh trên Discord khi chạy Android Termux).
- Không để rò rỉ tệp `.mp3` tạm của đoạn đã nạp gối đầu khi bị hủy, lỗi mạng hoặc đóng bot.
- Không phá vỡ cơ chế ổn định Voice 24/7 (`OP 7 RESUME`, vá `4014`/`4022`/`DAVE`), tua thời gian (`seek`), nạp trước bài kế (`prefetch`), hay 49 bài kiểm thử hiện có.

---

## 3. Ràng buộc Kỹ thuật (Constraints)

- Python 3.10+ (kiểm thử trên Windows Python 3.13, chạy thực tế trên Android 9 Termux).
- `discord.py[voice]>=2.7.1,<2.8`, giữ `intents.members = False` và `intents.presences = False`.
- Không cài thêm gói phụ thuộc mới; giữ nguyên `bot.py`, `run.sh` và vị trí các tệp ở `ROOT_DIR`.
- Xác minh bằng `python -m py_compile` và `python -m unittest discover -s tests -v`.

---

## 4. Các Phương án Đã Cân nhắc (Approaches)

1. **Phương án 1 (Đã chọn): Nâng cấp `SmartMusicAudioSource` + điều phối trạng thái nhạc/TTS + chia câu nạp gối đầu.**
   - *Ưu điểm:* Quay lại nhạc tức thì (~20ms) sau các câu chat ngắn mà không phải kết nối lại YouTube; giữ nguyên các tính năng đang chạy ổn định (`seek`, `prefetch`, `Voice 24/7`); tiết kiệm CPU khi tạm dừng; phạm vi sửa gọn và ít rủi ro nhất.
   - *Đánh đổi:* Có 2 tiến trình FFmpeg chạy ngắn song song trong lúc TTS chèn vào bài hát đang phát.
2. **Phương án 2 (Loại bỏ): Viết lại thành `GuildAudioMixer` gắn cố định ở tầng `GuildVoiceSession`.**
   - *Lý do loại:* Tái cấu trúc sâu vòng đời `player.py`, `session.py` và móc reconnect 24/7, vượt quá nhu cầu hiện tại khi không cần trộn tiếng nhạc nền song song.
3. **Phương án 3 (Loại bỏ): Dừng hẳn FFmpeg nhạc mỗi lần có TTS, đọc xong mở lại bằng `-ss`.**
   - *Lý do loại:* Mỗi câu chat ngắn đều gây độ trễ 1–3 giây để kết nối lại YouTube và đệm lại âm thanh, khiến nhạc hay bị khựng.

---

## 5. Thiết kế Chi tiết & Các Quyết định Mặc định

### 5.1. Chia câu & tổng hợp văn bản dài (`app/tts/normalizer.py`, `app/tts/engine.py`)
- `clean_text_for_tts(raw_text)`: chuyển ký tự xuống dòng giữa các dòng văn bản thành dấu ngắt câu `. ` (khi ký tự trước đó chưa có dấu ngắt `.!?;:,…`) trước khi gộp khoảng trắng, giúp câu đọc tự nhiên và có điểm cắt câu chuẩn.
- `split_text_for_tts(text: str, max_chars: int = 200) -> list[str]`: chia văn bản dài thành các đoạn `<= max_chars` theo thứ tự ưu tiên: cuối câu (`.!?;:…`), dấu phẩy/gạch nối (`,`, ` - `, ` — `, ` – `), ranh giới từ (dấu cách), cuối cùng mới cắt cứng khi 1 từ dài quá `max_chars`. Bảo toàn 100% nội dung.
- `create_tts_audio(text: str, *, already_cleaned: bool = False)`: tránh chạy `clean_text_for_tts` 2 lần (ngăn lặp hậu tố `... và nội dung còn tiếp.` khi `/limit > 0`).
- Nâng timeout động trong `app/tts/engine.py`:
  - `gTTS`: `max(15.0, min(90.0, len(text) * 0.08))` giây.
  - `Edge-TTS`: `max(8.0, min(60.0, len(text) * 0.05))` giây.

### 5.2. Chuyển mạch & Soft-Pause trên `SmartMusicAudioSource` (`app/music/audio.py`)
- `BufferedMusicSource.reset_fade()`: đặt lại `_gain = 0.0` dưới khóa `_condition` để nhạc fade-in mượt không bụp tiếng khi tiếp tục sau TTS hoặc sau Pause.
- `SmartMusicAudioSource` quản lý tách biệt:
  - `_music_paused: bool`: trạng thái tạm dừng nhạc của người dùng (`set_music_paused(paused)`).
  - `_tts_holding: bool`: khóa giữ nhạc dừng xuyên suốt cả chuỗi đoạn/tin nhắn TTS (`begin_tts_hold()` / `end_tts_hold()`); khi bắt đầu giữ, loại bỏ bài kế đã đệm sẵn (`discard_next()`) để tránh giữ tiến trình FFmpeg nhàn rỗi bị quá hạn; khi nhả, gọi `_music_source.reset_fade()`.
  - `_had_tts_interrupt: bool`: đánh dấu bài hiện tại từng bị TTS chen vào để trình phát nhạc nhận biết EOF sớm.
  - `_music_stopped: bool`: đặt bởi `stop_music_only()` khi người dùng bấm Skip/Stop giữa lúc TTS đang phát — giải phóng ngay `_music_source` & `_next` nhưng vẫn để `read()` phát hết `_tts_source` và giữ qua hết chuỗi `_tts_holding` rồi mới kết thúc nguồn (`b""`).
- Trong `read()`: ưu tiên đọc `_tts_source` trước (không tăng `_frames_played`, vẫn cập nhật `last_frame_at`); khi `_tts_source is None`: nếu `_tts_holding` -> trả `PCM_SILENCE` + cập nhật `last_frame_at`; else nếu `_music_stopped` -> kết thúc (`b""`); else nếu `_music_paused` -> trả `PCM_SILENCE` + cập nhật `last_frame_at`; else phát nhạc bình thường.

### 5.3. Điều phối điều khiển nhạc & Phục hồi stream (`app/music/player.py`, `app/music/views.py`)
- Trạng thái tạm dừng thống nhất qua `session.is_music_paused` và `session.set_music_paused(paused)` (cập nhật cả `views.py` dùng thuộc tính này thay vì gọi thẳng `vc.is_paused()`/`vc.pause()`/`vc.resume()`):
  - Khi không có TTS: gọi `vc.pause()` / `vc.resume()` để tiết kiệm CPU.
  - Khi TTS đang chạy: chỉ cập nhật `_music_paused` & `smart_source.set_music_paused(paused)`, không gọi `vc.pause()` làm đóng băng TTS.
- Sự kiện `self._tts_idle` (`asyncio.Event`, mặc định set): `_play_music_stream()` chờ `_tts_idle` trước khi gọi `vc.play(source)` để `/play` và chuyển bài kế không bao giờ gọi `vc.stop()` cắt ngang TTS độc lập.
- `_watch_music_stream()`: khi `source.is_tts_active` hoặc `is_music_paused`, không tính là stall và không kích hoạt `_maybe_prepare_next`; khi `_skip_music` được bật nhưng `source.is_tts_active`, tiếp tục chờ đến khi `finished` để không cắt ngang câu TTS đang đọc.
- `stop_music_playback(*, force: bool = False)`: đặt cờ `_stop_music_requested = True`, xóa hàng đợi & lặp, gọi `skip_current_music()`; chỉ `cancel()` trực tiếp `music_task` khi `force=True` (tắt bot) hoặc không có TTS đang chạy.
- Phục hồi EOF sớm sau TTS dài trong `_play_song()`: nếu `error is None`, không skip, không mất voice, `had_tts_interrupt` là `True`, `duration >= 15` và `_resume_seconds < duration - 5.0` (chưa refresh) -> làm mới `stream_url` và nối lại đúng mốc `_resume_seconds`.

### 5.4. Điều phối hàng đợi TTS, Khóa Phòng A & Đọc gối đầu (`app/session.py`)
- Khóa Phòng A: khi `is_playing_music` (và chưa stop), xác định phòng nhạc hiện tại (`vc.channel` hoặc `connection.requested_channel`). Nếu phòng Voice của người nhắn khác phòng nhạc -> bỏ qua ngay, không gọi `connection.ensure(target)`.
- Quyền đọc khi đang có nhạc: nếu `is_music_paused` là `True` -> luôn cho đọc; nếu đang phát (`not is_music_paused`) -> tuân theo nút `🗣️` (`tts_while_music`, mặc định `True`).
- Giữ nhạc liền mạch qua chuỗi tin nhắn: `_playback_worker()` gom các tin nhắn nối đuôi bằng `_drain_tts_burst(first_item)` và chỉ gọi `_release_tts_hold()` khi hàng đợi trống hẳn (khi nhả, nếu `is_music_paused` vẫn là `True` thì tự gọi `vc.pause()` lại).
- Đọc đoạn dài có nạp gối đầu: `_read_chat_message()` kiểm tra `TTS_MAX_AGE` một lần duy nhất trước khi bắt đầu đọc tin nhắn; tách `split_text_for_tts(text, max_chars=200)`; chỉ gọi `_acquire_tts_hold(vc)` sau khi đoạn đầu tạo xong âm thanh; trong lúc phát đoạn `i`, tạo task nền tải sẵn đoạn `i + 1` và luôn dọn sạch tệp tạm (kể cả đoạn đã tải sẵn) trong `finally`.

### 5.5. Các quyết định mặc định do thiết kế đề xuất (có thể chỉnh trước khi chạy)
- Ngưỡng cắt câu mặc định: `200` ký tự/đoạn (`TTS_CHUNK_MAX_CHARS = 200`).
- Ngưỡng nhận diện EOF sớm sau TTS: bài hát có `duration >= 15s` và bị kết thúc trước `duration - 5.0s`.
- Khi đang phát nhạc, giữ nút `🗣️ Đọc chat` (mặc định BẬT); khi tạm dừng nhạc (`⏸️`), luôn đọc TTS bất kể nút `🗣️`.
