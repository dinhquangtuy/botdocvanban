# DISCORD BOT ĐỌC VĂN BẢN TIẾNG VIỆT & YOUTUBE MUSIC TRÊN ANDROID 9 (TERMUX)

Hệ thống Discord Bot tự động tham gia Voice Room, đọc tin nhắn văn bản tiếng Việt (TTS) và phát nhạc YouTube Music, được tối ưu hóa chuyên biệt để chạy bền bỉ 24/7 trên điện thoại **Android 9 (Termux)** không cần VPS.

---

## I. TÍNH NĂNG NỔI BẬT

### 1. Hệ thống Lệnh Slash (`/`) Gợi ý Trực tiếp bằng Tiếng Việt
- Chỉ cần gõ dấu **`/`** trên ô chat Discord, danh sách toàn bộ lệnh kèm **mô tả chức năng và chú thích từng tham số bằng tiếng Việt** sẽ tự động hiện lên.
- Đồng bộ tức thì theo từng Server (`guild sync`) ngay khi bot khởi động.
- Vẫn hỗ trợ song song các lệnh dấu **`!`** quen thuộc; nếu gõ riêng dấu `!` hoặc gõ nhầm lệnh (`!pl`...), bot tự hiện bảng gợi ý tiếng Việt và không bao giờ đọc nhầm câu lệnh lên loa.

### 2. Giọng đọc AI Tự nhiên (Microsoft Edge-TTS) & Dự phòng gTTS
- Hỗ trợ giọng đọc `vi-VN-HoaiMyNeural` (nữ) và `vi-VN-NamMinhNeural` (nam) kèm bộ ngắt mạch tự động chuyển sang `gTTS` nếu mạng tới Microsoft chập chờn.
- Tích hợp bộ nhớ đệm LRU (`temp_audio/cache/`, tối đa 100 tệp ngắn) và tùy chọn chuẩn hóa Teencode tiếng Việt (`/teencode`, `/limit`).

### 3. Phát nhạc YouTube Music & Đọc Chat Chèn Nhạc (Smart TTS Interrupt)
- Tìm chọn 5 kết quả (`/play`), phát thẳng bài đầu (`/p`), nạp Playlist, tự động phát tiếp Radio Mix (`/autoplay`), tua thời gian (`/seek`), chỉnh âm lượng chống vỡ tiếng (`/vol`) và quản lý hàng đợi trực quan (`/queue`).
- Chuyển mạch mượt giữa nhạc đang phát và giọng đọc tin nhắn chat trên cùng luồng âm thanh.

### 4. Treo Phòng 24/7 Bền Bỉ & Chẩn đoán Ngắt Kết nối (`/voice`)
- Tự động `OP 7 RESUME` ngầm không rời phòng khi Wi-Fi nghẽn ngắn, vá lỗi đổi cụm máy chủ `4014` và mã hóa `DAVE` trên `discord.py 2.7.x`.
- Ghi rõ nguyên nhân ngắt kết nối bằng tiếng Việt kèm mã lỗi Discord & ping vào `bot.log`; tra cứu trực tiếp trên Discord bằng lệnh `/voice` (hoặc `/ping`, `!voice`, `!status`).

---

## II. CẤU TRÚC MÃ NGUỒN (`app/`)

```text
BotDocVanBan/
├── .env                  # Cấu hình Token, Giọng đọc & ID phòng mặc định
├── .env.example          # Mẫu cấu hình hướng dẫn
├── guild_settings.json   # Cấu hình kênh riêng của từng Server
├── requirements.txt      # Danh sách thư viện Python cần thiết
├── run.sh                # Script chạy nền và tự động khởi động lại trên Termux
├── bot.py                # Điểm khởi chạy mỏng (khóa bot.pid, chạy gói app/)
├── test_voice_termux.py  # Script kiểm tra nhanh kết nối Opus & Voice trên Termux
├── app/
│   ├── config.py         # Đọc/ghi .env, guild_settings.json & Logger xoay vòng
│   ├── client.py         # Discord Client, sự kiện Gateway/Message/Voice & đồng bộ /
│   ├── commands.py       # Danh mục lệnh tiếng Việt, Slash Commands (/) & gợi ý (!)
│   ├── responder.py      # Lớp phản hồi đồng nhất cho Interaction (/) và Message (!)
│   ├── session.py        # Điều phối GuildVoiceSession (TTS + 24/7) & VoiceManager
│   ├── voice/
│   │   └── connection.py # Kết nối Voice 24/7, RESUME ngầm, vá 4014/DAVE & chẩn đoán
│   ├── tts/
│   │   ├── normalizer.py # Từ điển Teencode & làm sạch văn bản tiếng Việt
│   │   └── engine.py     # Edge-TTS, dự phòng gTTS & bộ nhớ đệm LRU
│   └── music/
│       ├── audio.py      # Bộ đệm PCM stereo & bộ trộn luồng Nhạc + TTS
│       ├── youtube.py    # Tìm kiếm, trích xuất yt-dlp, Playlist & Autoplay Radio Mix
│       ├── player.py     # Vòng lặp phát nhạc, tua bài (seek), prefetch bài kế
│       └── views.py      # Giao diện Embed, nút điều khiển, hàng đợi & chọn 5 bài
└── tests/                # Bộ kiểm thử tự động (unittest)
```

---

## III. CÀI ĐẶT & VẬN HÀNH TRÊN TERMUX

```bash
pip install -r requirements.txt
chmod +x run.sh
./run.sh
```

> **Lưu ý để hiện khung gợi ý lệnh `/`:** Nếu bot được mời vào server từ rất lâu bằng link cũ chưa có quyền `applications.commands`, khi chạy bot hãy xem `bot.log` — bot sẽ in sẵn đường link OAuth2 một chạm để bạn cấp bổ sung quyền hiển thị gợi ý `/`.

### Chạy kiểm thử tự động
```bash
python -m unittest discover -s tests -v
```
