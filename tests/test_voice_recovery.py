import asyncio
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ["LOG_TO_FILE"] = "false"

import aiohttp
import discord
from app import session as voice_session
from app.config import Config
from app.music import player as music_player
from app.music.audio import SmartMusicAudioSource
from app.music.views import MusicControlView, QueueEditor, build_player_embed
from app.session import GuildVoiceSession, VoiceManager
from app.tts import engine as tts_engine
from app.voice.connection import GuildVoiceConnection, ManagedVoiceClient


class FakeVoiceChannel:
    def __init__(self, guild):
        self.guild = guild
        self.id = 1
        self.name = "voice"
        self.members = [SimpleNamespace(bot=False)]
        self.attempts = 0

    async def connect(self, *, timeout, reconnect, self_deaf, cls):
        self.attempts += 1
        if not reconnect or cls is not ManagedVoiceClient:
            raise AssertionError("discord.py reconnect was disabled")
        await asyncio.sleep(0)
        self.guild.voice_client = FakeVoiceClient(self)
        return self.guild.voice_client


class FakeVoiceClient:
    def __init__(self, channel):
        self.channel = channel
        self.connected = True
        self.source = None
        self.after = None
        self.paused = False
        self.play_calls = 0

    def is_connected(self):
        return self.connected

    def is_playing(self):
        return self.source is not None and not self.paused

    def is_paused(self):
        return self.paused

    def pause(self):
        if self.source is not None:
            self.paused = True

    def resume(self):
        if self.source is not None:
            self.paused = False

    def play(self, source, *, after):
        self.play_calls += 1
        self.source = source
        self.after = after

    def stop(self, error=None):
        source, self.source = self.source, None
        self.paused = False
        if source is not None:
            self.after(error)
            source.cleanup()

    async def disconnect(self, *, force):
        self.connected = False
        self.stop()
        self.cleanup()

    def cleanup(self):
        if self.channel.guild.voice_client is self:
            self.channel.guild.voice_client = None

    def send_audio_packet(self, data, *, encode):
        pass


class FakeAudio(discord.AudioSource):
    def __init__(self, url="fake", **options):
        self.url = url
        self.options = options
        self.closed = False

    def read(self):
        return bytes(3840)

    def cleanup(self):
        self.closed = True


class ShortAudio(FakeAudio):
    def __init__(self, url, **options):
        super().__init__(url, **options)
        sample = b"\x01\x10" if url == "one" else b"\xff\xef"
        self.frames = iter([sample * 1920] * 3)

    def read(self):
        return next(self.frames, b"")


class FakePlayerMessage:
    def __init__(self, panel):
        self.panel = panel
        self.edits = 0

    async def edit(self, **panel):
        self.panel = panel
        self.edits += 1
        return self


class FakeTextChannel:
    def __init__(self):
        self.messages = []

    async def send(self, **panel):
        message = FakePlayerMessage(panel)
        self.messages.append(message)
        return message


async def eventually(predicate, timeout=4.0):
    async def check():
        while not predicate():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(check(), timeout=timeout)


class VoiceRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.gateway_ready = asyncio.Event()
        self.guild = SimpleNamespace(id=42, name="test", unavailable=False, voice_client=None)
        self.channel = FakeVoiceChannel(self.guild)
        self.guild.get_channel = lambda channel_id: self.channel

    async def test_concurrent_connect_waits_for_gateway_and_shares_one_client(self):
        connection = GuildVoiceConnection(self.guild, self.gateway_ready)
        self.assertIsNone(await connection.ensure(self.channel))
        self.assertEqual(self.channel.attempts, 0)
        self.gateway_ready.set()
        users = await asyncio.gather(*(connection.ensure(self.channel) for _ in range(5)))
        self.assertEqual(self.channel.attempts, 1)
        self.assertTrue(all(voice is self.guild.voice_client for voice in users))
        await connection.close()

    async def test_internal_resume_gets_a_grace_period_before_replacement(self):
        self.gateway_ready.set()
        connection = GuildVoiceConnection(self.guild, self.gateway_ready)
        voice = await connection.ensure(self.channel)
        voice.connected = False
        self.assertIsNone(await connection.ensure(self.channel))
        self.assertEqual(self.channel.attempts, 1)
        voice.connected = True
        self.assertIs(await connection.ensure(self.channel), voice)

        voice.connected = False
        self.assertIsNone(await connection.ensure(self.channel))
        with patch("app.voice.connection.time", SimpleNamespace(monotonic=lambda: time.monotonic() + 60)):
            recovered = await connection.ensure(self.channel)
        self.assertIsNot(recovered, voice)
        self.assertEqual(self.channel.attempts, 2)
        await connection.close()

    async def test_replacing_voice_cancels_previous_poller_before_disconnect(self):
        poller = asyncio.create_task(asyncio.sleep(60))
        client = object.__new__(ManagedVoiceClient)
        client._connection = SimpleNamespace(_runner=poller)
        client.channel = SimpleNamespace(guild=SimpleNamespace(voice_client=client))

        async def close_voice(*, force):
            self.assertTrue(poller.cancelled())
            self.assertTrue(force)

        with patch.object(discord.VoiceClient, "disconnect", side_effect=close_voice):
            await client.disconnect(force=True)

    async def test_full_gateway_ready_rebinds_channel_and_closes_uncached_voice(self):
        manager = VoiceManager(SimpleNamespace(guilds=[]))
        manager.gateway_ready()
        session = manager.get_session(self.guild)
        previous_voice = await session.connection.ensure(self.channel)
        previous_voice.latency = 0.045
        manager.gateway_disconnected()
        updated_guild = SimpleNamespace(id=self.guild.id, name="updated", unavailable=False, voice_client=None)
        updated_channel = FakeVoiceChannel(updated_guild)
        updated_guild.get_channel = lambda channel_id: updated_channel
        try:
            self.assertIsNone(session.connection.diagnostics()["last_disconnect_reason"])
            self.assertIs(manager.get_session(updated_guild), session)
            self.assertIs(session.connection.requested_channel, updated_channel)
            manager.gateway_ready()
            voice = await session.connection.ensure(updated_channel)
            self.assertIs(voice, updated_guild.voice_client)
            self.assertFalse(previous_voice.is_connected())
            diag = session.connection.diagnostics()
            self.assertTrue(diag["last_disconnect_reason"])
            self.assertIn("Main Gateway", diag["last_disconnect_reason"])
            self.assertIn("45ms", diag["last_disconnect_reason"])
            self.assertIsNotNone(diag["last_disconnect_at"])
            self.assertEqual(diag["reconnect_count"], 1)
        finally:
            await manager.shutdown_all()

    async def test_standby_off_does_not_join_and_active_music_prevents_idle_disconnect(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        try:
            with patch.object(Config, "STAY_IN_VOICE_247", False), patch.object(
                voice_session.discord, "VoiceChannel", FakeVoiceChannel
            ):
                session.wake_voice_monitor()
                await asyncio.sleep(0)
                self.assertIsNone(self.guild.voice_client)

            voice = await session.connection.ensure(self.channel)
            voice.play(FakeAudio(), after=lambda error: None)
            await session.connection.maintain(None, lambda: False, lambda client: True)
            self.assertIs(self.guild.voice_client, voice)
        finally:
            await session.close()

    async def test_music_resumes_at_played_position_after_new_voice_connection(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        session.autoplay = False
        first = {"id": "one", "title": "One", "stream_url": "one", "fetched_at": time.time()}
        second = {"id": "two", "title": "Two", "stream_url": "two", "fetched_at": time.time()}
        session.music_queue.extend((first, second))
        old_voice = await session.connection.ensure(self.channel)
        try:
            with patch.object(discord, "FFmpegPCMAudio", FakeAudio):
                session._start_music_playback()
                await eventually(old_voice.is_playing)
                self.assertTrue(await asyncio.to_thread(old_voice.source._music_source.wait_until_ready, 1.0))
                for _ in range(5):
                    old_voice.source.read()

                self.gateway_ready.clear()
                old_voice.connected = False
                old_voice.cleanup()
                old_voice.stop(ConnectionError("network down"))
                await eventually(lambda: session.smart_source is None)
                self.assertEqual(session.music_queue, [second])
                self.assertIs(session.current_music, first)
                self.assertEqual(self.channel.attempts, 1)

                self.gateway_ready.set()
                await eventually(lambda: bool(self.guild.voice_client and self.guild.voice_client.is_playing()))
                voice = self.guild.voice_client
                audio = voice.source._music_source.original
                self.assertTrue(audio.options["before_options"].startswith("-ss 0.100 "))
                self.assertEqual(audio.url, "one")
                voice.stop()
                await eventually(lambda: session.current_music is second and voice.is_playing())
                self.assertEqual(voice.source._music_source.original.url, "two")
        finally:
            await session.close()
        self.assertIsNone(self.guild.voice_client)

    async def test_ffmpeg_error_refreshes_stream_without_reconnecting_voice(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        session.autoplay = False
        song = {"title": "One", "stream_url": "old", "fetched_at": time.time()}
        session.music_queue.append(song)
        voice = await session.connection.ensure(self.channel)
        fresh = {"stream_url": "new", "fetched_at": time.time()}
        try:
            with patch.object(discord, "FFmpegPCMAudio", FakeAudio), patch.object(
                music_player, "extract_youtube_info", new_callable=AsyncMock, return_value=fresh
            ) as extract:
                session._start_music_playback()
                await eventually(voice.is_playing)
                self.assertTrue(await asyncio.to_thread(voice.source._music_source.wait_until_ready, 1.0))
                voice.source.read()
                voice.stop(OSError("test FFmpeg failure"))
                await eventually(lambda: voice.is_playing() and song["stream_url"] == "new")
                self.assertIs(self.guild.voice_client, voice)
                self.assertEqual(self.channel.attempts, 1)
                self.assertTrue(voice.source._music_source.original.options["before_options"].startswith("-ss 0.020 "))
                extract.assert_awaited_once()
        finally:
            await session.close()

    async def test_seek_keeps_old_audio_until_ready_and_the_latest_request_wins(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        session.autoplay = False
        session.music_queue.append(
            {"title": "One", "stream_url": "one", "duration": 60, "fetched_at": time.time()}
        )
        voice = await session.connection.ensure(self.channel)
        first_seek_started = threading.Event()
        release_first_seek = threading.Event()
        pending_first_seek = None

        class SlowSeek(FakeAudio):
            def read(self):
                if self.options["before_options"].startswith("-ss 10.000 "):
                    first_seek_started.set()
                    if not release_first_seek.wait(3.0):
                        raise TimeoutError("first seek did not finish")
                return super().read()

        try:
            with patch.object(discord, "FFmpegPCMAudio", SlowSeek):
                session._start_music_playback()
                await eventually(voice.is_playing)
                player = voice.source
                initial_buffer = player._music_source
                pending_first_seek = asyncio.create_task(session.seek_to_seconds(10))
                self.assertTrue(await asyncio.to_thread(first_seek_started.wait, 1.0))
                self.assertIs(player._music_source, initial_buffer)

                self.assertTrue(await session.seek_to_seconds(20))
                self.assertEqual(player.current_seconds, 20.0)
                release_first_seek.set()
                self.assertFalse(await pending_first_seek)
                self.assertEqual(player.current_seconds, 20.0)
        finally:
            release_first_seek.set()
            if pending_first_seek is not None:
                await asyncio.gather(pending_first_seek, return_exceptions=True)
            await session.close()

    async def test_prebuffered_song_uses_same_audio_player_and_same_panel(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        session.autoplay = False
        channel = FakeTextChannel()
        songs = [
            {"title": title, "duration": 7, "stream_url": url, "fetched_at": time.time(), "channel": channel}
            for title, url in [("One", "one"), ("Two", "two")]
        ]
        session.music_queue.extend(songs)
        voice = await session.connection.ensure(self.channel)
        try:
            with patch.object(discord, "FFmpegPCMAudio", ShortAudio):
                session._start_music_playback()
                await eventually(lambda: voice.is_playing() and voice.source._next is not None and channel.messages)
                player = voice.source
                panel = channel.messages[0]
                self.assertEqual(panel.panel["embed"].fields[0].value, "1. Two")
                self.assertTrue(await asyncio.to_thread(player._music_source.wait_until_ready, 1.0))
                first = [player.read() for _ in range(3)]
                second = player.read()
                self.assertTrue(all(len(frame) == 3840 for frame in first + [second]))
                self.assertNotEqual(second, bytes(3840))
                await eventually(lambda: session.current_music is songs[1] and "Two" in panel.panel["embed"].title)
                self.assertIs(session.player_message, panel)
                self.assertEqual(len(channel.messages), 1)
                self.assertEqual(voice.play_calls, 1)
                self.assertEqual(session.music_queue, [])
                self.assertAlmostEqual(player.current_seconds, 0.02)

                player.read()
                player.read()
                self.assertEqual(player.read(), b"")
                voice.stop()
                await eventually(lambda: panel.panel["embed"] is None)
                self.assertIs(session.player_message, panel)
        finally:
            await session.close()

    async def test_remove_prebuffered_song_prevents_it_from_playing(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        session.autoplay = False
        first = {"title": "One", "duration": 7, "stream_url": "one", "fetched_at": time.time()}
        second = {"title": "Two", "duration": 7, "stream_url": "two", "fetched_at": time.time()}
        session.music_queue.extend((first, second))
        voice = await session.connection.ensure(self.channel)
        try:
            with patch.object(discord, "FFmpegPCMAudio", ShortAudio):
                session._start_music_playback()
                await eventually(lambda: voice.is_playing() and voice.source._next is not None)
                player = voice.source
                self.assertTrue(session.remove_queued_song(second))
                self.assertTrue(await asyncio.to_thread(player._music_source.wait_until_ready, 1.0))
                for _ in range(3):
                    self.assertTrue(player.read())
                self.assertEqual(player.read(), b"")
                self.assertIs(player.active_song, first)
                self.assertEqual(session.music_queue, [])
        finally:
            await session.close()

    async def test_failed_prebuffer_leaves_first_song_and_uses_normal_fallback(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        session.autoplay = False
        current = {"title": "One", "duration": 7, "stream_url": "one", "fetched_at": time.time()}
        upcoming = {"title": "Two", "duration": 7, "stream_url": "two", "fetched_at": time.time()}
        session.music_queue.extend((current, upcoming))
        voice = await session.connection.ensure(self.channel)
        opened = []

        def decode(url, **options):
            failed_preparation = url == "two" and url not in opened
            opened.append(url)
            audio = ShortAudio(url, **options)
            if failed_preparation:
                audio.frames = iter(())
            return audio

        try:
            with patch.object(discord, "FFmpegPCMAudio", side_effect=decode):
                session._start_music_playback()
                await eventually(lambda: voice.is_playing() and session._next_attempt is upcoming and session.prefetch_task.done())
                first = voice.source
                self.assertIsNone(first._next)
                self.assertTrue(await asyncio.to_thread(first._music_source.wait_until_ready, 1.0))
                for _ in range(3):
                    self.assertNotEqual(first.read(), b"")
                self.assertEqual(first.read(), b"")
                voice.stop()
                await eventually(lambda: session.current_music is upcoming and voice.is_playing())
                self.assertEqual(opened, ["one", "two", "two"])
                self.assertEqual(voice.play_calls, 2)
        finally:
            await session.close()

    async def test_queue_editor_can_remove_a_duplicate_title_from_later_page(self):
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        songs = [{"title": "Same title"} for _ in range(30)]
        session.music_queue.extend(songs)
        editor = QueueEditor(session)
        interaction = SimpleNamespace(response=SimpleNamespace(edit_message=AsyncMock()))
        try:
            self.assertEqual(len(editor.remove_song.options), 20)
            await editor.next_page.callback(interaction)
            self.assertEqual(len(editor.remove_song.options), 10)
            editor.remove_song._values = [editor.remove_song.options[4].value]
            await editor.remove_song.callback(interaction)
            self.assertEqual(len(session.music_queue), 29)
            self.assertFalse(any(song is songs[24] for song in session.music_queue))
            self.assertIs(session.music_queue[24], songs[25])
        finally:
            await session.close()

    async def test_seek_and_volume_do_not_wait_for_a_blocked_audio_read(self):
        started = threading.Event()
        release = threading.Event()
        old = FakeAudio()
        new = FakeAudio()

        def slow_read():
            started.set()
            if not release.wait(3):
                raise TimeoutError("test read did not finish")
            return bytes(3840)

        old.read = slow_read
        player = SmartMusicAudioSource(discord.PCMVolumeTransformer(old))
        read_task = asyncio.create_task(asyncio.to_thread(player.read))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            await asyncio.wait_for(asyncio.to_thread(player.set_volume, 0.25), 0.5)
            await asyncio.wait_for(player.replace_music_stream(discord.PCMVolumeTransformer(new), 8), 0.5)
            self.assertFalse(old.closed)
        finally:
            release.set()
            await read_task
            await asyncio.to_thread(player.cleanup)
        self.assertTrue(old.closed and new.closed)
        self.assertAlmostEqual(player.current_seconds, 8.02)

    async def test_tts_queue_drops_oldest_and_expired_messages(self):
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        gate = asyncio.Event()

        async def wait_on_first(*args):
            await gate.wait()

        try:
            with patch.object(session, "_read_chat_message", side_effect=wait_on_first):
                await session.enqueue_message("in flight", None)
                await asyncio.sleep(0)
                for i in range(voice_session.TTS_QUEUE_SIZE + 1):
                    await session.enqueue_message(str(i), None)
                self.assertEqual(session.queue.qsize(), voice_session.TTS_QUEUE_SIZE)
                self.assertEqual(session.queue.get_nowait()[0], "1")
                session.queue.task_done()
            with patch.object(session.connection, "ensure", new_callable=AsyncMock) as ensure:
                await session._read_chat_message("expired", None, time.monotonic() - 60)
                ensure.assert_not_awaited()
        finally:
            await session.close()

    async def test_cancelled_tts_generation_does_not_publish_partial_cache(self):
        started = asyncio.Event()

        async def partial_audio(text, destination):
            Path(destination).write_bytes(b"partial")
            started.set()
            await asyncio.Future()

        with tempfile.TemporaryDirectory() as cache, patch.object(tts_engine, "CACHE_DIR", cache), patch.object(
            tts_engine, "_generate_tts_file", side_effect=partial_audio
        ):
            task = asyncio.create_task(tts_engine.create_tts_audio("xin chao"))
            await asyncio.wait_for(started.wait(), timeout=1.0)
            self.assertEqual(list(Path(cache).glob("*.mp3")), [])
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(list(Path(cache).iterdir()), [])

    def _make_client_stub(self):
        loop = asyncio.get_running_loop()
        return SimpleNamespace(
            _connection=SimpleNamespace(loop=loop, user=SimpleNamespace(id=999), _remove_voice_client=lambda k: None),
            loop=loop,
            ws=SimpleNamespace(socket=SimpleNamespace(closed=False)),
        )

    async def test_voice_server_migration_4014_succeeds_after_prior_reconnect(self):
        from discord.voice_state import ConnectionFlowState

        client_stub = self._make_client_stub()
        channel_stub = SimpleNamespace(
            id=100,
            name="24-7",
            guild=SimpleNamespace(id=1, name="test", change_voice_state=AsyncMock(), get_channel=lambda cid: channel_stub, me=None),
            _get_voice_client_key=lambda: (1, "guild_id"),
        )
        vc = ManagedVoiceClient(client_stub, channel_stub)
        channel_stub.guild.voice_client = vc
        connection = GuildVoiceConnection(channel_stub.guild, self.gateway_ready)
        vc.owner = connection
        state = vc._connection
        try:
            state.state = ConnectionFlowState.connected
            await state.disconnect(cleanup=False)
            await state.voice_state_update({"channel_id": None, "session_id": "s1"})
            state.state = ConnectionFlowState.set_guild_voice_state
            await state.voice_state_update({"channel_id": "100", "session_id": "s1"})
            state.state = ConnectionFlowState.connected

            self.assertFalse(state._disconnected.is_set())
            close = discord.ConnectionClosed(SimpleNamespace(close_code=4014), shard_id=None, code=4014)
            state.ws = SimpleNamespace(latency=0.032, close=AsyncMock(), poll_event=AsyncMock(
                side_effect=[close, asyncio.CancelledError()],
            ))
            await state.voice_server_update({"guild_id": "1", "endpoint": "voice.discord.media", "token": "token"})
            with patch.object(state, "_potential_reconnect", return_value=True):
                await state._poll_voice_ws(reconnect=True)
            diag = connection.diagnostics()
            self.assertEqual(diag["reconnect_count"], 1)
            self.assertTrue(diag["last_disconnect_reason"])
            self.assertIn("4014", diag["last_disconnect_reason"])
            self.assertIn("32ms", diag["last_disconnect_reason"])
        finally:
            state._socket_reader.stop()

    async def test_dave_prepare_epoch_initializes_session_when_bot_was_alone_in_247_room(self):
        from discord.gateway import DiscordVoiceWebSocket

        client_stub = self._make_client_stub()
        channel_stub = SimpleNamespace(
            id=100,
            name="24-7",
            guild=SimpleNamespace(id=1, name="test"),
            _get_voice_client_key=lambda: (1, "guild_id"),
        )
        vc = ManagedVoiceClient(client_stub, channel_stub)
        state = vc._connection
        ws = DiscordVoiceWebSocket(SimpleNamespace(), loop=asyncio.get_running_loop(), hook=state.hook)
        ws._connection = state
        ws.send_as_json = AsyncMock()
        ws.send_binary = AsyncMock()
        state.ws = ws
        try:
            await ws.received_message({
                "op": DiscordVoiceWebSocket.SESSION_DESCRIPTION,
                "d": {"mode": "aead_xchacha20_poly1305_rtpsize", "secret_key": [0] * 32, "dave_protocol_version": 0},
                "seq": 1,
            })
            self.assertIsNone(state.dave_session)

            await ws.received_message({
                "op": DiscordVoiceWebSocket.DAVE_PREPARE_EPOCH,
                "d": {"epoch": 1, "protocol_version": 1},
                "seq": 2,
            })
            self.assertIsNotNone(state.dave_session)
            ws.send_binary.assert_awaited_once()
        finally:
            state._socket_reader.stop()

    async def test_transient_voice_ws_timeout_resumes_without_leaving_channel(self):
        from discord.voice_state import ConnectionFlowState

        change_voice_state = AsyncMock()
        client_stub = self._make_client_stub()
        channel_stub = SimpleNamespace(
            id=100,
            name="24-7",
            guild=SimpleNamespace(
                id=1,
                name="test",
                change_voice_state=change_voice_state,
                me=SimpleNamespace(voice=SimpleNamespace(self_deaf=True, self_mute=False)),
            ),
            _get_voice_client_key=lambda: (1, "guild_id"),
        )
        vc = ManagedVoiceClient(client_stub, channel_stub)
        channel_stub.guild.voice_client = vc
        connection = GuildVoiceConnection(channel_stub.guild, self.gateway_ready)
        vc.owner = connection
        state = vc._connection
        state.state = ConnectionFlowState.connected
        state.session_id = "sess"
        state.token = "tok"
        state.endpoint = "voice.discord.media"

        events = [asyncio.TimeoutError(), asyncio.CancelledError()]
        state.ws = SimpleNamespace(
            latency=0.05,
            close=AsyncMock(),
            poll_event=AsyncMock(side_effect=lambda: (_ for _ in ()).throw(events.pop(0))),
        )
        connect_calls = []
        recovering_during_resume = []

        async def fake_connect(*, reconnect, timeout, self_deaf, self_mute, resume):
            connect_calls.append(resume)
            recovering_during_resume.append(connection.diagnostics()["recovering"])
            state.state = ConnectionFlowState.connected

        try:
            with patch("discord.voice_state.ExponentialBackoff.delay", return_value=0.0), patch.object(
                state, "_connect", side_effect=fake_connect
            ):
                await state._poll_voice_ws(reconnect=True)
            self.assertEqual(connect_calls, [True])
            change_voice_state.assert_not_awaited()
            diag = connection.diagnostics()
            self.assertEqual(diag["resume_count"], 1)
            with self.subTest("Đang phục hồi khi bắt tay Voice"):
                self.assertEqual(recovering_during_resume, [True])
            with self.subTest("Không dùng lại lý do đã phục hồi"):
                self.assertIsNone(connection.consume_disconnect_reason())
            with self.subTest("Giữ mã lỗi trong báo cáo"):
                self.assertIn("TimeoutError", diag["last_disconnect_reason"])
        finally:
            state._socket_reader.stop()

    async def test_uncached_old_voice_disconnect_after_ready_does_not_send_channel_none(self):
        from discord.voice_state import ConnectionFlowState

        change_voice_state = AsyncMock()
        client_stub = self._make_client_stub()
        old_guild = SimpleNamespace(id=1, name="test", voice_client=None, change_voice_state=change_voice_state)
        channel_stub = SimpleNamespace(id=100, name="24-7", guild=old_guild, _get_voice_client_key=lambda: (1, "guild_id"))
        old_vc = ManagedVoiceClient(client_stub, channel_stub)
        old_vc._connection.state = ConnectionFlowState.connected
        old_vc._connection.ws = SimpleNamespace(close=AsyncMock())

        await old_vc.disconnect(force=True)
        change_voice_state.assert_not_awaited()
        old_vc._connection.ws.close.assert_awaited_once()
        self.assertFalse(old_vc.is_connected())

    async def test_maintain_keeps_bot_in_active_room_when_members_intent_is_disabled(self):
        self.gateway_ready.set()
        connection = GuildVoiceConnection(self.guild, self.gateway_ready)
        standby = FakeVoiceChannel(self.guild)
        standby.id = 1
        standby.name = "standby-247"

        active_room = FakeVoiceChannel(self.guild)
        active_room.id = 2
        active_room.name = "user-room"
        active_room.members = [SimpleNamespace(id=555, bot=True)]
        active_room.voice_states = {555: SimpleNamespace(), 777: SimpleNamespace()}
        self.guild._state = SimpleNamespace(self_id=555)
        self.guild.get_member = lambda uid: None

        voice = await connection.ensure(active_room)
        voice.move_to = AsyncMock()
        try:
            await connection.maintain(standby, lambda: False, lambda vc: False)
            voice.move_to.assert_not_awaited()
        finally:
            await connection.close()

    async def test_voice_disconnect_logs_human_readable_reason_and_close_code(self):
        from discord.voice_state import ConnectionFlowState

        client_stub = self._make_client_stub()
        channel_stub = SimpleNamespace(
            id=100,
            name="24-7",
            guild=SimpleNamespace(id=1, name="Server247", voice_client=None, change_voice_state=AsyncMock(), me=None),
            _get_voice_client_key=lambda: (1, "guild_id"),
        )
        vc = ManagedVoiceClient(client_stub, channel_stub)
        state = vc._connection
        state.state = ConnectionFlowState.connected
        state._disconnected.set()
        ws_stub = SimpleNamespace(close_code=4022)
        state.ws = SimpleNamespace(
            latency=0.04,
            close=AsyncMock(),
            poll_event=AsyncMock(
                side_effect=discord.errors.ConnectionClosed(ws_stub, shard_id=None, code=4022)
            ),
        )
        try:
            with self.assertLogs("DiscordTTSBot", level="WARNING") as captured:
                await state._poll_voice_ws(reconnect=True)
            joined = "\n".join(captured.output)
            self.assertIn("4022", joined)
            self.assertIn("Server247", joined)
        finally:
            state._socket_reader.stop()

    async def test_inner_resume_completes_on_op9_and_falls_back_on_4006_or_oserror(self):
        from discord.gateway import DiscordVoiceWebSocket
        from discord.voice_state import ConnectionFlowState

        change_voice_state = AsyncMock()
        client_stub = self._make_client_stub()
        channel_stub = SimpleNamespace(
            id=100,
            name="24-7",
            guild=SimpleNamespace(id=1, name="test", change_voice_state=change_voice_state, me=None),
            _get_voice_client_key=lambda: (1, "guild_id"),
        )
        vc = ManagedVoiceClient(client_stub, channel_stub)
        state = vc._connection
        state.state = ConnectionFlowState.connected
        state.session_id = "sess"
        state.token = "tok"
        state.endpoint = "voice.discord.media"
        state.secret_key = [1] * 32
        old_ws = SimpleNamespace(seq_ack=42, close=AsyncMock(), latency=0.03)
        state.ws = old_ws

        resumed_ws = DiscordVoiceWebSocket(SimpleNamespace(), loop=asyncio.get_running_loop(), hook=state.hook)
        resumed_ws._connection = state

        async def fake_poll():
            await resumed_ws.received_message({"op": DiscordVoiceWebSocket.RESUMED, "d": None, "seq": 43})

        resumed_ws.poll_event = fake_poll
        resumed_ws.close = AsyncMock()
        try:
            with patch.object(state, "_connect_websocket", AsyncMock(return_value=resumed_ws)) as connect_ws:
                await state._inner_connect(reconnect=True, self_deaf=True, self_mute=False, resume=True)
            connect_ws.assert_awaited_once_with(True)
            old_ws.close.assert_awaited_once_with(4000)
            change_voice_state.assert_not_awaited()
            self.assertIs(state.state, ConnectionFlowState.connected)
            self.assertEqual(resumed_ws.secret_key, [1] * 32)

            # Kiểm tra fallback khi RESUME thất bại (4006) và lần reconnect đầu gặp OSError mạng:
            poll_errors = [asyncio.TimeoutError(), asyncio.CancelledError()]
            resumed_ws.poll_event = AsyncMock(side_effect=lambda: (_ for _ in ()).throw(poll_errors.pop(0)))
            attempts = []

            async def flaky_connect(*, reconnect, timeout, self_deaf, self_mute, resume):
                attempts.append(resume)
                if resume:
                    raise discord.errors.ConnectionClosed(SimpleNamespace(close_code=4006), shard_id=None, code=4006)
                if len(attempts) == 2:
                    raise OSError("temporary network unreachable")
                state.state = ConnectionFlowState.connected

            with patch("app.voice.connection.ExponentialBackoff.delay", return_value=0.0), patch.object(
                state, "_connect", side_effect=flaky_connect
            ):
                await state._poll_voice_ws(reconnect=True)
            self.assertEqual(attempts, [True, False, False])
        finally:
            state._socket_reader.stop()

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

    async def test_recovery_wait_does_not_start_a_new_join_if_voice_is_lost(self):
        self.gateway_ready.set()
        connection = GuildVoiceConnection(self.guild, self.gateway_ready)
        voice = await connection.ensure(self.channel)
        voice.connected = False

        async def lose_voice():
            await asyncio.sleep(0)
            self.guild.voice_client = None

        loss = asyncio.create_task(lose_voice())
        try:
            self.assertIsNone(await connection.ensure(self.channel, wait_recovery=0.1))
            self.assertEqual(self.channel.attempts, 1)
        finally:
            await loss
            await connection.close()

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
            with patch.object(voice_session.discord, "Member", SimpleNamespace), patch.object(
                voice_session.discord, "VoiceChannel", FakeVoiceChannel
            ), patch.object(
                voice_session, "create_tts_audio", new_callable=AsyncMock, return_value=("cached.mp3", True)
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

    async def test_voice_status_command_works_in_read_only_tts_channel_and_respects_whitelist(self):
        import app.client as bot_module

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
                for alias in ("!voice", "!status", "!ping"):
                    msg.content = msg.clean_content = alias
                    await bot_module.on_message(msg)
            self.assertEqual(replies, [])

            with patch.object(Config, "ALLOWED_USER_IDS", {123}), patch.object(
                Config, "get_guild_config", return_value={"read_channel_id": 777, "music_channel_id": 888, "voice_channel_id": 0}
            ), patch.object(bot_module.voice_manager, "handle_message", new_callable=AsyncMock) as tts_handler:
                for channel_id in (777, 888, 999):
                    for alias in ("!voice", "!status", "!ping"):
                        with self.subTest(channel_id=channel_id, alias=alias):
                            msg.channel.id = channel_id
                            msg.content = msg.clean_content = alias
                            replies.clear()
                            await bot_module.on_message(msg)
                            self.assertEqual(len(replies), 1)
                            self.assertIn("CHẨN ĐOÁN KẾT NỐI VOICE 24/7", replies[0])
                            self.assertIn("ProdServer", replies[0])
                tts_handler.assert_not_awaited()

            # Giả lập on_voice_state_update khi bot rời phòng mà chưa có mã đóng Voice WS trước đó:
            with patch.object(bot_module.client._connection, "user", SimpleNamespace(id=555)):
                bot_member = SimpleNamespace(id=555, guild=guild)
                before = SimpleNamespace(channel=SimpleNamespace(id=200, name="zZZ"))
                after = SimpleNamespace(channel=None)
                await bot_module.on_voice_state_update(bot_member, before, after)
                diag = bot_module.voice_manager.get_session(guild).connection.diagnostics()
                self.assertIn("ping: N/A", diag["last_disconnect_reason"])
                self.assertIsNotNone(diag["last_disconnect_at"])
        finally:
            await bot_module.voice_manager.remove_guild(guild)

    async def test_voice_status_reports_gateway_dns_failure_after_recovery(self):
        import app.client as bot_module

        gateway_client = bot_module.client
        manager = VoiceManager(gateway_client)
        manager.gateway_ready()
        session = manager.get_session(self.guild)
        session.connection.record_disconnect("Mã 4022 Call Terminated", timestamp="2026-11-24 15:39:14")
        message = SimpleNamespace(
            author=SimpleNamespace(id=123, bot=False),
            guild=self.guild,
            content="!voice",
            reply=AsyncMock(),
        )
        old_ws = SimpleNamespace(
            sequence=1, gateway="wss://gateway.discord.gg", session_id="previous", latency=0.045,
        )
        dns_error_type = getattr(aiohttp, "ClientConnectorDNSError", aiohttp.ClientConnectorError)
        dns_error = dns_error_type(
            SimpleNamespace(host="gateway.discord.gg", port=443, ssl=True),
            socket.gaierror(socket.EAI_NONAME, "No address associated with hostname"),
        )

        try:
            with (
                patch.object(bot_module, "voice_manager", manager),
                patch.object(Config, "ALLOWED_USER_IDS", {123}),
                patch.object(gateway_client, "ws", old_ws),
                patch.object(gateway_client, "dispatch"),
                patch.object(gateway_client, "is_closed", side_effect=(False, False, True)),
                patch("discord.client.DiscordWebSocket.from_client", side_effect=dns_error),
                patch("discord.client.ExponentialBackoff.delay", return_value=0.0),
                self.assertLogs("discord.client", level="ERROR"),
            ):
                await gateway_client.connect()
                await bot_module.on_resumed()
                await bot_module.on_message(message)
            report, = message.reply.await_args.args
            self.assertIn("4022", report)
            self.assertRegex(report, r"Lỗi DNS Main Gateway gần nhất.*\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")
            self.assertIn(type(dns_error).__name__, report)
        finally:
            await manager.shutdown_all()

    async def test_ws_4022_reason_not_overwritten_by_voice_state_none_and_counts_reconnect(self):
        import app.client as bot_module
        from discord.voice_state import ConnectionFlowState

        bot_module.voice_manager.gateway_ready()
        session = bot_module.voice_manager.get_session(self.guild)
        connection = session.connection

        client_stub = self._make_client_stub()
        channel_stub = SimpleNamespace(
            id=self.channel.id,
            name="24-7",
            guild=SimpleNamespace(
                id=self.guild.id,
                name=self.guild.name,
                voice_client=None,
                change_voice_state=AsyncMock(),
                get_channel=lambda cid: channel_stub,
                me=None,
            ),
            _get_voice_client_key=lambda: (self.guild.id, "guild_id"),
        )
        vc = ManagedVoiceClient(client_stub, channel_stub)
        vc.owner = connection
        self.guild.voice_client = vc
        connection._owned_client = vc
        state = vc._connection
        state.state = ConnectionFlowState.connected
        ws_stub = SimpleNamespace(close_code=4022)
        state.ws = SimpleNamespace(
            latency=0.035,
            close=AsyncMock(),
            poll_event=AsyncMock(side_effect=discord.errors.ConnectionClosed(ws_stub, shard_id=None, code=4022)),
        )
        try:
            # 1. Voice WS nhận mã 4022 trước, ngay giữa lúc _potential_reconnect đang chờ thì VOICE_STATE_UPDATE(None) tới:
            async def race_during_potential_reconnect():
                await state.voice_state_update({"channel_id": None, "session_id": "s1"})
                return False

            with patch.object(state, "_potential_reconnect", side_effect=race_during_potential_reconnect):
                await state._poll_voice_ws(reconnect=True)
            self.guild.voice_client = None

            with patch.object(bot_module.client._connection, "user", SimpleNamespace(id=555)):
                bot_member = SimpleNamespace(id=555, guild=self.guild)
                before = SimpleNamespace(channel=SimpleNamespace(id=self.channel.id, name="24-7"))
                after = SimpleNamespace(channel=None)
                await bot_module.on_voice_state_update(bot_member, before, after)

                self.assertIn("4022", connection.diagnostics()["last_disconnect_reason"])

                # 2. Khi bot tự kết nối lại vào phòng 24/7, reconnect_count phải tăng lên 1:
                rejoined = await connection.ensure(self.channel)
                self.assertIsNotNone(rejoined)
                diag_after_rejoin = connection.diagnostics()
                self.assertEqual(diag_after_rejoin["reconnect_count"], 1)
                self.assertIn("4022", diag_after_rejoin["last_disconnect_reason"])

                # 3. Khi bot chủ động đóng kết nối (idle/shutdown), không được ghi đè lý do 4022 cũ:
                await connection.close()
                await bot_module.on_voice_state_update(bot_member, before, after)
                self.assertIn("4022", connection.diagnostics()["last_disconnect_reason"])
        finally:
            state._socket_reader.stop()
            await bot_module.voice_manager.remove_guild(self.guild)

    async def test_context_labels_handles_nan_and_none_latency_safely(self):
        client_stub = self._make_client_stub()
        channel_stub = SimpleNamespace(
            id=100,
            name="24-7",
            guild=SimpleNamespace(id=1, name="test"),
            _get_voice_client_key=lambda: (1, "guild_id"),
        )
        vc = ManagedVoiceClient(client_stub, channel_stub)
        state = vc._connection
        try:
            state.ws = SimpleNamespace(latency=float("nan"))
            self.assertEqual(state._context_labels()[2], "N/A")
            state.ws = SimpleNamespace(latency=None)
            self.assertEqual(state._context_labels()[2], "N/A")
        finally:
            state._socket_reader.stop()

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

    async def test_stop_and_views_pause_sync_during_tts_without_cutting_tts_or_triggering_autoplay(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        session.autoplay = True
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
            with patch.object(discord, "FFmpegPCMAudio", FakeAudio), patch.object(
                music_player, "extract_related_song", new_callable=AsyncMock
            ) as related:
                session._start_music_playback()
                await eventually(voice.is_playing)
                source = voice.source

                # Khi không có TTS: pause gọi vc.pause() để tiết kiệm CPU, views đồng bộ theo session.is_music_paused
                self.assertTrue(session.set_music_paused(True))
                self.assertTrue(voice.is_paused())
                self.assertIn("⏸️", build_player_embed(session).description)
                view = MusicControlView(session)
                pause_btn = next(c for c in view.children if getattr(c, "custom_id", None) == "btn_pause")
                self.assertEqual(str(pause_btn.emoji), "▶️")

                self.assertTrue(session.set_music_paused(False))
                self.assertFalse(voice.is_paused())
                self.assertIn("▶️", build_player_embed(session).description)

                # Khi có TTS: bấm nút Pause trên View không đóng băng TTS; bấm Stop không cắt TTS và không chạy autoplay
                self.assertTrue(source.begin_tts_hold())
                session._tts_idle.clear()
                self.assertTrue(await source.inject_tts_stream(TwoFrameTTS(), lambda: None))

                interaction = SimpleNamespace(
                    response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                )
                await view.pause_resume.callback(interaction)
                self.assertTrue(session.is_music_paused)
                self.assertFalse(voice.is_paused())
                self.assertIn("⏸️", build_player_embed(session).description)
                self.assertEqual(source.read(), tts_frame)

                session.stop_music_playback()
                self.assertEqual(session.music_queue, [])
                self.assertFalse(session.is_music_paused)
                self.assertIs(voice.source, source)
                self.assertEqual(source.read(), tts_frame)

                source.end_tts_hold()
                session._tts_idle.set()
                self.assertEqual(source.read(), b"")
                voice.stop()
                await eventually(lambda: not session.is_playing_music and session.current_music is None)
                related.assert_not_awaited()
        finally:
            session._tts_idle.set()
            await session.close()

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
                patch.object(voice_session, "time", SimpleNamespace(monotonic=lambda: real_monotonic() + clock_offset)),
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
                await asyncio.sleep(0)
                self.assertTrue(voice.source.is_tts_active)

                session.worker_task.cancel()
                await asyncio.gather(session.worker_task, return_exceptions=True)

                self.assertIn("prefetch_1.mp3", cleaned_paths)
                self.assertIn("prefetch_2.mp3", cleaned_paths)
                self.assertFalse(voice.source.is_tts_active)
        finally:
            await session.close()

    async def test_tts_falls_back_to_standalone_play_when_music_source_already_ended(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        voice = await session.connection.ensure(self.channel)
        tts_frame = b"\x44\x55" * 1920
        created_tts = []
        music_after = asyncio.Event()

        class ShortEOFMusic(FakeAudio):
            def read(self):
                return b""

        class FakeTTSAudio:
            def __init__(self, path, **options):
                self.path = path
                self.frames = iter([tts_frame])
                self.closed = False
                created_tts.append(self)

            def read(self):
                return next(self.frames, b"")

            def cleanup(self):
                self.closed = True

        music = SmartMusicAudioSource(ShortEOFMusic("song"))
        session.smart_source = music
        voice.play(music, after=lambda err=None: music_after.set())
        self.assertEqual(music.read(), b"")
        self.assertTrue(music._ended)

        try:
            with patch.object(discord, "FFmpegPCMAudio", FakeTTSAudio):
                play_task = asyncio.create_task(session._play_tts_audio(voice, "tts.mp3", 1.0))
                await eventually(lambda: play_task.done() or (voice.source is not music and voice.source is not None))
                self.assertFalse(play_task.done(), "TTS bị bỏ qua thay vì chuyển sang vc.play độc lập khi nhạc vừa EOF")
                self.assertTrue(music_after.is_set())
                self.assertEqual(voice.play_calls, 2)
                self.assertFalse(voice.source.closed)
                self.assertEqual(voice.source.read(), tts_frame)
                voice.stop()
                await asyncio.wait_for(play_task, timeout=1.0)
            self.assertEqual(len(created_tts), 2)
            self.assertTrue(all(tts.closed for tts in created_tts))
        finally:
            await session.close()

    async def test_tts_falls_back_to_standalone_play_when_music_source_already_stopped(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        voice = await session.connection.ensure(self.channel)
        tts_frame = b"\x66\x77" * 1920
        created_tts = []
        music_after = asyncio.Event()

        class FakeTTSAudio:
            def __init__(self, path, **options):
                self.path = path
                self.frames = iter([tts_frame])
                self.closed = False
                created_tts.append(self)

            def read(self):
                return next(self.frames, b"")

            def cleanup(self):
                self.closed = True

        music = SmartMusicAudioSource(FakeAudio("song"))
        session.smart_source = music
        voice.play(music, after=lambda err=None: music_after.set())
        voice.pause()
        self.assertFalse(music.stop_music_only())
        self.assertTrue(music._music_stopped)

        try:
            with patch.object(discord, "FFmpegPCMAudio", FakeTTSAudio):
                play_task = asyncio.create_task(session._play_tts_audio(voice, "tts.mp3", 1.0))
                await eventually(lambda: play_task.done() or (voice.source is not music and voice.source is not None))
                self.assertFalse(play_task.done(), "TTS bị bỏ qua thay vì chuyển sang vc.play độc lập sau /stop")
                self.assertTrue(music_after.is_set())
                self.assertFalse(voice.is_paused())
                self.assertEqual(voice.play_calls, 2)
                self.assertFalse(voice.source.closed)
                self.assertEqual(voice.source.read(), tts_frame)
                voice.stop()
                await asyncio.wait_for(play_task, timeout=1.0)
            self.assertEqual(len(created_tts), 2)
            self.assertTrue(all(tts.closed for tts in created_tts))
        finally:
            await session.close()

    async def test_release_tts_hold_restores_pause_during_transient_ws_recovery(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        session.autoplay = False
        session.music_queue.append(
            {"id": "one", "title": "One", "stream_url": "one", "duration": 180, "fetched_at": time.time()}
        )
        voice = await session.connection.ensure(self.channel)
        author = SimpleNamespace(id=11, voice=SimpleNamespace(channel=self.channel))
        tts_frame = b"\x33\x44" * 1920

        class FakeTTSAudio:
            def __init__(self, path, **options):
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

                await session.enqueue_message("Tin nhắn giữa lúc rớt Voice WS", author)
                await eventually(lambda: not voice.is_paused())

                # Mô phỏng Voice WS đang phục hồi ngầm (connected_client() trả None) trước khi TTS đọc xong
                voice.connected = False
                self.assertIsNone(session.connection.connected_client())
                self.assertIs(self.guild.voice_client, voice)

                self.assertEqual(voice.source.read(), tts_frame)
                self.assertEqual(voice.source.read(), tts_frame)
                voice.source.read()

                await eventually(lambda: not session._tts_busy)
                self.assertTrue(voice.is_paused())
                self.assertTrue(session.is_music_paused)
        finally:
            voice.connected = True
            await session.close()

    async def test_prepare_next_stream_bails_out_when_paused_or_tts_active(self):
        self.gateway_ready.set()
        session = GuildVoiceSession(self.guild, self.gateway_ready)
        session.autoplay = False
        current = {"id": "one", "title": "One", "stream_url": "one", "duration": 60, "fetched_at": time.time()}
        upcoming = {"id": "two", "title": "Two", "stream_url": "two", "duration": 60, "fetched_at": time.time()}
        session.music_queue.append(upcoming)
        source = SmartMusicAudioSource(FakeAudio("one"), song=current)
        session.smart_source = source
        try:
            with patch.object(discord, "FFmpegPCMAudio", ShortAudio):
                session._tts_idle.clear()
                await session._prepare_next_stream(source, current, upcoming)
                self.assertIsNone(source._next)

                session._tts_idle.set()

                def pause_while_buffering(url, **options):
                    session._music_paused = True
                    return ShortAudio(url, **options)

                with patch.object(discord, "FFmpegPCMAudio", side_effect=pause_while_buffering):
                    await session._prepare_next_stream(source, current, upcoming)
                self.assertIsNone(source._next)
        finally:
            session._tts_idle.set()
            session.smart_source = None
            await asyncio.to_thread(source.cleanup)
            await session.close()


