#!/data/data/com.termux/files/usr/bin/bash

# ==============================================================================
# SCRIPT CHẠY VÀ TỰ ĐỘNG KHỞI ĐỘNG LẠI CHO DISCORD BOT TRÊN TERMUX (ANDROID 9)
# ==============================================================================

echo "--------------------------------------------------------"
echo "  KHỞI ĐỘNG DISCORD BOT ĐỌC VĂN BẢN TIẾNG VIỆT"
echo "--------------------------------------------------------"

# 1. Giữ cho CPU của Android không bị ngủ sâu (Wake Lock)
if command -v termux-wake-lock &> /dev/null; then
    termux-wake-lock
    echo "--> [OK] Đã kích hoạt termux-wake-lock để chống tắt tiến trình ngầm."
else
    echo "--> [Lưu ý] Hãy bấm 'Acquire Wakelock' trên thanh thông báo Termux để bot không bị ngủ khi tắt màn hình."
fi

# Chuyển vào thư mục chứa script
cd "$(dirname "$0")" || exit 1

release_wake_lock() {
    if command -v termux-wake-unlock &> /dev/null; then
        termux-wake-unlock
    fi
}

bot_pid=
stop_bot() {
    trap '' SIGINT SIGTERM
    if [ -n "$bot_pid" ]; then
        kill -TERM "$bot_pid" 2>/dev/null || true
        wait "$bot_pid" 2>/dev/null || true
    fi
    release_wake_lock
    exit 0
}
trap stop_bot SIGINT SIGTERM

# 2. Vòng lặp tự động chạy lại nếu bot bị mất mạng hoặc văng
retry_delay=5
while true; do
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] Đang khởi động bot.py..."
    started_at=$SECONDS
    python bot.py &
    bot_pid=$!
    wait "$bot_pid"
    EXIT_CODE=$?
    bot_pid=

    if [ "$EXIT_CODE" -eq 73 ]; then
        # Phiên kia tiếp tục giữ wake lock.
        exit "$EXIT_CODE"
    elif [ "$EXIT_CODE" -eq 0 ] || [ "$EXIT_CODE" -eq 130 ]; then
        break
    elif [ "$EXIT_CODE" -eq 2 ]; then
        release_wake_lock
        exit "$EXIT_CODE"
    fi

    if (( SECONDS - started_at >= 60 )); then
        retry_delay=5
    fi
    echo "--> [Cảnh báo] Bot bị dừng (Mã thoát: $EXIT_CODE)."
    echo "--> Khởi động lại sau $retry_delay giây. Nhấn Ctrl+C để dừng."
    sleep "$retry_delay"
    retry_delay=$(( retry_delay * 2 ))
    if (( retry_delay > 60 )); then
        retry_delay=60
    fi
done

release_wake_lock
