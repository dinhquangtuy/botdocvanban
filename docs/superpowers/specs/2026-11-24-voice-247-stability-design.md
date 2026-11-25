# Thiết kế: Ổn định Treo Phòng Voice 24/7 & Chẩn đoán Nguyên nhân Ngắt Kết nối

## 1. Bối cảnh & Vấn đề
Bot Discord đọc văn bản tiếng Việt chạy trên Android 9 (Termux) với cấu hình treo cố định 24/7 tại 1 phòng Voice (`STAY_IN_VOICE_247=true`). Thực tế vận hành gặp 2 vấn đề:
1. **Thi thoảng tự văng khỏi phòng 24/7** do cộng hưởng của:
   - Wi-Fi điện thoại tiết kiệm pin gây trễ quá 30s (`TimeoutError`) hoặc rớt TCP ngắn, khiến `discord.py 2.7.1` gọi `disconnect(cleanup=False)` gửi `OP 4 channel_id=None` (chủ động thoát phòng) thay vì `OP 7 RESUME` ngầm; nếu lần kết nối lại đầu tiên bị lỗi, vòng lặp cũ đọc lại mã `1000` trên socket đóng làm chết tiến trình poller.
   - Lỗi kẹt cờ `_disconnected = True` sau lần reconnect đầu tiên trong `discord.py 2.7.1`, khiến mỗi lần Discord chuyển cụm máy chủ Voice (`VOICE_SERVER_UPDATE`, mã `4014`) bot tưởng nhầm bị kick và tự thoát phòng.
   - Lỗi bỏ sót `OP 24 DAVE_PREPARE_EPOCH` khi bot treo một mình (`dave_session = None`) rồi có người bước vào phòng.
   - Lỗi đóng `ManagedVoiceClient` cũ sau `READY` mới gửi `OP 4 channel_id=None` không chờ xác nhận, bắn hạ luôn `ManagedVoiceClient` mới; và lỗi `channel.members` rỗng khi tắt `Intents.members`.
2. **Không biết lý do bị ngắt** vì logger `discord` bị đặt ở mức `WARNING` và không có bộ lưu lịch sử / lệnh tra cứu trạng thái kết nối ngay trên Discord.

## 2. Mục tiêu Thiết kế
1. **Giữ bot đứng yên trong phòng 24/7** qua các đợt chập chờn mạng ngắn, chuyển máy chủ Voice (`4014`), và khởi tạo mã hóa DAVE (`OP 24`) mà không sửa trực tiếp `site-packages`.
2. **Lưu vết & ghi log tiếng Việt rõ ràng** cho mọi sự kiện ngắt kết nối (mã đóng `4022`, `4014`, `4015`, `4006`, `TimeoutError` 30s, mất Main Gateway, hoặc bị kick thủ công), kèm thời điểm và độ trễ ping (`ms`).
3. **Không làm rơi tin nhắn TTS** gửi đến đúng lúc bot đang khôi phục ngầm vài giây (`waiting_for_resume`).
4. **Cung cấp lệnh mới `!voice` (bí danh `!status`, `!ping`)** dùng được ở bất kỳ kênh văn bản nào trong server để xem ngay trên Discord: trạng thái kết nối 24/7, ping Gateway/Voice, trạng thái DAVE E2EE, số lần tự `RESUME`/kết nối lại, và **thời điểm + nguyên nhân của lần ngắt kết nối gần nhất**.

## 3. Ràng buộc Toàn cục
- Python `>=3.10` (chạy thực tế trên Python 3.13/3.14 Windows & Android 9 Termux).
- Thư viện `discord.py[voice]>=2.7.1,<2.8` (giữ nguyên `requirements.txt`, không thêm thư viện ngoài).
- Không bật `Intents.members` hay `Intents.presences` (tiết kiệm RAM trên Termux).
- Mọi thông báo người dùng và log chẩn đoán viết bằng tiếng Việt rõ nghĩa.

## 4. Các Tệp Chịu Trách Nhiệm
- `voice_connection.py`: Quản lý kết nối Voice cấp thấp (`ManagedVoiceConnectionState`, `ManagedVoiceClient`, `GuildVoiceConnection`), tự `RESUME` ngầm, vá lỗi DAVE/`4014`/`READY`, đếm số lần phục hồi, lưu nguyên nhân + mốc thời gian ngắt gần nhất và xuất snapshot `diagnostics()`.
- `voice_manager.py`: Chờ khôi phục ngắn cho hàng đợi TTS (`_read_chat_message`), tổng hợp nội dung báo cáo `build_voice_status_report()`, xử lý lệnh `!voice`/`!status`/`!ping` và cập nhật bảng `!help`.
- `bot.py`: Định tuyến lệnh `!voice`/`!status`/`!ping` ở mọi kênh văn bản (kể cả khi tách riêng kênh đọc TTS và kênh nhạc, không đọc thành tiếng lệnh này), cập nhật gợi ý trong `!set` và ghi log sự kiện `on_voice_state_update`.
- `tests/test_voice_recovery.py`: Bộ kiểm thử tự động `unittest` cho toàn bộ cơ chế khôi phục Voice, lưu vết nguyên nhân và lệnh mới `!voice`/`!status`/`!ping`.
