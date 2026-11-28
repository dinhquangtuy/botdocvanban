import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ["LOG_TO_FILE"] = "false"

import discord

from app.client import on_message, sync_guild_commands
from app.commands import BotCommandController, COMMAND_CATALOG, build_unknown_command_hint
from app.config import GUILD_SETTINGS_FILE, ROOT_DIR, Config
from app.music.views import MusicControlView, QueueEditor, SearchSelectView
from app.music.youtube import build_ffmpeg_options, format_duration, is_pure_playlist_url, parse_time_to_seconds
from app.responder import CommandResponder, resolve_member_voice_channel
from app.session import GuildVoiceSession, VoiceManager
from app.tts.normalizer import clean_text_for_tts, normalize_vietnamese_chat


PROJECT_ROOT = Path(__file__).resolve().parent.parent


class FoundationModulesTests(unittest.TestCase):
    def test_app_config_anchors_root_dir_at_project_root(self):
        self.assertEqual(Path(ROOT_DIR).resolve(), PROJECT_ROOT)
        self.assertEqual(Path(GUILD_SETTINGS_FILE).resolve(), PROJECT_ROOT / "guild_settings.json")
        self.assertEqual(Path(Config.TEMP_DIR).resolve(), PROJECT_ROOT / "temp_audio")

    def test_vietnamese_normalizer_and_clean_text_for_tts(self):
        self.assertEqual(normalize_vietnamese_chat("honggggg đẹpppp 10k tr oii"), "không đẹp 10 nghìn trời ơi")
        with patch.object(Config, "ENABLE_TEENCODE_NORMALIZER", False), patch.object(Config, "MAX_MESSAGE_LENGTH", 0):
            cleaned = clean_text_for_tts("Xem https://example.com <:haha:12345> <@!999> ko nha")
            self.assertEqual(cleaned, "Xem đường liên kết ko nha")
        with patch.object(Config, "ENABLE_TEENCODE_NORMALIZER", True), patch.object(Config, "MAX_MESSAGE_LENGTH", 10):
            cleaned_tc = clean_text_for_tts("ko bik lun")
            self.assertTrue(cleaned_tc.startswith("không biết"))
            self.assertIn("và nội dung còn tiếp", cleaned_tc)

    def test_youtube_helpers_parse_time_duration_and_playlist(self):
        self.assertEqual(format_duration(0), "00:00")
        self.assertEqual(format_duration(95), "01:35")
        self.assertEqual(format_duration(3661), "01:01:01")
        self.assertEqual(parse_time_to_seconds("90"), 90)
        self.assertEqual(parse_time_to_seconds("1:30"), 90)
        self.assertEqual(parse_time_to_seconds("01:02:03"), 3723)
        self.assertIsNone(parse_time_to_seconds("abc"))
        self.assertTrue(is_pure_playlist_url("https://www.youtube.com/playlist?list=PL12345"))
        self.assertFalse(is_pure_playlist_url("https://www.youtube.com/watch?v=abc123&list=RDabc123"))

    def test_ffmpeg_options_enable_network_reconnect_and_quiet_tls_logs(self):
        opts = build_ffmpeg_options()
        self.assertIn("-reconnect_on_network_error 1", opts["before_options"])
        self.assertIn("-loglevel fatal", opts["options"])
        seek_opts = build_ffmpeg_options(12.5)
        self.assertTrue(seek_opts["before_options"].startswith("-ss 12.500 "))
        self.assertIn("-reconnect_on_network_error 1", seek_opts["before_options"])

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


class SessionAndResponderTests(unittest.IsolatedAsyncioTestCase):
    async def test_command_responder_handles_deferred_interaction_and_message_uniformly(self):
        edited_msg = SimpleNamespace(edit=AsyncMock(), delete=AsyncMock())
        is_done = False

        async def fake_defer(*, ephemeral=False, **kwargs):
            nonlocal is_done
            is_done = True

        interaction = SimpleNamespace(
            guild=SimpleNamespace(id=1, name="TestGuild"),
            channel=SimpleNamespace(id=10, name="nhac"),
            user=SimpleNamespace(id=42, display_name="User"),
            response=SimpleNamespace(
                is_done=lambda: is_done,
                defer=AsyncMock(side_effect=fake_defer),
                send_message=AsyncMock(),
            ),
            edit_original_response=AsyncMock(return_value=edited_msg),
            delete_original_response=AsyncMock(),
        )
        ir = CommandResponder.from_interaction(interaction)
        await ir.defer()
        await ir.defer()
        interaction.response.defer.assert_awaited_once_with(ephemeral=False)

        handle = await ir.reply("⏳ Đang tải...")
        self.assertEqual(interaction.edit_original_response.await_count, 1)
        await handle.edit(content="✅ Xong!")
        interaction.edit_original_response.assert_awaited_with(content="✅ Xong!")

        msg = SimpleNamespace(
            guild=SimpleNamespace(id=1, name="TestGuild"),
            channel=SimpleNamespace(id=10, name="nhac"),
            author=SimpleNamespace(id=42, display_name="User"),
            reply=AsyncMock(return_value="msg_reply"),
        )
        mr = CommandResponder.from_message(msg)
        await mr.defer()
        res = await mr.reply("Đã bỏ qua!", delete_after=5.0)
        self.assertEqual(res, "msg_reply")
        msg.reply.assert_awaited_once_with("Đã bỏ qua!", delete_after=5.0)

    def test_resolve_member_voice_channel_falls_back_to_channel_voice_states_without_member_intent(self):
        room = SimpleNamespace(id=777, name="zZZ", voice_states={42: SimpleNamespace()})
        guild = SimpleNamespace(voice_channels=[room], stage_channels=[])
        uncached_user = SimpleNamespace(id=42)
        self.assertIs(resolve_member_voice_channel(guild, uncached_user), room)

    async def test_modular_session_defers_interaction_before_youtube_extraction(self):
        events = []
        gateway_ready = asyncio.Event()
        gateway_ready.set()
        room = SimpleNamespace(id=777, name="zZZ", voice_states={42: SimpleNamespace()})
        guild = SimpleNamespace(
            id=1,
            name="TestGuild",
            unavailable=False,
            voice_client=None,
            voice_channels=[room],
            stage_channels=[],
            get_channel=lambda cid: room,
        )
        session = GuildVoiceSession(guild, gateway_ready)
        editor = QueueEditor(session)
        self.assertEqual(editor.page, 0)

        is_done = False

        async def fake_defer(*, ephemeral=False):
            nonlocal is_done
            events.append("defer")
            is_done = True

        interaction = SimpleNamespace(
            guild=guild,
            channel=SimpleNamespace(id=10, name="nhac"),
            user=SimpleNamespace(id=42, display_name="User"),
            response=SimpleNamespace(is_done=lambda: is_done, defer=AsyncMock(side_effect=fake_defer)),
            edit_original_response=AsyncMock(return_value=SimpleNamespace(edit=AsyncMock(), delete=AsyncMock())),
        )
        responder = CommandResponder.from_interaction(interaction)
        fake_vc = SimpleNamespace(is_connected=lambda: True)

        async def fake_extract(query):
            events.append("extract")
            return {"id": "vid1", "title": "Bài 1", "stream_url": "http://audio", "duration": 120, "fetched_at": 1e12}

        try:
            with (
                patch("app.music.player.HAS_YTDL", True),
                patch.object(session.connection, "ensure", AsyncMock(return_value=fake_vc)),
                patch("app.music.player.extract_youtube_info", side_effect=fake_extract),
                patch.object(session, "_start_music_playback") as start_pb,
            ):
                await session.add_music(responder, "Sơn Tùng", force_first=True)
                self.assertEqual(events, ["defer", "extract"])
                start_pb.assert_called_once()
        finally:
            await session.close()

    async def test_create_tts_audio_already_cleaned_does_not_truncate_twice(self):
        from app.tts import engine as tts_engine

        captured = []

        async def fake_gen(text, path):
            captured.append(text)
            Path(path).write_bytes(b"mp3")
            return True

        with (
            tempfile.TemporaryDirectory() as tmp_cache_dir,
            patch.object(tts_engine, "CACHE_DIR", tmp_cache_dir),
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


class SlashAndPrefixCommandsTests(unittest.IsolatedAsyncioTestCase):
    def test_slash_commands_registered_with_vietnamese_descriptions_and_parameter_hints(self):
        client = discord.Client(intents=discord.Intents.default())
        manager = VoiceManager(client)
        controller = BotCommandController(client, manager)
        registered = {cmd.name: cmd for cmd in controller.tree.get_commands()}

        expected = {
            "help", "voice", "ping", "play", "p", "seek", "vol", "pause", "resume",
            "skip", "stop", "loop", "autoplay", "queue", "set", "setread", "setmusic",
            "setvoice", "limit", "teencode",
        }
        self.assertTrue(expected.issubset(registered.keys()))
        for name in expected:
            cmd = registered[name]
            self.assertTrue(cmd.description)
            self.assertLessEqual(len(cmd.description), 100)
            for param in cmd.parameters:
                self.assertTrue(param.description)
                self.assertLessEqual(len(param.description), 100)

        self.assertGreaterEqual(len(COMMAND_CATALOG), 18)
        hint = build_unknown_command_hint("!pl")
        self.assertIn("/play", hint)

    async def test_slash_interaction_enforces_whitelist_and_music_channel_separation(self):
        client = discord.Client(intents=discord.Intents.default())
        manager = VoiceManager(client)
        controller = BotCommandController(client, manager)
        guild = SimpleNamespace(id=55, name="ServerVN", unavailable=False, voice_client=None, get_channel=lambda cid: None)

        def make_interaction(user_id: int, channel_id: int, cmd_name: str):
            return SimpleNamespace(
                guild=guild,
                channel=SimpleNamespace(id=channel_id, name="chan"),
                channel_id=channel_id,
                user=SimpleNamespace(id=user_id, display_name="Tester", voice=None),
                command=SimpleNamespace(name=cmd_name),
                response=SimpleNamespace(is_done=lambda: False, send_message=AsyncMock(), defer=AsyncMock()),
                edit_original_response=AsyncMock(),
            )

        try:
            with patch.object(Config, "ALLOWED_USER_IDS", {999}):
                blocked = make_interaction(123, 777, "voice")
                allowed = await controller.tree.interaction_check(blocked)
                self.assertFalse(allowed)
                blocked.response.send_message.assert_awaited_once()

            with patch.object(Config, "ALLOWED_USER_IDS", {123}), patch.object(
                Config, "get_guild_config", return_value={"read_channel_id": 777, "music_channel_id": 888, "voice_channel_id": 0}
            ):
                wrong_music_ch = make_interaction(123, 777, "play")
                self.assertFalse(await controller.tree.interaction_check(wrong_music_ch))
                wrong_music_ch.response.send_message.assert_awaited_once()
                self.assertIn("<#888>", wrong_music_ch.response.send_message.await_args.args[0])

                diag_in_tts_ch = make_interaction(123, 777, "voice")
                self.assertTrue(await controller.tree.interaction_check(diag_in_tts_ch))
                voice_cmd = controller.tree.get_command("voice")
                await voice_cmd.callback(diag_in_tts_ch)
                diag_in_tts_ch.response.send_message.assert_awaited_once()
                self.assertIn("CHẨN ĐOÁN KẾT NỐI VOICE 24/7", diag_in_tts_ch.response.send_message.await_args.args[0])
        finally:
            await manager.shutdown_all()

    async def test_bare_bang_and_mistyped_bang_show_vietnamese_suggestions_without_tts(self):
        guild = SimpleNamespace(id=77, name="SuggestServer", unavailable=False, voice_client=None, get_channel=lambda cid: None)
        replies = []

        async def capture_reply(content=None, **kwargs):
            replies.append(content)

        msg = SimpleNamespace(
            author=SimpleNamespace(id=123, bot=False, display_name="User", voice=None),
            guild=guild,
            channel=SimpleNamespace(id=777, name="tts"),
            content="!",
            clean_content="!",
            reply=AsyncMock(side_effect=capture_reply),
        )
        with (
            patch.object(Config, "ALLOWED_USER_IDS", {123}),
            patch.object(Config, "get_guild_config", return_value={"read_channel_id": 777, "music_channel_id": 888, "voice_channel_id": 0}),
            patch("app.client.voice_manager.handle_message", new_callable=AsyncMock) as tts_handler,
        ):
            await on_message(msg)
            self.assertEqual(len(replies), 1)
            self.assertIn("/play", replies[0])
            self.assertIn("/voice", replies[0])

            replies.clear()
            msg.channel.id = 888
            msg.content = msg.clean_content = "!pl sơn tùng"
            await on_message(msg)
            self.assertEqual(len(replies), 1)
            self.assertIn("/play", replies[0])
            tts_handler.assert_not_awaited()

    async def test_sync_guild_commands_deduplicates_per_guild_and_handles_forbidden_gracefully(self):
        import app.client as client_module

        guild = SimpleNamespace(id=321, name="TestSyncGuild")
        saved_synced = set(client_module._synced_guild_ids)
        client_module._synced_guild_ids.clear()
        try:
            with (
                patch.object(client_module.tree, "copy_global_to") as copy_glob,
                patch.object(client_module.tree, "sync", new_callable=AsyncMock) as sync_mock,
            ):
                await sync_guild_commands(guild)
                await sync_guild_commands(guild)
                copy_glob.assert_called_once_with(guild=guild)
                sync_mock.assert_awaited_once_with(guild=guild)

            client_module._synced_guild_ids.clear()
            fake_resp = SimpleNamespace(status=403, reason="Forbidden")
            forbidden = discord.Forbidden(fake_resp, "Missing Access")
            with (
                patch.object(client_module.tree, "copy_global_to"),
                patch.object(client_module.tree, "sync", AsyncMock(side_effect=forbidden)),
                patch.object(client_module.client._connection, "user", SimpleNamespace(id=888888)),
                self.assertLogs("DiscordTTSBot", level="WARNING") as captured,
            ):
                await sync_guild_commands(guild)
            self.assertIn("applications.commands", "\n".join(captured.output))
        finally:
            client_module._synced_guild_ids.clear()
            client_module._synced_guild_ids.update(saved_synced)

    def test_project_root_only_contains_entrypoint_and_termux_diagnostic_scripts(self):
        root_py_files = {p.name for p in PROJECT_ROOT.glob("*.py")}
        self.assertEqual(root_py_files, {"bot.py", "test_voice_termux.py"})

    async def test_music_control_slash_commands_reply_before_refreshing_player_ui(self):
        gateway_ready = asyncio.Event()
        vc = SimpleNamespace(
            is_paused=lambda: False,
            is_playing=lambda: True,
            pause=lambda: setattr(vc, "is_paused", lambda: True),
            resume=lambda: setattr(vc, "is_paused", lambda: False),
            disconnect=AsyncMock(),
            cleanup=lambda: None,
        )
        guild = SimpleNamespace(id=1, name="OrderGuild", unavailable=False, voice_client=vc, get_channel=lambda cid: None)
        session = GuildVoiceSession(guild, gateway_ready)
        session.current_music = {"title": "Bài test", "duration": 180}
        fake_task = asyncio.create_task(asyncio.sleep(30))
        session.music_task = fake_task

        call_order = []

        async def record_refresh(*args, **kwargs):
            call_order.append("refresh")

        try:
            with patch.object(session, "refresh_player_ui", side_effect=record_refresh):
                for action in (
                    lambda r: session.pause_music(r),
                    lambda r: session.resume_music(r),
                    lambda r: session.set_volume(r, "80"),
                    lambda r: session.toggle_loop(r),
                    lambda r: session.toggle_autoplay(r),
                ):
                    call_order.clear()
                    interaction = SimpleNamespace(
                        guild=guild,
                        channel=SimpleNamespace(id=10, name="nhac"),
                        user=SimpleNamespace(id=42, display_name="User"),
                        response=SimpleNamespace(
                            is_done=lambda: False,
                            send_message=AsyncMock(side_effect=lambda *a, **kw: call_order.append("reply")),
                            defer=AsyncMock(),
                        ),
                        edit_original_response=AsyncMock(),
                    )
                    await action(interaction)
                    self.assertEqual(call_order, ["reply", "refresh"])
        finally:
            fake_task.cancel()
            await asyncio.gather(fake_task, return_exceptions=True)
            session.music_task = None
            await session.close()

    async def test_music_ui_views_enforce_allowed_user_ids_whitelist(self):
        gateway_ready = asyncio.Event()
        guild = SimpleNamespace(id=1, name="ViewGuild", unavailable=False, voice_client=None, get_channel=lambda cid: None)
        session = GuildVoiceSession(guild, gateway_ready)
        session.music_queue.append({"title": "Bài 1", "duration": 100})
        results = [{"title": "Bài 1", "duration": 100, "uploader": "Ca sĩ", "webpage_url": "https://youtu.be/1"}]

        controls = MusicControlView(session)
        editor = QueueEditor(session)
        search_view = SearchSelectView(session, results, SimpleNamespace(id=123), SimpleNamespace(id=10))
        try:
            with patch.object(Config, "ALLOWED_USER_IDS", {999}):
                for view in (controls, editor, search_view):
                    blocked = SimpleNamespace(
                        user=SimpleNamespace(id=123),
                        response=SimpleNamespace(send_message=AsyncMock()),
                    )
                    self.assertFalse(await view.interaction_check(blocked))
                    blocked.response.send_message.assert_awaited_once()
        finally:
            await session.close()

    async def test_sync_guild_commands_survives_transient_network_timeout_and_allows_retry(self):
        import app.client as client_module

        guild = SimpleNamespace(id=987, name="FlakyWifiGuild")
        saved_synced = set(client_module._synced_guild_ids)
        client_module._synced_guild_ids.clear()
        try:
            with (
                patch.object(client_module.tree, "copy_global_to"),
                patch.object(client_module.tree, "sync", AsyncMock(side_effect=[asyncio.TimeoutError(), []])) as sync_mock,
                self.assertLogs("DiscordTTSBot", level="WARNING"),
            ):
                await sync_guild_commands(guild)
                self.assertNotIn(guild.id, client_module._synced_guild_ids)
                await sync_guild_commands(guild)
                self.assertIn(guild.id, client_module._synced_guild_ids)
                self.assertEqual(sync_mock.await_count, 2)
        finally:
            client_module._synced_guild_ids.clear()
            client_module._synced_guild_ids.update(saved_synced)
