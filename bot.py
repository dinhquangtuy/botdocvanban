"""
Điểm khởi chạy chính của Discord Bot Đọc Văn Bản Tiếng Việt & Phát Nhạc YouTube.
Tương thích với run.sh trên Android 9 Termux: quản lý khóa tiến trình (bot.pid) và chạy gói app/.
"""

import asyncio
import errno
import os
import sys

from app.client import (
    client,
    on_disconnect,
    on_message,
    on_ready,
    on_resumed,
    on_voice_state_update,
    run_client,
    tree,
    voice_manager,
)
from app.config import ROOT_DIR, Config, logger

PID_FILE = os.path.join(ROOT_DIR, "bot.pid")
ALREADY_RUNNING = 73

__all__ = [
    "ALREADY_RUNNING",
    "PID_FILE",
    "acquire_instance_lock",
    "client",
    "main",
    "on_disconnect",
    "on_message",
    "on_ready",
    "on_resumed",
    "on_voice_state_update",
    "run_client",
    "tree",
    "voice_manager",
]


def acquire_instance_lock():
    """Giữ file mở trong suốt phiên để hệ điều hành tự nhả khóa khi tiến trình thoát."""
    lock_file = open(PID_FILE, "a+b", buffering=0)
    try:
        lock_file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                lock_file.close()
                return None
            raise

        lock_file.truncate(0)
        lock_file.write(str(os.getpid()).encode("ascii"))
        return lock_file
    except Exception:
        lock_file.close()
        raise


async def main() -> int:
    errors = Config.validate()
    if errors:
        for err in errors:
            logger.error(err)
        return 2

    lock_file = acquire_instance_lock()
    if lock_file is None:
        logger.info("Bot đã chạy trong thư mục này.")
        return ALREADY_RUNNING

    with lock_file:
        return await run_client()


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        logger.info("Người dùng đã bấm Ctrl+C để dừng bot.")
        sys.exit(130)
