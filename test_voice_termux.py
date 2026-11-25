import asyncio
import logging
import os
import shutil
import sys

import discord
from dotenv import load_dotenv

logger = logging.getLogger("VoiceDiag")


async def check_voice(token: str, voice_id: int) -> int:
    intents = discord.Intents.default()
    intents.voice_states = True
    client = discord.Client(intents=intents)
    exit_code = 1

    @client.event
    async def on_ready():
        nonlocal exit_code
        try:
            channel = client.get_channel(voice_id) or await client.fetch_channel(voice_id)
            logger.info("Đang kết nối vào Voice %s (%s).", channel.name, channel.id)
            voice = await channel.connect(timeout=15.0, reconnect=True, self_deaf=True)
            logger.info("Đã kết nối Voice.")
            await asyncio.sleep(3)
            await voice.disconnect()
            exit_code = 0
        except Exception:
            logger.exception("Kiểm tra kết nối Voice thất bại.")
        finally:
            await client.close()

    async with client:
        await client.start(token)
    return exit_code


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    load_dotenv()
    token = os.getenv("DISCORD_TOKEN", "").strip(' "')
    voice_id = os.getenv("TARGET_VOICE_CHANNEL_ID", "").strip(' "')
    if not token or not voice_id.isdecimal() or int(voice_id) <= 0:
        logger.error("Cần DISCORD_TOKEN và TARGET_VOICE_CHANNEL_ID để kiểm tra Voice.")
        return 2

    logger.info("Python %s, discord.py %s, FFmpeg %s", sys.version.split()[0], discord.__version__, shutil.which("ffmpeg"))
    logger.info("PyNaCl Voice %s", discord.voice_client.has_nacl)
    termux_opus = "/data/data/com.termux/files/usr/lib/libopus.so"
    if not discord.opus.is_loaded() and os.path.exists(termux_opus):
        try:
            discord.opus.load_opus(termux_opus)
        except OSError:
            logger.exception("Không nạp được Opus trên Termux.")
    logger.info("Opus loaded %s", discord.opus.is_loaded())
    return asyncio.run(check_voice(token, int(voice_id)))


if __name__ == "__main__":
    sys.exit(main())
