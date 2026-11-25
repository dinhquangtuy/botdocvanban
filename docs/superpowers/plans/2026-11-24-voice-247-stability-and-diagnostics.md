# Voice 24/7 Stability & Disconnect Diagnostics Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Giữ bot treo ổn định 24/7 trong phòng Voice qua các pha chập chờn mạng/đổi máy chủ Discord, ghi rõ nguyên nhân mỗi lần bị ngắt vào `bot.log`, và bổ sung lệnh mới `!voice` (`!status`, `!ping`) để tra cứu trực tiếp trạng thái & lý do ngắt gần nhất ngay trên Discord.

**Architecture:** Mở rộng `ManagedVoiceConnectionState` và `GuildVoiceConnection` trong `voice_connection.py` làm nguồn sự thật duy nhất về vòng đời Voice (tự `RESUME` ngầm không rời phòng, vá lỗi cờ `_disconnected` và `DAVE_PREPARE_EPOCH` của `discord.py 2.7.1`, lưu bền vững thời điểm + nguyên nhân ngắt gần nhất cùng bộ đếm phục hồi). Tầng phiên `GuildVoiceSession` (`voice_manager.py`) chờ khôi phục ngắn khi đọc TTS và định dạng báo cáo chẩn đoán tiếng Việt; tầng sự kiện `bot.py` cho phép gọi `!voice`/`!status`/`!ping` ở mọi kênh văn bản mà không bị chặn hay đọc nhầm thành TTS.

**Tech Stack:** Python 3.10+, `discord.py[voice]>=2.7.1,<2.8` (`davey`, `PyNaCl`, `aiohttp`), `unittest` (`IsolatedAsyncioTestCase`).

**Spec:** `docs/superpowers/specs/2026-11-24-voice-247-stability-design.md`

## Global Constraints

- Tương thích `discord.py[voice]>=2.7.1,<2.8` mà không chỉnh sửa thư mục `site-packages` và không cài thêm gói phụ thuộc mới.
- Giữ `intents.members = False` và `intents.presences = False` để tiết kiệm bộ nhớ cho Android 9 Termux.
- Mọi dòng log chẩn đoán và nội dung phản hồi Discord sử dụng tiếng Việt rõ nghĩa, kèm mã lỗi Discord (`4022`, `4014`, `4015`, `4006`, `TimeoutError`...) và ping (`ms` hoặc `"N/A"`).
- Thư mục dự án có thể chạy độc lập trên máy/Termux chưa khởi tạo `.git`; bước kiểm tra cuối mỗi task luôn chạy `py_compile` + `python -m unittest discover -s tests -v` (chỉ chạy `git commit` nếu có `.git`).

## Review Focus

1. Người dùng gõ `!voice`, `!status` hoặc `!ping` ngay trong Kênh Đọc Văn Bản (TTS) khi đã tách riêng `music_channel_id != read_channel_id` → Bot phải trả lời bảng chẩn đoán ngay tại đó, tuyệt đối không báo lỗi bắt sang kênh nhạc và không đọc lệnh thành tiếng TTS.
2. Bot bị ngắt lúc nửa đêm (ví dụ mã `4022`), tự vào lại phòng sau 3 giây (`on_voice_state_update` đã tiêu thụ lý do tức thời), vài tiếng sau người dùng mới gõ `!voice` → Báo cáo vẫn phải giữ nguyên thời điểm và lý do của lần ngắt đó (`last_disconnect_at`, `last_disconnect_reason`), không bị xóa mất.
3. `ws.latency` hoặc `bot.latency` mang giá trị `float("inf")` hoặc `float("nan")` khi vừa khởi động / đang mất kết nối → Hàm xuất chẩn đoán không được văng `OverflowError`/`ValueError`, phải hiển thị `"N/A"`.
4. Người dùng nhắn tin chat đúng lúc Voice đang khôi phục ngầm 1–2 giây (`waiting_for_resume() == True`) → `_read_chat_message` phải chờ kết nối phục hồi (tối đa `5.0s`) rồi đọc bình thường thay vì vứt bỏ tin nhắn ngay lập tức.
5. Khi `Config.ALLOWED_USER_IDS` đang bật whitelist, người dùng không nằm trong danh sách gõ `!voice` / `!status` → Phải bị chặn ở tầng `on_message` giống các lệnh khác.

---

## Tổng quan Tệp Cần Sửa & Tạo

| Tệp | Trạng thái | Trách nhiệm |
|---|---|---|
| `voice_connection.py` | **Sửa** (`:1-490`) | (Đã có nền tảng `ManagedVoiceConnectionState` & `ManagedVoiceClient`); bổ sung lưu bền vững `last_disconnect_at`, `last_disconnect_summary`, bộ đếm `resume_count` / `reconnect_count`, hàm `diagnostics()`, và tham số `wait_recovery` cho `ensure()`. |
| `voice_manager.py` | **Sửa** (`:675-706`, `:1371-1390`, `:1476-1515`) | Chờ phục hồi ngắn trong `_read_chat_message` (`wait_recovery=5.0`), thêm `build_voice_status_report()` + `show_voice_status()` trên `GuildVoiceSession`, hỗ trợ `!voice`/`!status`/`!ping` trong `handle_command` và liệt kê vào `!help`. |
| `bot.py` | **Sửa** (`:92-230`, `:341-361`) | Cho phép gọi `!voice`, `!status`, `!ping` ở mọi kênh trong `_handle_set_channel_command`, bổ sung dòng hướng dẫn vào `!set`, và đồng bộ lý do ngắt ngoài luồng vào `GuildVoiceConnection` tại `on_voice_state_update`. |
| `tests/test_voice_recovery.py` | **Sửa** (`:500-742+`) | Kiểm thử đầy đủ lịch sử chẩn đoán bền vững, xử lý `inf`/`nan` ping, chờ phục hồi TTS, định tuyến lệnh `!voice`/`!status`/`!ping` ở mọi kênh và chặn ngoài whitelist. |

---

### Task 1: Lưu vết chẩn đoán bền vững & chờ khôi phục ngắn trong `GuildVoiceConnection`

**Files:**
- Modify: `e:\Code\BotDocVanBan\voice_connection.py:45-490`
- Test: `e:\Code\BotDocVanBan\tests\test_voice_recovery.py`

**Interfaces:**
- Consumes: `ManagedVoiceConnectionState` và `ManagedVoiceClient` hiện có trong `voice_connection.py`.
- Produces:
  - `safe_ping_ms(latency: float | None) -> int | None` (trả `None` nếu `None`, `< 0`, `math.isnan` hoặc `math.isinf`).
  - `GuildVoiceConnection.record_disconnect(reason: str, *, timestamp: str | None = None) -> None` (lưu bền vững cả biến tức thời cho sự kiện rời phòng lẫn `last_disconnect_summary: str | None`, `last_disconnect_at: str | None` định dạng `"%Y-%m-%d %H:%M:%S"`).
  - `GuildVoiceConnection.diagnostics() -> dict[str, object]` trả đúng các khóa:
    `connected: bool`, `recovering: bool`, `current_channel_id: int | None`, `current_channel_name: str | None`, `voice_ping_ms: int | None`, `dave_active: bool`, `resume_count: int`, `reconnect_count: int`, `last_disconnect_at: str | None`, `last_disconnect_reason: str | None`.
  - `GuildVoiceConnection.ensure(channel: VoiceChannel, *, wait_recovery: float = 0.0) -> discord.VoiceClient | None` (khi `waiting_for_resume()` đang `True` và `wait_recovery > 0`, thăm dò mỗi `0.2s` tối đa `wait_recovery` giây để lấy client ngay khi phục hồi xong).

- [x] **Step 1: Viết các bài test đang fail cho bộ đếm phục hồi, lưu vết bền vững sau khi `consume_disconnect_reason()`, `inf`/`nan` ping và `ensure(..., wait_recovery=...)`**

Thêm vào lớp `VoiceRecoveryTests` trong `e:\Code\BotDocVanBan\tests\test_voice_recovery.py`:

```python
    async def test_diagnostics_persists_last_disconnect_after_consume_and_handles_infinite_ping(self):
        self.gateway_ready.set()
        connection = GuildVoiceConnection(self.guild, self.gateway_ready)
        voice = await connection.ensure(self.channel)
        voice.latency = float("inf")
        try:
            connection.record_disconnect("Mã 4022 Call Terminated", timestamp="2026-11-24 15:39:14")
            consumed = connection.consume_disconnect_reason()
            self.assertEqual(consumed, "Mã 4022 Call Terminated")
            self.assertIsNone(connection.consume_disconnect_reason())

            diag = connection.diagnostics()
            self.assertTrue(diag["connected"])
            self.assertIsNone(diag["voice_ping_ms"])
            self.assertEqual(diag["last_disconnect_at"], "2026-11-24 15:39:14")
            self.assertEqual(diag["last_disconnect_reason"], "Mã 4022 Call Terminated")
        finally:
            await connection.close()

    async def test_ensure_waits_for_ongoing_recovery_when_wait_recovery_is_set(self):
        self.gateway_ready.set()
        connection = GuildVoiceConnection(self.guild, self.gateway_ready)
        voice = await connection.ensure(self.channel)
        voice.connected = False

        async def finish_resume():
            await asyncio.sleep(0.08)
            voice.connected = True

        resumer = asyncio.create_task(finish_resume())
        try:
            recovered = await connection.ensure(self.channel, wait_recovery=1.0)
            self.assertIs(recovered, voice)
        finally:
            await resumer
            await connection.close()
```

- [x] **Step 2: Chạy bộ test để xác nhận 2 bài test mới FAIL đúng kỳ vọng**

Run: `$env:PYTHONIOENCODING='utf-8'; python -m unittest tests.test_voice_recovery.VoiceRecoveryTests.test_diagnostics_persists_last_disconnect_after_consume_and_handles_infinite_ping tests.test_voice_recovery.VoiceRecoveryTests.test_ensure_waits_for_ongoing_recovery_when_wait_recovery_is_set -v`
Expected: FAIL / AttributeError do chưa có `record_disconnect`, `diagnostics`, và tham số `wait_recovery`.

- [x] **Step 3: Cài đặt `safe_ping_ms`, callback thống kê từ `ManagedVoiceConnectionState`, `record_disconnect`, `diagnostics` và `wait_recovery` trong `e:\Code\BotDocVanBan\voice_connection.py`**

- Thêm `safe_ping_ms(latency: float | None) -> int | None` dùng `math.isfinite(latency)` và `round(latency * 1000)`.
- Gắn tham chiếu `owner: GuildVoiceConnection | None = None` lên `ManagedVoiceClient` khi `GuildVoiceConnection._ensure_locked` nhận được `client`, để `ManagedVoiceConnectionState`:
  - Gọi `owner.record_disconnect(reason)` trong `_record_reason(reason)`.
  - Tăng `owner.resume_count += 1` khi `RESUME` ngầm thành công và `owner.reconnect_count += 1` khi kết nối lại phiên mới thành công trong `_poll_voice_ws`.
- Cài đặt `GuildVoiceConnection.diagnostics()` đọc trạng thái từ `self.connected_client()`, `self.waiting_for_resume()`, `getattr(client, "voice_privacy_code", None)` / `dave_session`, và các trường thống kê bền vững trên `GuildVoiceConnection`.
- Mở rộng `GuildVoiceConnection.ensure(self, channel: VoiceChannel, *, wait_recovery: float = 0.0)` để khi kết quả đầu tiên là `None` và `wait_recovery > 0`, lặp chờ từng nhịp `0.15s` (ngoài `self._lock`) trong khi `self.waiting_for_resume()` còn `True` cho tới hạn `wait_recovery` rồi thử lại.

- [x] **Step 4: Chạy lại toàn bộ test để xác nhận PASS**

Run: `$env:PYTHONIOENCODING='utf-8'; python -m py_compile e:\Code\BotDocVanBan\voice_connection.py e:\Code\BotDocVanBan\tests\test_voice_recovery.py; python -m unittest discover -s e:\Code\BotDocVanBan\tests -v`
Expected: Tất cả bài test đều `OK` (exit code `0`).

---

### Task 2: Giữ tin nhắn TTS khi đang khôi phục ngắn & Tạo báo cáo `build_voice_status_report` trong `GuildVoiceSession`

**Files:**
- Modify: `e:\Code\BotDocVanBan\voice_manager.py:675-706`, `e:\Code\BotDocVanBan\voice_manager.py:1371-1390`, `e:\Code\BotDocVanBan\voice_manager.py:1476-1515`
- Test: `e:\Code\BotDocVanBan\tests\test_voice_recovery.py`

**Interfaces:**
- Consumes: `GuildVoiceConnection.diagnostics()`, `GuildVoiceConnection.ensure(channel, wait_recovery=...)`, `safe_ping_ms(latency)` từ `voice_connection.py`.
- Produces:
  - `GuildVoiceSession.build_voice_status_report(gateway_latency: float | None = None) -> str`: chuỗi Markdown tiếng Việt hiển thị trạng thái hiện tại (`🟢 Đang kết nối` / `🟡 Đang khôi phục ngầm` / `🔴 Chưa kết nối`), phòng chờ 24/7 cấu hình, ping Gateway & Voice (`ms` hoặc `N/A`), trạng thái DAVE E2EE, số lần `RESUME` ngầm / kết nối lại, và thời điểm + lý do ngắt gần nhất.
  - `GuildVoiceSession.show_voice_status(message: discord.Message, gateway_latency: float | None = None) -> None`: gửi báo cáo qua `await message.reply(...)`.
  - `VoiceManager.handle_command`: hỗ trợ các lệnh `!voice`, `!status`, `!ping` gọi `await session.show_voice_status(message, getattr(self.bot, "latency", None))`.

- [x] **Step 1: Viết các bài test đang fail cho chờ khôi phục TTS và báo cáo `build_voice_status_report`**

Thêm vào `VoiceRecoveryTests` trong `e:\Code\BotDocVanBan\tests\test_voice_recovery.py`:

```python
    async def test_tts_message_waits_for_brief_voice_recovery_instead_of_dropping(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        voice = await session.connection.ensure(self.channel)
        voice.connected = False
        author = SimpleNamespace(voice=SimpleNamespace(channel=self.channel))

        async def restore():
            await asyncio.sleep(0.06)
            voice.connected = True

        task = asyncio.create_task(restore())
        try:
            with patch.object(voice_manager.discord, "VoiceChannel", FakeVoiceChannel), patch.object(
                voice_manager, "create_tts_audio", new_callable=AsyncMock, return_value=("cached.mp3", True)
            ), patch.object(session, "_play_tts_audio", new_callable=AsyncMock) as play_tts:
                await session._read_chat_message("xin chào", author, time.monotonic())
                play_tts.assert_awaited_once()
        finally:
            await task
            await session.close()

    async def test_build_voice_status_report_shows_room_pings_counters_and_last_reason(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        await session.connection.ensure(self.channel)
        session.connection.resume_count = 2
        session.connection.reconnect_count = 1
        session.connection.record_disconnect("Mã 4022 Call Terminated", timestamp="2026-11-24 15:39:14")
        try:
            report = session.build_voice_status_report(gateway_latency=float("nan"))
            self.assertIn("🟢 Đang kết nối", report)
            self.assertIn("N/A", report)
            self.assertIn("2", report)
            self.assertIn("2026-11-24 15:39:14", report)
            self.assertIn("Mã 4022 Call Terminated", report)
        finally:
            await session.close()
```

- [x] **Step 2: Chạy test mới để xác nhận FAIL**

Run: `$env:PYTHONIOENCODING='utf-8'; python -m unittest tests.test_voice_recovery.VoiceRecoveryTests.test_tts_message_waits_for_brief_voice_recovery_instead_of_dropping tests.test_voice_recovery.VoiceRecoveryTests.test_build_voice_status_report_shows_room_pings_counters_and_last_reason -v`
Expected: FAIL do `_read_chat_message` chưa truyền `wait_recovery` và chưa có `build_voice_status_report`.

- [x] **Step 3: Cập nhật `_read_chat_message`, `build_voice_status_report`, `show_voice_status`, `show_help` và `VoiceManager.handle_command` trong `e:\Code\BotDocVanBan\voice_manager.py`**

- Trong `_read_chat_message`: tính thời gian còn lại `remaining = TTS_MAX_AGE - (time.monotonic() - created_at)`, gọi `await self.connection.ensure(target, wait_recovery=min(5.0, max(0.0, remaining)))`.
- Cài đặt `build_voice_status_report(self, gateway_latency: float | None = None) -> str` và `show_voice_status(self, message: discord.Message, gateway_latency: float | None = None) -> None`.
- Thêm dòng `• !voice (hoặc !status / !ping) : Kiểm tra trạng thái Voice 24/7, ping & lý do ngắt kết nối gần nhất` vào `show_help()`, và thêm nhánh `elif cmd in ("!voice", "!status", "!ping"):` vào `VoiceManager.handle_command()`.

- [x] **Step 4: Chạy toàn bộ test suite kiểm chứng**

Run: `$env:PYTHONIOENCODING='utf-8'; python -m py_compile e:\Code\BotDocVanBan\voice_manager.py e:\Code\BotDocVanBan\tests\test_voice_recovery.py; python -m unittest discover -s e:\Code\BotDocVanBan\tests -v`
Expected: Tất cả bài test đều `OK`.

---

### Task 3: Kích hoạt lệnh `!voice` / `!status` / `!ping` toàn Server trong `bot.py` & Kiểm thử đầu-cuối

**Files:**
- Modify: `e:\Code\BotDocVanBan\bot.py:92-230`, `e:\Code\BotDocVanBan\bot.py:341-361`
- Test: `e:\Code\BotDocVanBan\tests\test_voice_recovery.py`

**Interfaces:**
- Consumes: `GuildVoiceSession.show_voice_status(message, gateway_latency)` từ `voice_manager.py`, `GuildVoiceConnection.record_disconnect(reason)` & `consume_disconnect_reason()` từ `voice_connection.py`.
- Produces:
  - Hỗ trợ gõ `!voice`, `!status`, `!ping` ở **mọi kênh văn bản** trong server (kể cả kênh đọc TTS khi tách riêng kênh nhạc, không đọc thành tiếng TTS), đồng thời vẫn tuân thủ `Config.ALLOWED_USER_IDS`.
  - Lưu bền vững lý do ngắt vào `session.connection.record_disconnect(...)` khi `on_voice_state_update` phát hiện bot rời phòng mà chưa có mã đóng từ Voice WebSocket.

- [x] **Step 1: Viết các bài test đang fail cho định tuyến lệnh `!voice`/`!status` ở kênh TTS tách biệt và kiểm tra whitelist**

Thêm vào `VoiceRecoveryTests` trong `e:\Code\BotDocVanBan\tests\test_voice_recovery.py`:

```python
    async def test_voice_status_command_works_in_read_only_tts_channel_and_respects_whitelist(self):
        import bot as bot_module

        guild = SimpleNamespace(id=99, name="ProdServer", unavailable=False, voice_client=None, get_channel=lambda cid: None)
        replies = []

        async def fake_reply(content, **kwargs):
            replies.append(content)

        msg = SimpleNamespace(
            author=SimpleNamespace(id=123, bot=False, display_name="Admin", voice=None),
            guild=guild,
            channel=SimpleNamespace(id=777, name="kenh-doc-tts"),
            content="!voice",
            clean_content="!voice",
            reply=AsyncMock(side_effect=fake_reply),
        )
        try:
            with patch.object(Config, "ALLOWED_USER_IDS", {999}), patch.object(
                Config, "get_guild_config", return_value={"read_channel_id": 777, "music_channel_id": 888, "voice_channel_id": 0}
            ):
                await bot_module.on_message(msg)
                self.assertEqual(replies, [])

            with patch.object(Config, "ALLOWED_USER_IDS", set()), patch.object(
                Config, "get_guild_config", return_value={"read_channel_id": 777, "music_channel_id": 888, "voice_channel_id": 0}
            ), patch.object(bot_module.voice_manager, "handle_message", new_callable=AsyncMock) as tts_handler:
                await bot_module.on_message(msg)
                self.assertEqual(len(replies), 1)
                self.assertIn("ProdServer", replies[0])
                tts_handler.assert_not_awaited()
        finally:
            await bot_module.voice_manager.remove_guild(guild)
```

- [x] **Step 2: Chạy test mới để xác nhận FAIL**

Run: `$env:PYTHONIOENCODING='utf-8'; python -m unittest tests.test_voice_recovery.VoiceRecoveryTests.test_voice_status_command_works_in_read_only_tts_channel_and_respects_whitelist -v`
Expected: FAIL vì khi `music_channel_id=888` khác `read_channel_id=777`, `bot.py` hiện chặn mọi lệnh khác `!set*`/`!limit`/`!teencode` ở kênh đọc TTS và trả lời câu nhắc sang kênh `#888`.

- [x] **Step 3: Mở rộng `_handle_set_channel_command` và `on_voice_state_update` trong `e:\Code\BotDocVanBan\bot.py`**

- Trong `_handle_set_channel_command(message, raw_content)`:
  - Cho phép `lower in ("!voice", "!status", "!ping")` đi vào hàm: lấy `session = voice_manager.get_session(guild)`, gọi `await session.show_voice_status(message, gateway_latency=client.latency)` và `return True`.
  - Thêm dòng `• !voice (hoặc !status / !ping) : Xem trạng thái kết nối Voice 24/7 & lý do ngắt gần nhất` vào phản hồi của lệnh `!set`.
- Trong `on_voice_state_update`: nếu `session.connection.consume_disconnect_reason()` trả về `None` (ngắt mà chưa qua Voice WS close frame), gọi `session.connection.record_disconnect(fallback_reason)` rồi mới `consume_disconnect_reason()` để `!voice` luôn tra cứu lại được lần rời phòng này.

- [x] **Step 4: Chạy kiểm tra cú pháp và toàn bộ test suite dự án**

Run: `$env:PYTHONIOENCODING='utf-8'; python -m py_compile e:\Code\BotDocVanBan\bot.py e:\Code\BotDocVanBan\voice_connection.py e:\Code\BotDocVanBan\voice_manager.py e:\Code\BotDocVanBan\tests\test_voice_recovery.py; python -m unittest discover -s e:\Code\BotDocVanBan\tests -v`
Expected: Toàn bộ test suite báo `OK`, không có lỗi hay cảnh báo mới.

- [x] **Step 5: Lưu commit (nếu thư mục có kho `.git`)**

```powershell
if (Test-Path e:\Code\BotDocVanBan\.git) {
    git -C e:\Code\BotDocVanBan add bot.py voice_connection.py voice_manager.py tests/test_voice_recovery.py docs/superpowers/
    git -C e:\Code\BotDocVanBan commit -m "feat(voice): stabilize 24/7 voice session and add !voice diagnostics command"
}
```

---

## Hướng dẫn Kiểm tra Lệnh Mới (`!voice` / `!status` / `!ping`)

### 1. Kiểm tra tự động bằng dòng lệnh (Windows / Termux)
```bash
python -m py_compile bot.py voice_connection.py voice_manager.py tests/test_voice_recovery.py
python -m unittest discover -s tests -v
```
- **Kỳ vọng:** Toàn bộ bài test báo `OK` (bao gồm kiểm thử `RESUME` ngầm, vá `4014`/`DAVE_PREPARE_EPOCH`, lưu lý do ngắt bền vững và định tuyến lệnh `!voice` ở mọi kênh).

### 2. Kiểm tra kết nối Voice cơ sở trên Termux (tùy chọn trước khi treo thật)
```bash
python test_voice_termux.py
```
- **Kỳ vọng:** In `Opus loaded True`, vào phòng `TARGET_VOICE_CHANNEL_ID` trong 3 giây rồi thoát sạch với mã `0`.

### 3. Kiểm tra trực tiếp lệnh mới trên Discord khi chạy `bash run.sh` (hoặc `python bot.py`)
1. **Kiểm tra trạng thái bình thường:**
   - Gõ `!voice` (hoặc `!status`, `!ping`) tại bất kỳ kênh chat nào trong server (kể cả kênh đọc TTS).
   - **Kỳ vọng:** Bot phản hồi bảng chẩn đoán có `🟢 Đang kết nối`, đúng tên phòng 24/7, độ trễ Gateway/Voice tính bằng `ms`, trạng thái DAVE E2EE, số lần `RESUME`/kết nối lại = `0`, và không đọc câu lệnh `!voice` lên loa.
2. **Giả lập sự cố bị ngắt để kiểm tra ghi nhận nguyên nhân:**
   - Trên ứng dụng Discord, chuột phải vào tên Bot trong phòng Voice 24/7 → bấm **Ngắt kết nối (Disconnect)**.
   - Chờ 2–5 giây để bot tự động quay lại phòng 24/7.
   - Gõ lại `!voice` (hoặc mở `bot.log` xem dòng cuối).
   - **Kỳ vọng:**
     - Bot đã tự vào lại phòng 24/7.
     - Phản hồi của `!voice` hiển thị chính xác mốc giờ vừa ngắt ở mục **Lần ngắt gần nhất** kèm lý do (`Mã 4014 Disconnected` / `Bị ngắt từ phía Discord...`), và `bot.log` có dòng `[WARNING]` tương ứng.
