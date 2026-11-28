# Parallel Music + TTS (Same-Room) & Long-Text Chunked Playback Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cho phép tính năng phát nhạc YouTube và đọc văn bản tiếng Việt (TTS) hoạt động song song mượt mà trong cùng Phòng Voice (tạm dừng nhạc khi đọc rồi tự phát tiếp đúng đoạn, đọc bình thường cả khi nhạc đang tạm dừng mà không phải xóa hàng đợi, không cắt ngang câu đang đọc khi bấm lệnh nhạc) đồng thời đọc trọn vẹn đoạn văn bản dài bằng cách chia câu và nạp gối đầu.

**Architecture:** Nâng cấp theo Phương án 1 trên kiến trúc `app/` hiện có: bổ sung bộ chia câu + timeout động ở `app/tts/`, thêm trạng thái `music_paused` / `tts_holding` / `stop_music_only` và `reset_fade()` ở `app/music/audio.py`, đồng bộ điều khiển nhạc & phục hồi EOF sớm sau TTS ở `app/music/player.py` + `app/music/views.py`, và điều phối khóa Phòng A + giữ nhạc xuyên chuỗi + nạp gối đầu từng đoạn TTS ở `app/session.py`.

**Tech Stack:** Python 3.10+, `discord.py[voice]>=2.7.1,<2.8`, `gTTS`, `edge-tts`, `unittest` (`IsolatedAsyncioTestCase`).

**Spec:** `docs/superpowers/specs/2026-11-29-parallel-music-tts-and-long-text-design.md`

## Global Constraints

- Tương thích Python 3.10+ và `discord.py[voice]>=2.7.1,<2.8`, không sửa `site-packages`, không cài thêm thư viện ngoài `requirements.txt`.
- Giữ nguyên `intents.members = False`, `intents.presences = False`, `bot.py`, `run.sh`, và vị trí các tệp tại `ROOT_DIR` (tối ưu tài nguyên cho Android 9 Termux).
- Khi nhạc đang tạm dừng và không có TTS, `vc.pause()` phải được bật để tránh gửi gói im lặng 50 gói/giây gây tốn CPU.
- Không phá vỡ 49 bài kiểm thử hiện có (`python -m unittest discover -s tests -v`).

## Review Focus

1. **Nhạc đang tạm dừng (`⏸️` / `/pause`) khi có tin nhắn TTS (kể cả khi `tts_while_music=False`):** bot tạm mở `vc` chỉ để phát TTS, không lọt khung nhạc nào, không xóa `music_queue`, đọc xong tự `vc.pause()` lại và bảng phát vẫn hiển thị `⏸️` — kiểm thử ở Task 4.
2. **Đoạn văn bản dài (nhiều câu, > 600–2000 ký tự, tổng thời gian đọc vượt `TTS_MAX_AGE = 45s`):** tách `<= 200` ký tự/đoạn bảo toàn đủ nội dung, tải gối đầu đoạn kế khi đang đọc đoạn trước, không bị hết hạn `TTS_MAX_AGE` ở các đoạn sau của cùng tin nhắn, giữ nhạc im liền mạch xuyên suốt mọi đoạn, và tự nối lại stream YouTube tại `_resume_seconds` nếu FFmpeg đóng sớm trước cuối bài — kiểm thử ở Task 1, Task 3, Task 4.
3. **Người ở Phòng Voice B nhắn vào kênh đọc chữ khi Phòng A đang mở hoặc tạm dừng nhạc:** bỏ qua hoàn toàn tin từ Phòng B, không gọi `connection.ensure(Room B)` / `move_to`, không làm tạm dừng hay đứt nhạc Phòng A — kiểm thử ở Task 4.
4. **Bấm `⏸️ Pause`, `▶️ Resume`, `⏭️ Skip`, `⏹️ Stop` hoặc `/play` đúng lúc bot đang đọc TTS:** không đóng băng hàng đợi TTS, không gọi `vc.stop()` cắt ngang câu đang đọc; đọc xong mới áp dụng trạng thái dừng/chuyển bài/phát bài mới — kiểm thử ở Task 2, Task 3, Task 4.
5. **Lỗi tạo giọng ở đoạn giữa hoặc hủy/đóng phiên giữa lúc nạp gối đầu đoạn văn bản dài:** `_tts_holding` luôn được nhả trong `finally` (không kẹt nhạc im mãi), và tệp `.mp3` tạm của đoạn đã nạp gối đầu nhưng chưa phát luôn được xóa sạch — kiểm thử ở Task 4.

---

### Task 1: Chia câu văn bản dài & nới timeout tổng hợp TTS theo độ dài

**Files:**
- Modify: `app/tts/normalizer.py:149-168`
- Modify: `app/tts/engine.py:60-156`
- Modify: `app/tts/__init__.py`
- Test: `tests/test_tts_and_commands.py`

**Interfaces:**
- Produces:
  - `app.tts.normalizer.TTS_CHUNK_MAX_CHARS: int = 200`
  - `app.tts.normalizer.split_text_for_tts(text: str, max_chars: int = TTS_CHUNK_MAX_CHARS) -> list[str]` (cũng re-export từ `app.tts`)
  - `app.tts.normalizer.clean_text_for_tts(raw_text: str) -> str` (giữ chữ ký cũ; bổ sung chuyển xuống dòng thành ngắt câu `. ` khi dòng trước chưa kết thúc bằng dấu câu)
  - `app.tts.engine.compute_gtts_timeout(text_length: int) -> float` (`max(15.0, min(90.0, text_length * 0.08))`)
  - `app.tts.engine.compute_edge_timeout(text_length: int) -> float` (`max(8.0, min(60.0, text_length * 0.05))`)
  - `app.tts.engine.create_tts_audio(text: str, *, already_cleaned: bool = False) -> tuple[str | None, bool]`

- [ ] **Step 1: Viết bài test đang fail cho `split_text_for_tts`, xử lý xuống dòng của `clean_text_for_tts`, timeout động và `already_cleaned`**

Thêm vào `FoundationModulesTests` trong `tests/test_tts_and_commands.py`:

```python
    def test_split_text_for_tts_preserves_full_long_text_and_respects_boundaries(self):
        from app.tts import TTS_CHUNK_MAX_CHARS, split_text_for_tts

        self.assertEqual(TTS_CHUNK_MAX_CHARS, 200)
        self.assertEqual(split_text_for_tts("   "), [])
        self.assertEqual(split_text_for_tts("Xin chào mọi người."), ["Xin chào mọi người."])

        long_text = " ".join(f"Câu thứ {i} có nội dung dài vừa phải để kiểm tra đọc hết đoạn." for i in range(1, 25))
        chunks = split_text_for_tts(long_text, max_chars=200)
        self.assertGreater(len(chunks), 5)
        self.assertTrue(all(0 < len(c) <= 200 for c in chunks))
        self.assertEqual(" ".join(chunks), long_text)

        unbroken = "a" * 450
        hard_chunks = split_text_for_tts(unbroken, max_chars=200)
        self.assertEqual([len(c) for c in hard_chunks], [200, 200, 50])
        self.assertEqual("".join(hard_chunks), unbroken)

    def test_clean_text_for_tts_converts_newlines_to_sentence_breaks_and_skips_double_clean(self):
        from app.tts import engine as tts_engine

        with patch.object(Config, "ENABLE_TEENCODE_NORMALIZER", False), patch.object(Config, "MAX_MESSAGE_LENGTH", 0):
            multiline = "Dòng một\nDòng hai.\n\nDòng ba!\nDòng bốn"
            self.assertEqual(clean_text_for_tts(multiline), "Dòng một. Dòng hai. Dòng ba! Dòng bốn")

        self.assertEqual(tts_engine.compute_gtts_timeout(100), 15.0)
        self.assertAlmostEqual(tts_engine.compute_gtts_timeout(500), 40.0)
        self.assertEqual(tts_engine.compute_gtts_timeout(2000), 90.0)
        self.assertEqual(tts_engine.compute_edge_timeout(100), 8.0)
        self.assertAlmostEqual(tts_engine.compute_edge_timeout(600), 30.0)
        self.assertEqual(tts_engine.compute_edge_timeout(2000), 60.0)
```

Và thêm bài test async vào `SessionAndResponderTests` trong `tests/test_tts_and_commands.py` xác nhận `create_tts_audio(cleaned, already_cleaned=True)` không cắt/nhân đôi hậu tố khi `Config.MAX_MESSAGE_LENGTH > 0`:

```python
    async def test_create_tts_audio_already_cleaned_does_not_truncate_twice(self):
        from app.tts import engine as tts_engine

        captured = []

        async def fake_gen(text, path):
            captured.append(text)
            Path(path).write_bytes(b"mp3")
            return True

        with (
            patch.object(Config, "MAX_MESSAGE_LENGTH", 10),
            patch.object(tts_engine, "_generate_tts_file", side_effect=fake_gen),
        ):
            precleaned = clean_text_for_tts("Một câu dài hơn mười ký tự nhiều")
            path, is_cached = await tts_engine.create_tts_audio(precleaned, already_cleaned=True)
            try:
                self.assertIsNotNone(path)
                self.assertEqual(captured, [precleaned])
                self.assertEqual(captured[0].count("và nội dung còn tiếp"), 1)
            finally:
                tts_engine.cleanup_audio_file(path, is_cached)
```

- [ ] **Step 2: Chạy test để xác nhận FAIL**

Run: `$env:PYTHONIOENCODING='utf-8'; python -m unittest tests.test_tts_and_commands -v`
Expected: FAIL với `ImportError: cannot import name 'split_text_for_tts'` / `AttributeError: compute_gtts_timeout` / `TypeError: unexpected keyword argument 'already_cleaned'`.

- [ ] **Step 3: Cài đặt `split_text_for_tts`, ngắt dòng trong `clean_text_for_tts` và timeout động + `already_cleaned` trong `app/tts/`**

1. Trong `app/tts/normalizer.py`:
   - Định nghĩa `TTS_CHUNK_MAX_CHARS = 200`.
   - Trong `clean_text_for_tts(raw_text)`: sau khi lọc URL, emoji, mention (và teencode nếu bật), trước `re.sub(r"\s+", " ", text)`, chuyển xuống dòng giữa hai dòng có nội dung thành `. ` nếu trước dấu xuống dòng chưa kết thúc bằng `[.!?;:,…]` (`re.sub(r"(?<![.!?;:,…\s])\s*\r?\n+\s*(?=\S)", ". ", text)`), rồi mới gộp khoảng trắng.
   - Cài đặt `split_text_for_tts(text: str, max_chars: int = TTS_CHUNK_MAX_CHARS) -> list[str]`: chuẩn hóa khoảng trắng hai đầu; trả `[]` nếu rỗng hoặc không có ký tự chữ/số; cắt tham lam từng đoạn `<= max_chars` ưu tiên ranh giới cuối câu (`.!?;:…` theo sau bởi khoảng trắng hoặc hết chuỗi), kế đến `, ` / ` - ` / ` — ` / ` – `, kế đến khoảng trắng cuối cùng trong cửa sổ, cuối cùng cắt cứng tại `max_chars`. Nếu phần cắt kế chỉ toàn dấu câu thì bỏ qua hoặc giữ gọn.
2. Trong `app/tts/engine.py`:
   - Thêm `compute_gtts_timeout(text_length: int) -> float` trả `max(15.0, min(90.0, text_length * 0.08))` và dùng trong `_generate_gtts_sync`.
   - Thêm `compute_edge_timeout(text_length: int) -> float` trả `max(8.0, min(60.0, text_length * 0.05))` và dùng trong `_generate_tts_file`.
   - Cập nhật `create_tts_audio(text: str, *, already_cleaned: bool = False) -> tuple[str | None, bool]`: khi `already_cleaned=True`, chỉ `text.strip()` (và trả `(None, False)` nếu rỗng) thay vì gọi lại `clean_text_for_tts`.
3. Trong `app/tts/__init__.py`: re-export `TTS_CHUNK_MAX_CHARS` và `split_text_for_tts`.

- [ ] **Step 4: Chạy test xác nhận PASS**

Run: `$env:PYTHONIOENCODING='utf-8'; python -m unittest tests.test_tts_and_commands -v`
Expected: `OK` (exit code `0`).

- [ ] **Step 5: Commit Task 1**

```bash
git add app/tts/normalizer.py app/tts/engine.py app/tts/__init__.py tests/test_tts_and_commands.py
git commit -m "feat(tts): split long text at sentence boundaries and scale TTS timeouts"
```

---

### Task 2: Nâng cấp `BufferedMusicSource` & `SmartMusicAudioSource` (Soft-Pause, TTS Hold-Gate & Stop-Music-Only)

**Files:**
- Modify: `app/music/audio.py:24-320`
- Test: `tests/test_music_audio.py`

**Interfaces:**
- Produces:
  - `BufferedMusicSource.reset_fade(self) -> None`: đặt lại `_gain = 0.0` dưới `_condition` để nhạc fade-in mượt.
  - `SmartMusicAudioSource.music_paused -> bool` (property) và `set_music_paused(self, paused: bool) -> None`.
  - `SmartMusicAudioSource.is_tts_active -> bool` (property): `True` khi `_tts_source is not None or _tts_holding`.
  - `SmartMusicAudioSource.had_tts_interrupt -> bool` (property): `True` nếu nguồn này từng bị TTS giữ hoặc chèn.
  - `SmartMusicAudioSource.begin_tts_hold(self) -> bool`: bật `_tts_holding = True`, đặt `_had_tts_interrupt = True`, loại bỏ `_next` (giải phóng FFmpeg bài kế đã đệm sẵn); trả `False` nếu nguồn đã `_closed`, `_ended`, hoặc (`_music_stopped` khi chưa `_tts_holding`).
  - `SmartMusicAudioSource.end_tts_hold(self) -> float`: nhả `_tts_holding = False`, gọi `_music_source.reset_fade()` nếu còn nguồn nhạc, trả số giây đã giữ.
  - `SmartMusicAudioSource.stop_music_only(self) -> bool`: đánh dấu `_music_stopped = True`, thu hồi `_music_source` và hủy `_next` không chặn luồng đọc; trả `True` nếu TTS đang hoạt động (`_tts_source is not None or _tts_holding`), ngược lại `False`.

- [ ] **Step 1: Viết các bài test đang fail trong `tests/test_music_audio.py`**

Thêm vào `MusicAudioTests` trong `tests/test_music_audio.py`:

```python
    def test_tts_hold_pauses_music_silently_across_chunks_and_fades_back_in(self):
        for _ in range(START_FRAMES + 5):
            self.decoder.frames.put(LOUD_STEREO_FRAME)
        self.assertTrue(self.buffer.wait_until_ready(1.0))

        player = SmartMusicAudioSource(self.buffer)
        tts_frame = struct.pack("<hh", 12000, 12000) * 960
        tts_done = threading.Event()

        class OneFrameTTS:
            def __init__(self):
                self.frames = iter([tts_frame])
                self.closed = False

            def read(self):
                return next(self.frames, b"")

            def cleanup(self):
                self.closed = True

        try:
            for _ in range(START_FRAMES):
                player.read()
            pos_before_tts = player.current_seconds

            self.assertTrue(player.begin_tts_hold())
            self.assertTrue(player.is_tts_active)
            self.assertTrue(player.had_tts_interrupt)
            # Giữa lúc chờ tải TTS, phát im lặng và giữ nguyên vị trí bài hát
            self.assertEqual(player.read(), PCM_SILENCE)
            self.assertAlmostEqual(player.current_seconds, pos_before_tts)

            tts = OneFrameTTS()
            self.assertTrue(asyncio.run(player.inject_tts_stream(tts, tts_done.set)))
            self.assertEqual(player.read(), tts_frame)
            # Khi đoạn TTS 1 kết thúc nhưng vẫn đang giữ hold (chờ đoạn 2), chưa phát nhạc lại
            self.assertEqual(player.read(), PCM_SILENCE)
            self.assertTrue(tts_done.is_set())
            self.assertTrue(tts.closed)
            self.assertAlmostEqual(player.current_seconds, pos_before_tts)

            # Nhả hold -> nhạc tiếp tục từ đúng vị trí cũ và fade-in từ 0
            held = player.end_tts_hold()
            self.assertGreaterEqual(held, 0.0)
            self.assertFalse(player.is_tts_active)
            resumed_frame = player.read()
            self.assertEqual(struct.unpack_from("<hh", resumed_frame), (0, 0))
            self.assertAlmostEqual(player.current_seconds, pos_before_tts + 0.02)
        finally:
            player.cleanup()

    def test_music_paused_allows_tts_without_leaking_music_frames(self):
        for _ in range(START_FRAMES + 3):
            self.decoder.frames.put(LOUD_STEREO_FRAME)
        self.assertTrue(self.buffer.wait_until_ready(1.0))

        player = SmartMusicAudioSource(self.buffer)
        tts_frame = struct.pack("<hh", 9000, -9000) * 960
        done = threading.Event()

        class OneFrameTTS:
            def __init__(self):
                self.frames = iter([tts_frame])

            def read(self):
                return next(self.frames, b"")

            def cleanup(self):
                pass

        try:
            player.set_music_paused(True)
            self.assertTrue(player.music_paused)
            self.assertEqual(player.read(), PCM_SILENCE)
            self.assertEqual(player.current_seconds, 0.0)

            self.assertTrue(player.begin_tts_hold())
            self.assertTrue(asyncio.run(player.inject_tts_stream(OneFrameTTS(), done.set)))
            self.assertEqual(player.read(), tts_frame)
            self.assertEqual(player.read(), PCM_SILENCE)
            self.assertTrue(done.is_set())

            player.end_tts_hold()
            # Nhạc vẫn đang tạm dừng nên không được phát lọt khung nhạc nào
            self.assertEqual(player.read(), PCM_SILENCE)
            self.assertEqual(player.current_seconds, 0.0)
        finally:
            player.cleanup()

    def test_stop_music_only_lets_active_tts_finish_before_ending_source(self):
        for _ in range(START_FRAMES):
            self.decoder.frames.put(LOUD_STEREO_FRAME)
        self.assertTrue(self.buffer.wait_until_ready(1.0))

        player = SmartMusicAudioSource(self.buffer)
        tts_frame = struct.pack("<hh", 7000, 7000) * 960
        done = threading.Event()

        class TwoFrameTTS:
            def __init__(self):
                self.frames = iter([tts_frame, tts_frame])

            def read(self):
                return next(self.frames, b"")

            def cleanup(self):
                pass

        try:
            self.assertTrue(player.begin_tts_hold())
            self.assertTrue(asyncio.run(player.inject_tts_stream(TwoFrameTTS(), done.set)))
            self.assertEqual(player.read(), tts_frame)

            # Skip/Stop giữa lúc TTS đang đọc -> không cắt ngang TTS
            self.assertTrue(player.stop_music_only())
            self.assertEqual(player.read(), tts_frame)
            # Khi vẫn đang giữ hold (cho đoạn kế cùng câu), tiếp tục giữ sống source
            self.assertEqual(player.read(), PCM_SILENCE)
            self.assertTrue(done.is_set())

            # Hết chuỗi TTS -> nhả hold thì source kết thúc sạch
            player.end_tts_hold()
            self.assertEqual(player.read(), b"")
        finally:
            player.cleanup()
```

(Thêm `import asyncio` ở đầu `tests/test_music_audio.py`.)

- [ ] **Step 2: Chạy test để xác nhận FAIL**

Run: `$env:PYTHONIOENCODING='utf-8'; python -m unittest tests.test_music_audio -v`
Expected: FAIL với `AttributeError` (`begin_tts_hold`, `set_music_paused`, `stop_music_only` chưa tồn tại).

- [ ] **Step 3: Cài đặt các phương thức mới trong `app/music/audio.py`**

1. Trong `BufferedMusicSource`: thêm `reset_fade(self) -> None` đặt `self._gain = 0.0` dưới `with self._condition:`.
2. Trong `SmartMusicAudioSource`:
   - Khởi tạo `_music_paused = False`, `_tts_holding = False`, `_tts_hold_started_at: float | None = None`, `_had_tts_interrupt = False`, `_music_stopped = False`.
   - Thêm properties `music_paused`, `is_tts_active`, `had_tts_interrupt`.
   - Thêm `set_music_paused(self, paused: bool) -> None`: cập nhật `_music_paused`; khi `not paused` và `_music_source is not None` gọi `_music_source.reset_fade()` (nếu có thuộc tính `reset_fade` để tương thích `discord.PCMVolumeTransformer` trong test cũ!).
   - Thêm `begin_tts_hold(self) -> bool`: kiểm tra `self._closed or self._ended or (self._music_stopped and not self._tts_holding)`; đặt `_tts_holding = True`, `_had_tts_interrupt = True`, `_tts_hold_started_at`; lấy ra `_next` để `cleanup()` ngoài lock.
   - Thêm `end_tts_hold(self) -> float`: tắt `_tts_holding`, tính thời gian giữ, gọi `reset_fade()` trên `_music_source` nếu có.
   - Thêm `stop_music_only(self) -> bool`: đánh dấu `_music_stopped = True`, thu hồi `_music_source` qua `_retire_locked` và lấy `_next` ra ngoài lock để `_dispose`/`cleanup`; trả `bool(self._tts_source is not None or self._tts_holding)`.
   - Cập nhật `inject_tts_stream()`: kiểm tra `not self._closed and not self._ended`; khi inject thành công đặt `self._had_tts_interrupt = True`.
   - Cập nhật `read()`:
     - Khi có `_tts_source`: đọc và trả dữ liệu TTS; khi TTS kết thúc thì thu hồi `_tts_source`, gọi callback và quay vòng lặp.
     - Khi `_tts_source is None`:
       - Nếu `_tts_holding`: cập nhật `self.last_frame_at = time.monotonic()` và trả `PCM_SILENCE`.
       - Nếu `_music_stopped`: đặt `self._ended = True` và trả `b""`.
       - Nếu `_music_paused`: cập nhật `self.last_frame_at = time.monotonic()` và trả `PCM_SILENCE`.
       - Ngược lại: đọc `_music_source` như cũ.

- [ ] **Step 4: Chạy test xác nhận PASS (cả `test_music_audio` và toàn bộ suite)**

Run: `$env:PYTHONIOENCODING='utf-8'; python -m unittest tests.test_music_audio tests.test_voice_recovery -v`
Expected: `OK` (exit code `0`).

- [ ] **Step 5: Commit Task 2**

```bash
git add app/music/audio.py tests/test_music_audio.py
git commit -m "feat(music): add soft-pause, TTS hold gate, fade-in resume, and music-only stop to SmartMusicAudioSource"
```

---

### Task 3: Đồng bộ điều khiển nhạc (`player.py` & `views.py`), chống cắt TTS khi `/play`/Skip/Stop và phục hồi EOF sớm sau TTS dài

**Files:**
- Modify: `app/music/player.py:32-756`
- Modify: `app/music/views.py:34-151`
- Modify: `tests/test_voice_recovery.py:43-85` (bổ sung `pause()` / `resume()` cho `FakeVoiceClient` và thêm test)
- Test: `tests/test_voice_recovery.py`, `tests/test_tts_and_commands.py`

**Interfaces:**
- Consumes: Task 2 (`SmartMusicAudioSource.set_music_paused`, `is_tts_active`, `had_tts_interrupt`, `stop_music_only`).
- Produces:
  - `MusicPlayerMixin._tts_idle: asyncio.Event` (set khi rảnh, clear khi worker TTS đang chạy)
  - `MusicPlayerMixin._music_paused: bool` và `MusicPlayerMixin._stop_music_requested: bool`
  - `MusicPlayerMixin.is_music_paused -> bool` (property)
  - `MusicPlayerMixin.set_music_paused(self, paused: bool) -> bool` (trả `True` nếu trạng thái thay đổi; không gọi `vc.pause()` khi `_is_tts_active()` đang `True`)
  - `MusicPlayerMixin._is_tts_active(self) -> bool` (`not self._tts_idle.is_set()` hoặc `self.smart_source is not None and self.smart_source.is_tts_active`)
  - `MusicPlayerMixin.stop_music_playback(self, *, force: bool = False) -> None`
  - `MusicPlayerMixin.PREMATURE_EOF_MIN_DURATION = 15` và `PREMATURE_EOF_MARGIN_SECONDS = 5.0` (hằng số module trong `app/music/player.py`)

- [ ] **Step 1: Bổ sung `pause()` / `resume()` cho `FakeVoiceClient` và viết các bài test đang fail trong `tests/test_voice_recovery.py`**

1. Trong `FakeVoiceClient` (`tests/test_voice_recovery.py:43-84`), thêm:
```python
    def pause(self):
        if self.source is not None:
            self.paused = True

    def resume(self):
        if self.source is not None:
            self.paused = False
```
2. Thêm các bài test sau vào `VoiceRecoveryTests` trong `tests/test_voice_recovery.py`:

```python
    async def test_pause_and_skip_during_tts_do_not_freeze_or_cut_tts(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        session.autoplay = False
        first = {"id": "one", "title": "One", "stream_url": "one", "duration": 180, "fetched_at": time.time()}
        second = {"id": "two", "title": "Two", "stream_url": "two", "duration": 180, "fetched_at": time.time()}
        session.music_queue.extend((first, second))
        voice = await session.connection.ensure(self.channel)
        tts_frame = b"\x22\x11" * 1920

        class TwoFrameTTS:
            def __init__(self):
                self.frames = iter([tts_frame, tts_frame])

            def read(self):
                return next(self.frames, b"")

            def cleanup(self):
                pass

        try:
            with patch.object(discord, "FFmpegPCMAudio", FakeAudio):
                session._start_music_playback()
                await eventually(voice.is_playing)
                source = voice.source
                self.assertTrue(source.begin_tts_hold())
                session._tts_idle.clear()
                self.assertTrue(await source.inject_tts_stream(TwoFrameTTS(), lambda: None))

                # Bấm Pause giữa lúc TTS đang đọc -> KHÔNG gọi vc.pause(), vẫn đánh dấu is_music_paused=True
                self.assertTrue(session.set_music_paused(True))
                self.assertTrue(session.is_music_paused)
                self.assertFalse(voice.is_paused())
                self.assertEqual(source.read(), tts_frame)

                # Bấm Skip giữa lúc TTS đang đọc -> KHÔNG gọi vc.stop(), câu TTS đọc tiếp khung thứ 2
                session.skip_current_music()
                self.assertIs(voice.source, source)
                self.assertEqual(source.read(), tts_frame)

                # Kết thúc TTS -> source trả b"", giả lập AudioPlayer gọi voice.stop() -> sang bài 2
                source.end_tts_hold()
                session._tts_idle.set()
                self.assertEqual(source.read(), b"")
                voice.stop()
                await eventually(lambda: session.current_music is second and voice.is_playing())
        finally:
            session._tts_idle.set()
            await session.close()

    async def test_music_playback_waits_for_standalone_tts_before_playing(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        session.autoplay = False
        song = {"id": "one", "title": "One", "stream_url": "one", "duration": 60, "fetched_at": time.time()}
        session.music_queue.append(song)
        voice = await session.connection.ensure(self.channel)
        tts_source = FakeAudio("tts.mp3")
        voice.play(tts_source, after=lambda err: None)
        session._tts_idle.clear()
        try:
            with patch.object(discord, "FFmpegPCMAudio", FakeAudio):
                session._start_music_playback()
                await asyncio.sleep(0.05)
                # Chưa được cắt ngang TTS đang phát độc lập
                self.assertIs(voice.source, tts_source)

                voice.stop()
                session._tts_idle.set()
                await eventually(lambda: voice.is_playing() and isinstance(voice.source, SmartMusicAudioSource))
        finally:
            session._tts_idle.set()
            await session.close()

    async def test_premature_eof_after_long_tts_hold_refreshes_stream_at_resume_position(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        session.autoplay = False
        first = {"id": "one", "title": "One", "stream_url": "old", "duration": 240, "fetched_at": time.time()}
        second = {"id": "two", "title": "Two", "stream_url": "two", "duration": 180, "fetched_at": time.time()}
        session.music_queue.extend((first, second))
        voice = await session.connection.ensure(self.channel)
        fresh = {"stream_url": "refreshed", "fetched_at": time.time()}
        try:
            with patch.object(discord, "FFmpegPCMAudio", FakeAudio), patch.object(
                music_player, "extract_youtube_info", new_callable=AsyncMock, return_value=fresh
            ) as extract:
                session._start_music_playback()
                await eventually(voice.is_playing)
                self.assertTrue(await asyncio.to_thread(voice.source._music_source.wait_until_ready, 1.0))
                for _ in range(10):
                    voice.source.read()
                # Giả lập từng có TTS chen vào và sau đó stream YouTube đóng EOF sạch (error=None) ở 0.20s / 240s
                voice.source.begin_tts_hold()
                voice.source.end_tts_hold()
                voice.stop(None)

                await eventually(lambda: voice.is_playing() and first["stream_url"] == "refreshed")
                self.assertIs(session.current_music, first)
                self.assertEqual(session.music_queue, [second])
                self.assertTrue(voice.source._music_source.original.options["before_options"].startswith("-ss 0.200 "))
                extract.assert_awaited_once()
        finally:
            await session.close()
```

- [ ] **Step 2: Chạy test để xác nhận FAIL**

Run: `$env:PYTHONIOENCODING='utf-8'; python -m unittest tests.test_voice_recovery.VoiceRecoveryTests.test_pause_and_skip_during_tts_do_not_freeze_or_cut_tts tests.test_voice_recovery.VoiceRecoveryTests.test_music_playback_waits_for_standalone_tts_before_playing tests.test_voice_recovery.VoiceRecoveryTests.test_premature_eof_after_long_tts_hold_refreshes_stream_at_resume_position -v`
Expected: FAIL (`AttributeError: set_music_paused` / `_tts_idle`, cắt TTS, và nhảy sang bài 2 thay vì refresh).

- [ ] **Step 3: Cài đặt điều phối trong `app/music/player.py`, `app/music/views.py` và `app/session.py:close()`**

1. Trong `app/music/player.py`:
   - Thêm hằng số `PREMATURE_EOF_MIN_DURATION = 15`, `PREMATURE_EOF_MARGIN_SECONDS = 5.0`.
   - Trong `_init_music_state()`: thêm `self._music_paused: bool = False`, `self._stop_music_requested: bool = False`, `self._tts_idle = asyncio.Event(); self._tts_idle.set()`.
   - Thêm `_is_tts_active(self) -> bool`, property `is_music_paused -> bool`, và `set_music_paused(self, paused: bool) -> bool` (theo đúng đặc tả 5.3).
   - Cập nhật `pause_music` và `resume_music` gọi `self.set_music_paused(True)` / `self.set_music_paused(False)`.
   - Cập nhật `skip_current_music()`: ưu tiên gọi `self.smart_source.stop_music_only()`; chỉ gọi `vc.stop()` ngay khi `stop_music_only()` trả `False`.
   - Cập nhật `stop_music_playback(self, *, force: bool = False)`: đặt `self._stop_music_requested = True`, xóa `music_queue`, `is_looping = False`, `_music_paused = False`, gọi `skip_current_music()`; chỉ `cancel()` trực tiếp `music_task` khi `force or not self._is_tts_active()`.
   - Trong `_set_current_song()`: đặt lại `self._music_paused = False` (khi chuyển sang bài mới/skip sẽ phát bình thường).
   - Trong `_music_playback_loop()`: đầu vòng đặt `self._stop_music_requested = False`; kiểm tra `if self._stop_music_requested: break` trước khi chọn bài kế hoặc gọi `autoplay`; trong `finally` đặt lại `self._music_paused = False` và `self._stop_music_requested = False`.
   - Trong `_play_music_stream()`:
     - Chờ `self._tts_idle` (đánh thức ngay khi `_skip_music` set hoặc `_is_closing`) trước khi phát `SmartMusicAudioSource`; kiểm tra lại `connected_client() is vc` sau khi chờ.
     - Truyền `source.set_music_paused(paused)` trước `vc.play(source, after=on_finished)`; chỉ gọi `vc.pause()` nếu `paused and not self._is_tts_active()`.
     - Trả bộ 4 `(paused, lost_voice, error, had_tts_interrupt)`.
   - Trong `_watch_music_stream()`:
     - Vòng lặp điều kiện `while not finished.is_set() and not self._is_closing and (not self._skip_music.is_set() or source.is_tts_active):`.
     - Lấy `paused = self.is_music_paused`; khi `paused or source.is_tts_active`, cập nhật `last_active = now` và bỏ qua `_maybe_prepare_next(source)`.
   - Trong `_play_song()`:
     - Nếu `error is None` nhưng `had_tts_interrupt`, `duration >= PREMATURE_EOF_MIN_DURATION`, `self._resume_seconds < duration - PREMATURE_EOF_MARGIN_SECONDS`, và `not refreshed_after_error`: đặt `refreshed_after_error = True`, `song["stream_url"] = None`, log info và `continue` để tự làm mới stream tại `_resume_seconds`.
2. Trong `app/music/views.py`:
   - `build_player_embed`: dùng `is_paused = session.is_music_paused`.
   - `MusicControlView._sync_button_states`: dùng `is_paused = self.session.is_music_paused`.
   - `MusicControlView.pause_resume`: gọi `self.session.set_music_paused(not self.session.is_music_paused)`.
3. Trong `app/session.py:close()`: gọi `self.stop_music_playback(force=True)` để khi tắt bot vẫn thoát tức thì.

- [ ] **Step 4: Chạy toàn bộ test suite để xác nhận PASS**

Run: `$env:PYTHONIOENCODING='utf-8'; python -m unittest discover -s tests -v`
Expected: `OK` (exit code `0`).

- [ ] **Step 5: Commit Task 3**

```bash
git add app/music/player.py app/music/views.py app/session.py tests/test_voice_recovery.py
git commit -m "feat(music): coordinate pause/skip/stop with active TTS and recover premature EOF after long TTS holds"
```

---

### Task 4: Điều phối TTS song song cùng Phòng A, giữ nhạc xuyên chuỗi & đọc gối đầu văn bản dài (`app/session.py`)

**Files:**
- Modify: `app/session.py:15-135`
- Test: `tests/test_voice_recovery.py`

**Interfaces:**
- Consumes:
  - Task 1 (`app.tts.split_text_for_tts`, `app.tts.TTS_CHUNK_MAX_CHARS`, `app.tts.create_tts_audio(..., already_cleaned=True)`, `app.tts.cleanup_audio_file`).
  - Task 2 (`SmartMusicAudioSource.begin_tts_hold`, `end_tts_hold`, `inject_tts_stream`, `remove_tts_stream`).
  - Task 3 (`MusicPlayerMixin.is_music_paused`, `_tts_idle`, `_stop_music_requested`).
- Produces:
  - `GuildVoiceSession._music_voice_channel(self) -> discord.VoiceChannel | discord.StageChannel | None`
  - `GuildVoiceSession._is_tts_eligible(self, target) -> bool` (khóa Phòng A khi đang có phiên nhạc; luôn cho đọc khi `is_music_paused`; theo `tts_while_music` khi nhạc đang phát)
  - `GuildVoiceSession._acquire_tts_hold(self, vc: discord.VoiceClient) -> SmartMusicAudioSource | None`
  - `GuildVoiceSession._release_tts_hold(self) -> None` (nhả hold trên `SmartMusicAudioSource`, và tự gọi `vc.pause()` lại nếu `self.is_music_paused` đang `True`)
  - `GuildVoiceSession._drain_tts_burst(self, first_item: tuple) -> None` (đọc liền mạch mọi tin nhắn nối đuôi trước khi nhả nhạc)
  - `GuildVoiceSession._read_chat_message(self, text: str, author, created_at: float) -> None` (kiểm tra `TTS_MAX_AGE` một lần đầu tin, chia câu `split_text_for_tts`, nạp gối đầu đoạn kế, dọn sạch tệp tạm trong `finally`)

- [ ] **Step 1: Viết các bài test tích hợp đang fail trong `tests/test_voice_recovery.py` bao phủ cả 5 tình huống Review Focus**

Thêm vào `VoiceRecoveryTests` trong `tests/test_voice_recovery.py`:

```python
    async def test_tts_works_while_music_is_paused_and_restores_pause_without_clearing_queue(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        session.autoplay = False
        session.tts_while_music = False  # Kể cả khi tắt nút 🗣️, lúc nhạc đang tạm dừng vẫn phải đọc được
        song1 = {"id": "one", "title": "One", "stream_url": "one", "duration": 180, "fetched_at": time.time()}
        song2 = {"id": "two", "title": "Two", "stream_url": "two", "duration": 180, "fetched_at": time.time()}
        session.music_queue.extend((song1, song2))
        voice = await session.connection.ensure(self.channel)
        author = SimpleNamespace(id=10, voice=SimpleNamespace(channel=self.channel))
        tts_frame = b"\x33\x44" * 1920
        played_frames = []

        class FakeTTSAudio:
            def __init__(self, path, **options):
                self.path = path
                self.frames = iter([tts_frame, tts_frame])

            def read(self):
                return next(self.frames, b"")

            def cleanup(self):
                pass

        def make_audio(source_path, **options):
            if source_path == "tts.mp3":
                return FakeTTSAudio(source_path, **options)
            return FakeAudio(source_path, **options)

        try:
            with (
                patch.object(voice_session.discord, "VoiceChannel", FakeVoiceChannel),
                patch.object(discord, "FFmpegPCMAudio", side_effect=make_audio),
                patch.object(voice_session, "create_tts_audio", new_callable=AsyncMock, return_value=("tts.mp3", True)),
            ):
                session._start_music_playback()
                await eventually(voice.is_playing)
                self.assertTrue(session.set_music_paused(True))
                self.assertTrue(voice.is_paused())
                pos_paused = voice.source.current_seconds

                await session.enqueue_message("Xin chào khi nhạc đang dừng", author)
                await eventually(lambda: not voice.is_paused())
                # Khi đang đọc TTS lúc nhạc tạm dừng: chỉ phát TTS, không lọt khung nhạc, không tăng vị trí nhạc
                played_frames.append(voice.source.read())
                played_frames.append(voice.source.read())
                voice.source.read()  # Kết thúc TTS

                await eventually(lambda: not session._tts_busy and voice.is_paused())
                self.assertEqual(played_frames, [tts_frame, tts_frame])
                self.assertAlmostEqual(voice.source.current_seconds, pos_paused)
                self.assertTrue(session.is_music_paused)
                self.assertEqual(session.music_queue, [song2])
        finally:
            await session.close()

    async def test_tts_from_other_voice_room_is_ignored_while_room_a_plays_music(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        session.autoplay = False
        song = {"id": "one", "title": "One", "stream_url": "one", "duration": 180, "fetched_at": time.time()}
        session.music_queue.append(song)
        voice = await session.connection.ensure(self.channel)
        voice.move_to = AsyncMock()

        room_b = FakeVoiceChannel(self.guild)
        room_b.id = 2
        room_b.name = "room-b"
        author_b = SimpleNamespace(id=20, voice=SimpleNamespace(channel=room_b))
        try:
            with (
                patch.object(voice_session.discord, "VoiceChannel", FakeVoiceChannel),
                patch.object(discord, "FFmpegPCMAudio", FakeAudio),
                patch.object(voice_session, "create_tts_audio", new_callable=AsyncMock) as gen_tts,
            ):
                session._start_music_playback()
                await eventually(voice.is_playing)
                await session.enqueue_message("Tin từ phòng khác", author_b)
                await eventually(lambda: session.queue.empty() and not session._tts_busy)
                voice.move_to.assert_not_awaited()
                gen_tts.assert_not_awaited()
                self.assertFalse(voice.source.had_tts_interrupt)
        finally:
            await session.close()

    async def test_long_text_chunks_prefetch_and_keep_music_held_without_expiring_mid_message(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        session.autoplay = False
        song = {"id": "one", "title": "One", "stream_url": "one", "duration": 240, "fetched_at": time.time()}
        session.music_queue.append(song)
        voice = await session.connection.ensure(self.channel)
        author = SimpleNamespace(id=30, voice=SimpleNamespace(channel=self.channel))

        long_text = " ".join(f"Câu dài số {i} cần được đọc trọn vẹn từ đầu tới cuối." for i in range(1, 14))
        generated_chunks = []
        played_paths = []
        cleaned_paths = []
        clock_offset = 0.0
        real_monotonic = time.monotonic

        async def fake_create(chunk_text, *, already_cleaned=False):
            idx = len(generated_chunks) + 1
            generated_chunks.append((chunk_text, already_cleaned))
            return f"chunk_{idx}.mp3", False

        async def fake_play_tts(vc, audio_path, timeout):
            nonlocal clock_offset
            played_paths.append(audio_path)
            self.assertTrue(voice.source.is_tts_active)
            # Giả lập mỗi đoạn mất 20 giây -> tổng vượt xa TTS_MAX_AGE = 45s nhưng vẫn đọc hết!
            clock_offset += 20.0
            await asyncio.sleep(0)

        try:
            with (
                patch.object(voice_session.discord, "VoiceChannel", FakeVoiceChannel),
                patch.object(discord, "FFmpegPCMAudio", FakeAudio),
                patch.object(voice_session, "create_tts_audio", side_effect=fake_create),
                patch.object(voice_session, "cleanup_audio_file", side_effect=lambda p, c=False: cleaned_paths.append(p)),
                patch.object(session, "_play_tts_audio", side_effect=fake_play_tts),
                patch.object(voice_session.time, "monotonic", side_effect=lambda: real_monotonic() + clock_offset),
            ):
                session._start_music_playback()
                await eventually(voice.is_playing)

                await session.enqueue_message(long_text, author)
                await eventually(lambda: session.queue.empty() and not session._tts_busy)

                self.assertGreaterEqual(len(generated_chunks), 3)
                self.assertTrue(all(flag for _, flag in generated_chunks))
                self.assertEqual(len(played_paths), len(generated_chunks))
                self.assertEqual(cleaned_paths, played_paths)
                self.assertFalse(voice.source.is_tts_active)
        finally:
            await session.close()

    async def test_consecutive_tts_messages_keep_music_held_and_failed_chunk_cleans_prefetch(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        session.autoplay = False
        song = {"id": "one", "title": "One", "stream_url": "one", "duration": 240, "fetched_at": time.time()}
        session.music_queue.append(song)
        voice = await session.connection.ensure(self.channel)
        author = SimpleNamespace(id=31, voice=SimpleNamespace(channel=self.channel))

        hold_released_between_messages = []
        cleaned_paths = []
        call_idx = 0

        async def fake_create(chunk_text, *, already_cleaned=False):
            nonlocal call_idx
            call_idx += 1
            if call_idx == 2:
                return None, False  # Đoạn 2 lỗi tạo giọng -> vẫn phải tiếp tục và nhả hold sạch
            return f"tmp_{call_idx}.mp3", False

        async def fake_play_tts(vc, audio_path, timeout):
            hold_released_between_messages.append(voice.source.is_tts_active)
            await asyncio.sleep(0)

        try:
            with (
                patch.object(voice_session.discord, "VoiceChannel", FakeVoiceChannel),
                patch.object(discord, "FFmpegPCMAudio", FakeAudio),
                patch.object(voice_session, "create_tts_audio", side_effect=fake_create),
                patch.object(voice_session, "cleanup_audio_file", side_effect=lambda p, c=False: cleaned_paths.append(p)),
                patch.object(session, "_play_tts_audio", side_effect=fake_play_tts),
            ):
                session._start_music_playback()
                await eventually(voice.is_playing)
                original_end_hold = voice.source.end_tts_hold
                end_hold_calls = 0

                def count_end_hold():
                    nonlocal end_hold_calls
                    end_hold_calls += 1
                    return original_end_hold()

                voice.source.end_tts_hold = count_end_hold

                await session.enqueue_message("Tin một", author)
                await session.enqueue_message("Tin hai lỗi", author)
                await session.enqueue_message("Tin ba", author)
                await eventually(lambda: session.queue.empty() and not session._tts_busy)

                self.assertEqual(hold_released_between_messages, [True, True])
                self.assertEqual(end_hold_calls, 1)  # Chỉ nhả nhạc 1 lần duy nhất sau cả chuỗi 3 tin
                self.assertEqual(cleaned_paths, ["tmp_1.mp3", "tmp_3.mp3"])
                self.assertFalse(voice.source.is_tts_active)
        finally:
            await session.close()

    async def test_cancelling_long_text_mid_playback_cleans_prefetched_temp_file_and_releases_hold(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        session.autoplay = False
        song = {"id": "one", "title": "One", "stream_url": "one", "duration": 240, "fetched_at": time.time()}
        session.music_queue.append(song)
        voice = await session.connection.ensure(self.channel)
        author = SimpleNamespace(id=32, voice=SimpleNamespace(channel=self.channel))

        long_text = " ".join(f"Đoạn thử hủy số {i} đủ dài để tách thành nhiều đoạn nhỏ." for i in range(1, 10))
        chunk2_ready = asyncio.Event()
        playing_chunk1 = asyncio.Event()
        cleaned_paths = []
        created_count = 0

        async def fake_create(chunk_text, *, already_cleaned=False):
            nonlocal created_count
            created_count += 1
            path = f"prefetch_{created_count}.mp3"
            if created_count == 2:
                chunk2_ready.set()
            return path, False

        async def fake_play_tts(vc, audio_path, timeout):
            playing_chunk1.set()
            await asyncio.Future()  # Giữ đang phát đoạn 1 để test hủy giữa chừng

        try:
            with (
                patch.object(voice_session.discord, "VoiceChannel", FakeVoiceChannel),
                patch.object(discord, "FFmpegPCMAudio", FakeAudio),
                patch.object(voice_session, "create_tts_audio", side_effect=fake_create),
                patch.object(voice_session, "cleanup_audio_file", side_effect=lambda p, c=False: cleaned_paths.append(p)),
                patch.object(session, "_play_tts_audio", side_effect=fake_play_tts),
            ):
                session._start_music_playback()
                await eventually(voice.is_playing)

                await session.enqueue_message(long_text, author)
                await asyncio.wait_for(playing_chunk1.wait(), timeout=2.0)
                await asyncio.wait_for(chunk2_ready.wait(), timeout=2.0)
                self.assertTrue(voice.source.is_tts_active)

                session.worker_task.cancel()
                await asyncio.gather(session.worker_task, return_exceptions=True)

                self.assertIn("prefetch_1.mp3", cleaned_paths)
                self.assertIn("prefetch_2.mp3", cleaned_paths)
                self.assertFalse(voice.source.is_tts_active)
        finally:
            await session.close()
```

- [ ] **Step 2: Chạy các bài test mới để xác nhận FAIL**

Run: `$env:PYTHONIOENCODING='utf-8'; python -m unittest tests.test_voice_recovery.VoiceRecoveryTests.test_tts_works_while_music_is_paused_and_restores_pause_without_clearing_queue tests.test_voice_recovery.VoiceRecoveryTests.test_tts_from_other_voice_room_is_ignored_while_room_a_plays_music tests.test_voice_recovery.VoiceRecoveryTests.test_long_text_chunks_prefetch_and_keep_music_held_without_expiring_mid_message tests.test_voice_recovery.VoiceRecoveryTests.test_consecutive_tts_messages_keep_music_held_and_failed_chunk_cleans_prefetch tests.test_voice_recovery.VoiceRecoveryTests.test_cancelling_long_text_mid_playback_cleans_prefetched_temp_file_and_releases_hold -v`
Expected: FAIL (paused chặn TTS, phòng B kéo bot, không chia đoạn/nhả hold).

- [ ] **Step 3: Cài đặt điều phối song song + khóa Phòng A + đọc gối đầu trong `app/session.py`**

1. Import thêm `TTS_CHUNK_MAX_CHARS`, `split_text_for_tts` từ `app.tts`.
2. Trong `GuildVoiceSession.__init__`: thêm `self._held_music_source = None`.
3. Thêm các helper trên `GuildVoiceSession`:
   - `_music_voice_channel(self)`: khi `self.is_playing_music and not self._stop_music_requested`, trả `vc.channel` nếu đang kết nối, else `self.connection.requested_channel`; khi không có phiên nhạc trả `None`.
   - `_is_tts_eligible(self, target) -> bool`:
     - Nếu `not isinstance(target, (discord.VoiceChannel, discord.StageChannel))`: trả `False`.
     - Nếu `self.is_playing_music and not self._stop_music_requested`:
       - Nếu `not self.is_music_paused and not self.tts_while_music`: trả `False`.
       - `music_ch = self._music_voice_channel()`; nếu `music_ch is not None and target.id != music_ch.id`: trả `False`.
     - Trả `True`.
   - `_acquire_tts_hold(self, vc: discord.VoiceClient)`:
     - Lấy `music = self.smart_source`. Nếu `music is not None and vc.source is music`: gọi `music.begin_tts_hold()` -> nếu thành công lưu `self._held_music_source = music`; trả `music`, else `None`. (Không gọi `vc.resume()` trước khi tiêm TTS để tránh khung im lặng thừa hoặc race trước `inject_tts_stream`.)
   - `_release_tts_hold(self)`:
     - Nếu `self._held_music_source is not None`: gọi `self._held_music_source.end_tts_hold()` rồi gán `self._held_music_source = None`.
     - Lấy `vc = self.connection.connected_client()`. Nếu `self.is_playing_music and self.is_music_paused and vc is not None and vc.source is self.smart_source and not vc.is_paused()`: gọi `vc.pause()`.
4. Cập nhật `_playback_worker()` và `_drain_tts_burst(first_item)`:
   - Khi nhận `first_item` từ `self.queue.get()`, đặt `self._tts_busy = True` và `self._tts_idle.clear()`.
   - Gọi `_drain_tts_burst(first_item)`: lặp qua `first_item` và mọi phần tử đang có sẵn trong `self.queue` (gọi `task_done()` trong `finally` của mỗi phần tử).
   - Trong `finally` của `_playback_worker()`: luôn gọi `self._release_tts_hold()`, `self._tts_busy = False`, `self._tts_idle.set()`.
5. Cập nhật `_read_chat_message(self, text: str, author, created_at: float)`:
   - Kiểm tra `time.monotonic() - created_at >= TTS_MAX_AGE` (chỉ một lần trước khi đọc tin).
   - Xác định `target` (`resolve_member_voice_channel`, fallback `_configured_voice_channel` nếu `not Config.REQUIRE_USER_IN_VOICE`) và kiểm tra `self._is_tts_eligible(target)` — nếu `False` thì `return` ngay (không bao giờ gọi `connection.ensure(target)` cho Phòng B!).
   - Gọi `vc = await self.connection.ensure(target, wait_recovery=min(5.0, remaining_age))`; kiểm tra lại `vc is not None` và `time.monotonic() - created_at < TTS_MAX_AGE`.
   - Tách `chunks = split_text_for_tts(text, max_chars=TTS_CHUNK_MAX_CHARS)`; nếu rỗng -> `return`.
   - Tạo đoạn đầu bằng `await create_tts_audio(chunks[0], already_cleaned=True)` (với trường hợp 1 đoạn vẫn tương thích bài test cũ chỉ patch `create_tts_audio` trả `(path, is_cached)` — chú ý `AsyncMock` trong `test_tts_message_waits_for_brief_voice_recovery_instead_of_dropping` nhận mọi kwargs!).
   - Vòng lặp phát từ `index = 0` đến `len(chunks) - 1` với `next_task: asyncio.Task | None = None`:
     - Trước khi phát đoạn `index`, nếu còn `index + 1 < len(chunks)` thì khởi chạy `next_task = asyncio.create_task(create_tts_audio(chunks[index + 1], already_cleaned=True))`.
     - Nếu `audio_path` hiện tại hợp lệ:
       - Kiểm tra `vc = self.connection.connected_client()` (nếu đứt kết nối ngắn giữa đoạn dài, thử `await self.connection.ensure(target, wait_recovery=5.0)` khi không phải đổi phòng); kiểm tra lại `self._is_tts_eligible(target)`.
       - Gọi `self._acquire_tts_hold(vc)` rồi `await self._play_tts_audio(vc, audio_path, timeout=max(30.0, len(chunks[index]) * 0.5))`.
       - Cập nhật `self.last_active_time = time.monotonic()`.
       - Dọn tệp `audio_path` trong `finally` của đoạn đó (`cleanup_audio_file(audio_path, is_cached)`).
     - Lấy kết quả `(audio_path, is_cached)` từ `next_task` (nếu có) cho vòng tiếp theo; nếu bị hủy hoặc lỗi ngoài vòng `try`, hủy `next_task` và dọn tệp tạm nếu `next_task` đã tạo xong!
6. Cập nhật `_play_tts_audio(self, vc, audio_path, timeout)`:
   - Khi `music = self.smart_source` không `None` và `vc.source is music`: gọi `await music.inject_tts_stream(audio, on_finished)` trước; nếu thành công và `vc.is_paused()` thì gọi `vc.resume()` ngay để `AudioPlayer` đọc luôn khung TTS đầu tiên (không lọt nhạc vì `music_paused=True` và `_tts_holding=True`), rồi chờ `finished.wait()`.
   - Khi chưa có `smart_source`: phát trực tiếp qua `vc.play(audio, after=on_finished)`.
   - Ghi chú quan trọng: nếu `self._read_chat_message` được gọi trực tiếp ngoài `_playback_worker` (như trong unit test), đảm bảo `_release_tts_hold()` chỉ được gọi ở cuối `_drain_tts_burst` khi chạy qua worker — còn nếu gọi trực tiếp `_read_chat_message` mà `_tts_busy` là `False`, tự dọn `_release_tts_hold()` trong `finally` của `_read_chat_message`!

- [ ] **Step 4: Chạy kiểm tra cú pháp toàn bộ mã nguồn và toàn bộ test suite**

Run:
```powershell
$env:PYTHONIOENCODING='utf-8'
python -m py_compile bot.py app/config.py app/client.py app/commands.py app/responder.py app/session.py app/tts/normalizer.py app/tts/engine.py app/tts/__init__.py app/music/audio.py app/music/player.py app/music/views.py app/music/youtube.py app/voice/connection.py
python -m unittest discover -s tests -v
```
Expected: `py_compile` exit `0` không báo lỗi; toàn bộ test suite (49 test cũ + các test mới) đều `OK`.

- [ ] **Step 5: Commit Task 4**

```bash
git add app/session.py tests/test_voice_recovery.py
git commit -m "feat(session): support parallel music+TTS in same room, paused-music TTS, and prefetched long-text playback"
```
