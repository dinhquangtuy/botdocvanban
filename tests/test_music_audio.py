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
