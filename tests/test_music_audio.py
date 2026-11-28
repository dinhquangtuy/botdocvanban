import asyncio
import audioop
import os
import queue
import struct
import threading
import unittest

os.environ["LOG_TO_FILE"] = "false"

from app.music.audio import MAX_PCM_PEAK, PCM_SILENCE, START_FRAMES, BufferedMusicSource, SmartMusicAudioSource


LOUD_STEREO_FRAME = struct.pack("<hh", 32000, -32000) * 960


class QueuedDecoder:
    def __init__(self):
        self.frames = queue.Queue()
        self.closed = threading.Event()

    def read(self):
        return self.frames.get(timeout=2.0)

    def cleanup(self):
        self.closed.set()


class MusicAudioTests(unittest.TestCase):
    def setUp(self):
        self.decoder = QueuedDecoder()
        self.buffer = BufferedMusicSource(self.decoder, volume=1.5)

    def tearDown(self):
        self.buffer.cleanup()
        self.decoder.frames.put(b"")
        self.assertTrue(self.decoder.closed.wait(timeout=2.0))

    def test_boost_limits_pcm_peaks_and_fades_in_without_unbalancing_stereo(self):
        for _ in range(START_FRAMES):
            self.decoder.frames.put(LOUD_STEREO_FRAME)
        self.assertTrue(self.buffer.wait_until_ready(1.0))
        frames = [self.buffer.read() for _ in range(START_FRAMES)]
        self.assertEqual(struct.unpack_from("<hh", frames[0]), (0, 0))
        self.assertTrue(all(audioop.max(frame, 2) <= MAX_PCM_PEAK for frame in frames))
        left, right = struct.unpack_from("<hh", frames[-1])
        self.assertGreater(left, 28000)
        self.assertLessEqual(abs(left + right), 1)

    def test_buffering_sends_silence_without_advancing_song_position(self):
        player = SmartMusicAudioSource(self.buffer)
        try:
            self.assertEqual(player.read(), PCM_SILENCE)
            self.assertEqual(player.current_seconds, 0.0)
            for _ in range(START_FRAMES):
                self.decoder.frames.put(LOUD_STEREO_FRAME)
            self.assertTrue(self.buffer.wait_until_ready(1.0))
            for _ in range(START_FRAMES):
                self.assertNotEqual(player.read(), PCM_SILENCE)

            position = START_FRAMES * 0.02
            self.assertEqual(player.read(), PCM_SILENCE)
            self.assertAlmostEqual(player.current_seconds, position)
            for _ in range(START_FRAMES):
                self.decoder.frames.put(LOUD_STEREO_FRAME)
            self.assertTrue(self.buffer.wait_until_ready(1.0))
            self.assertNotEqual(player.read(), PCM_SILENCE)
            self.assertAlmostEqual(player.current_seconds, position + 0.02)
        finally:
            player.cleanup()

    def test_short_clip_plays_even_if_it_ends_before_buffer_is_full(self):
        self.decoder.frames.put(LOUD_STEREO_FRAME)
        self.decoder.frames.put(b"")
        self.assertTrue(self.buffer.wait_until_ready(1.0))
        self.assertNotEqual(self.buffer.read(), PCM_SILENCE)
        self.assertEqual(self.buffer.read(), b"")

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
