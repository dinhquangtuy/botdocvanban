"""Điều phối kết nối Discord Voice cho từng máy chủ."""

import asyncio
import math
import time
from collections.abc import Callable
from datetime import datetime

import aiohttp
import discord
from discord.backoff import ExponentialBackoff
from discord.errors import ConnectionClosed
from discord.gateway import DiscordVoiceWebSocket
from discord.voice_state import ConnectionFlowState, VoiceConnectionState

from app.config import logger


VoiceChannel = discord.VoiceChannel | discord.StageChannel
CONNECT_TIMEOUT = 30.0
RECONNECT_GRACE = 45.0

NON_RESUMABLE_VOICE_CODES = frozenset({1000, 4006, 4009, 4014, 4021, 4022})


def safe_ping_ms(latency: float | None) -> int | None:
    """Chuyển độ trễ giây sang mili-giây an toàn (bỏ qua None, NaN, Infinity)."""
    if latency is None or isinstance(latency, bool) or not isinstance(latency, (int, float)):
        return None
    if not math.isfinite(latency) or latency < 0:
        return None
    return int(round(latency * 1000))


def has_human_listeners(channel: VoiceChannel | None) -> bool:
    """Kiểm tra phòng Voice còn người thật hay không, hoạt động cả khi tắt Intents.members."""
    if channel is None:
        return False
    if any(not member.bot for member in getattr(channel, "members", ())):
        return True
    voice_states = getattr(channel, "voice_states", None)
    if not voice_states:
        return False
    guild = getattr(channel, "guild", None)
    self_id = getattr(getattr(guild, "_state", None), "self_id", None)
    get_member = getattr(guild, "get_member", None)
    for user_id in voice_states:
        if self_id is not None and user_id == self_id:
            continue
        member = get_member(user_id) if callable(get_member) else None
        if member is None or not member.bot:
            return True
    return False


class ManagedVoiceConnectionState(VoiceConnectionState):
    """Bổ sung log chẩn đoán nguyên nhân ngắt Voice và vá các lỗi Voice v8 / DAVE trên discord.py 2.7."""

    def __init__(self, voice_client: "ManagedVoiceClient") -> None:
        super().__init__(voice_client, hook=self._on_voice_ws_message)
        self._server_switching = False
        self._recovering_ws = False
        self._ws_close_recorded = False
        self._resumed_event = asyncio.Event()
        self.last_disconnect_reason: str | None = None

    def _record_reason(self, reason: str, *, from_ws: bool = True) -> None:
        if from_ws:
            self._ws_close_recorded = True
        self.last_disconnect_reason = reason
        if isinstance(self.voice_client, ManagedVoiceClient):
            owner = self.voice_client.owner
            if owner is None:
                self.voice_client.last_disconnect_reason = reason
            else:
                owner.record_disconnect(reason)

    def _note_recovered(self, *, resumed: bool) -> None:
        self._recovering_ws = False
        self._ws_close_recorded = False
        if isinstance(self.voice_client, ManagedVoiceClient):
            self.voice_client.last_disconnect_reason = None
            if self.voice_client.owner is not None:
                self.voice_client.owner.note_recovered(resumed=resumed)

    def _context_labels(self) -> tuple[str, str, str]:
        guild_name = getattr(getattr(self.voice_client, "channel", None), "guild", None)
        guild_label = getattr(guild_name, "name", "UnknownServer")
        channel_label = getattr(getattr(self.voice_client, "channel", None), "name", "UnknownChannel")
        ping_ms = safe_ping_ms(getattr(self.ws, "latency", None)) if self.ws else None
        ping_label = f"{ping_ms}ms" if ping_ms is not None else "N/A"
        return guild_label, channel_label, ping_label

    def _main_gateway_open(self) -> bool:
        main_ws = getattr(getattr(self.voice_client, "client", None), "ws", None)
        sock = getattr(main_ws, "socket", None)
        return sock is not None and not getattr(sock, "closed", True)

    def _voice_flags(self) -> tuple[bool, bool]:
        me = getattr(self.guild, "me", None)
        voice = getattr(me, "voice", None) if me is not None else None
        source = voice or self
        return bool(source.self_deaf), bool(source.self_mute)

    async def _on_voice_ws_message(self, ws: DiscordVoiceWebSocket, msg: dict) -> None:
        op = msg.get("op")
        if op == DiscordVoiceWebSocket.RESUMED:
            self._resumed_event.set()
            return

        # Vá lỗi discord.py 2.7.1: Khi bot treo phòng trống (dave_protocol_version=0 -> dave_session=None),
        # lúc có người vào phòng Discord gửi DAVE_PREPARE_EPOCH(epoch=1) nhưng thư viện bỏ qua.
        if op == DiscordVoiceWebSocket.DAVE_PREPARE_EPOCH and self.dave_session is None:
            data = msg.get("d") or {}
            protocol_version = int(data.get("protocol_version") or 0)
            if data.get("epoch") == 1 and protocol_version > 0:
                self.dave_protocol_version = protocol_version
                await self.reinit_dave_session()

    async def voice_state_update(self, data) -> None:
        channel_id = data.get("channel_id")
        if channel_id is None:
            if self._expecting_disconnect:
                owner = getattr(self.voice_client, "owner", None)
                if owner is not None:
                    owner.mark_expected_leave()
            elif not self._ws_close_recorded:
                guild_label, channel_label, ping_label = self._context_labels()
                reason = (
                    "Bị ngắt từ phía Discord (người dùng bấm Disconnect/kick thủ công, "
                    f"thu hồi quyền hoặc Discord đóng phòng trống, ping: {ping_label})"
                )
                self._record_reason(reason, from_ws=False)
                logger.warning("[%s] Voice [%s]: %s.", guild_label, channel_label, reason)
        else:
            # Vá lỗi discord.py 2.7.1: Xóa cờ _disconnected sau khi đã vào phòng thành công
            # để lần chuyển cụm máy chủ Voice (4014) tiếp theo không bị nhầm là bị kick.
            self._disconnected.clear()
            self._server_switching = False
            self._ws_close_recorded = False
        await super().voice_state_update(data)

    async def voice_server_update(self, data) -> None:
        if self.state is ConnectionFlowState.connected and data.get("endpoint"):
            self._server_switching = True
            guild_label, channel_label, _ = self._context_labels()
            logger.info(
                "[%s] Discord chuyển máy chủ Voice cho phòng [%s] sang endpoint: %s",
                guild_label, channel_label, data.get("endpoint"),
            )
        await super().voice_server_update(data)

    async def _inner_connect(self, reconnect: bool, self_deaf: bool, self_mute: bool, resume: bool) -> None:
        if not resume:
            await super()._inner_connect(reconnect, self_deaf, self_mute, resume=False)
            return

        # Thực hiện RESUME Voice WebSocket chuẩn giao thức Discord (không gửi OP 4 rời phòng).
        previous_ws = self.ws
        self._resumed_event.clear()
        if previous_ws:
            try:
                await previous_ws.close(4000)
            except Exception:
                pass
        self.ws = await self._connect_websocket(True)
        self.ws.secret_key = self.secret_key
        while not self._resumed_event.is_set():
            await self.ws.poll_event()
        self.state = ConnectionFlowState.connected

    async def _poll_voice_ws(self, reconnect: bool) -> None:
        backoff = ExponentialBackoff()
        self._recovering_ws = False
        while True:
            try:
                await self.ws.poll_event()
            except asyncio.CancelledError:
                return
            except (ConnectionClosed, asyncio.TimeoutError, OSError, aiohttp.ClientError) as exc:
                self._recovering_ws = True
                guild_label, channel_label, ping_label = self._context_labels()
                can_try_resume = False

                if isinstance(exc, ConnectionClosed):
                    code = exc.code
                    if code == 1000:
                        if not self._expecting_disconnect:
                            reason = f"Voice WebSocket đóng mã 1000 ngoài dự kiến (ping: {ping_label})"
                            self._record_reason(reason)
                            logger.warning("[%s] Phòng [%s]: %s.", guild_label, channel_label, reason)
                            await self.disconnect()
                        break

                    if code in (4014, 4022):
                        if code == 4014 and self._server_switching:
                            self._server_switching = False
                            reason = f"Discord chuyển đổi máy chủ Voice (mã 4014, ping: {ping_label})"
                            self._record_reason(reason)
                            logger.info("[%s] Phòng [%s]: %s.", guild_label, channel_label, reason)
                        elif code == 4022:
                            reason = (
                                f"Mã 4022 Call Terminated — Discord thu hồi phiên gọi "
                                f"(thường do phòng chỉ còn bot treo hoặc Discord dọn máy chủ Voice, ping: {ping_label})"
                            )
                            self._record_reason(reason)
                            logger.warning("[%s] Ngắt kết nối Voice [%s]: %s.", guild_label, channel_label, reason)
                        else:
                            reason = (
                                f"Mã 4014 Disconnected — Bị ngắt từ phía Discord "
                                f"(bị kick, chuyển kênh, đổi quyền hoặc đổi cụm máy chủ, ping: {ping_label})"
                            )
                            self._record_reason(reason)
                            logger.warning("[%s] Ngắt kết nối Voice [%s]: %s.", guild_label, channel_label, reason)

                        if self._disconnected.is_set():
                            await self.disconnect()
                            break

                        successful = await self._potential_reconnect()
                        if not successful:
                            if self.state is not ConnectionFlowState.disconnected:
                                await self.disconnect()
                            break
                        self._note_recovered(resumed=False)
                        continue

                    if code == 4021:
                        reason = f"Mã 4021 Rate Limited — Bị Discord giới hạn tần suất kết nối Voice (ping: {ping_label})"
                        self._record_reason(reason)
                        logger.warning("[%s] Ngắt kết nối Voice [%s]: %s.", guild_label, channel_label, reason)
                        if self.state is not ConnectionFlowState.disconnected:
                            await self.disconnect()
                        break

                    if code == 4015:
                        reason = f"Mã 4015 Voice Server Crashed — Máy chủ Voice Discord khởi động lại (ping: {ping_label})"
                        self._record_reason(reason)
                        logger.warning("[%s] Voice [%s]: %s. Đang thử RESUME ngầm...", guild_label, channel_label, reason)
                        can_try_resume = True
                    elif code in (4006, 4009):
                        reason = f"Mã {code} — Phiên Voice hết hạn hoặc không còn hợp lệ (ping: {ping_label})"
                        self._record_reason(reason)
                        logger.warning("[%s] Ngắt kết nối Voice [%s]: %s.", guild_label, channel_label, reason)
                    else:
                        reason = f"Đứt Voice WebSocket mã {code} ({exc.reason or 'mất kết nối mạng'}, ping: {ping_label})"
                        self._record_reason(reason)
                        logger.warning("[%s] Voice [%s]: %s.", guild_label, channel_label, reason)
                        can_try_resume = code not in NON_RESUMABLE_VOICE_CODES

                elif isinstance(exc, asyncio.TimeoutError):
                    reason = (
                        f"TimeoutError: quá 30s không nhận được phản hồi từ Voice WebSocket "
                        f"(nghi ngờ Wi-Fi điện thoại ngủ tiết kiệm pin hoặc nghẽn mạng, ping cuối: {ping_label})"
                    )
                    self._record_reason(reason)
                    logger.warning("[%s] Voice [%s]: %s.", guild_label, channel_label, reason)
                    can_try_resume = True
                else:
                    reason = f"Lỗi mạng Voice ({type(exc).__name__}: {exc}, ping cuối: {ping_label})"
                    self._record_reason(reason)
                    logger.warning("[%s] Voice [%s]: %s.", guild_label, channel_label, reason)
                    can_try_resume = True

                if not reconnect:
                    await self.disconnect()
                    raise

                if (
                    can_try_resume
                    and bool(self.session_id and self.token and self.endpoint)
                    and self._main_gateway_open()
                ):
                    self_deaf, self_mute = self._voice_flags()
                    try:
                        await self._connect(
                            reconnect=reconnect,
                            timeout=min(self.timeout, 15.0),
                            self_deaf=self_deaf,
                            self_mute=self_mute,
                            resume=True,
                        )
                        logger.info(
                            "[%s] Đã RESUME ngầm Voice [%s] thành công (giữ nguyên vị trí trong phòng).",
                            guild_label, channel_label,
                        )
                        self._note_recovered(resumed=True)
                        backoff = ExponentialBackoff()
                        continue
                    except asyncio.CancelledError:
                        return
                    except Exception as resume_err:
                        logger.warning(
                            "[%s] RESUME ngầm Voice [%s] không thành công (%s: %s), chuyển sang kết nối lại phiên mới...",
                            guild_label, channel_label, type(resume_err).__name__, resume_err,
                        )

                while True:
                    retry = backoff.delay()
                    logger.warning(
                        "[%s] Đang kết nối lại Voice [%s] sau %.2f giây...",
                        guild_label, channel_label, retry,
                    )
                    await asyncio.sleep(retry)
                    await self.disconnect(cleanup=False)

                    self_deaf, self_mute = self._voice_flags()
                    try:
                        await self._connect(
                            reconnect=reconnect,
                            timeout=self.timeout,
                            self_deaf=self_deaf,
                            self_mute=self_mute,
                            resume=False,
                        )
                        logger.info("[%s] Đã khôi phục kết nối Voice [%s] thành công.", guild_label, channel_label)
                        self._note_recovered(resumed=False)
                        backoff = ExponentialBackoff()
                        break
                    except asyncio.CancelledError:
                        return
                    except (asyncio.TimeoutError, ConnectionClosed, OSError, aiohttp.ClientError) as conn_err:
                        logger.warning(
                            "[%s] Chưa kết nối lại được Voice [%s] (%s: %s). Tiếp tục thử lại...",
                            guild_label, channel_label, type(conn_err).__name__, conn_err,
                        )


class ManagedVoiceClient(discord.VoiceClient):
    """Dừng poller cũ và quản lý trạng thái kết nối an toàn trên discord.py 2.7."""

    def __init__(self, client: discord.Client, channel: discord.abc.Connectable) -> None:
        self.last_disconnect_reason: str | None = None
        self.owner: GuildVoiceConnection | None = None
        super().__init__(client, channel)

    def create_connection_state(self) -> VoiceConnectionState:
        return ManagedVoiceConnectionState(self)

    @property
    def poller_stopped(self) -> bool:
        poller = self._connection._runner
        return poller is not None and poller.done()

    async def _disconnect_local_only(self) -> None:
        conn = self._connection
        try:
            if conn.ws:
                await conn.ws.close()
        except Exception:
            logger.debug("Lỗi khi đóng Voice WebSocket cũ.", exc_info=True)
        finally:
            conn.state = ConnectionFlowState.disconnected
            conn._socket_reader.stop()
            conn._connected.set()
            conn._connected.clear()
            if conn.socket:
                try:
                    conn.socket.close()
                except Exception:
                    pass

    async def disconnect(self, *, force: bool = False):
        poller = self._connection._runner
        if poller is not None and poller is not asyncio.current_task():
            poller.cancel()
            result, = await asyncio.gather(poller, return_exceptions=True)
            if isinstance(result, Exception):
                logger.debug("Discord Voice poller đã thoát.", exc_info=result)
        if self.guild.voice_client is self:
            await super().disconnect(force=force)
        else:
            self.stop()
            await self._disconnect_local_only()


class GuildVoiceConnection:
    def __init__(self, guild: discord.Guild, gateway_ready: asyncio.Event):
        self.guild = guild
        self.gateway_ready = gateway_ready
        self.requested_channel: VoiceChannel | None = None
        self._owned_client: discord.VoiceClient | None = None
        self._lock = asyncio.Lock()
        self._recovering_client: discord.VoiceClient | None = None
        self._recover_after = 0.0
        self._retry_after = 0.0
        self._failures = 0
        self._last_keepalive = 0.0
        self.resume_count = 0
        self.reconnect_count = 0
        self._pending_disconnect_reason: str | None = None
        self._expected_leave = False
        self._awaiting_reconnect_count = False
        self.last_disconnect_summary: str | None = None
        self.last_disconnect_at: str | None = None

    def record_disconnect(self, reason: str, *, timestamp: str | None = None) -> None:
        if not reason:
            return
        self._pending_disconnect_reason = reason
        self.last_disconnect_summary = reason
        self.last_disconnect_at = timestamp or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._awaiting_reconnect_count = True
        self._expected_leave = False

    def mark_expected_leave(self, *, clear_reconnect_pending: bool = False) -> None:
        self._expected_leave = True
        if clear_reconnect_pending:
            self._awaiting_reconnect_count = False

    def consume_expected_leave(self) -> bool:
        expected = self._expected_leave
        self._expected_leave = False
        return expected

    def note_recovered(self, *, resumed: bool) -> None:
        if resumed:
            self.resume_count += 1
        else:
            self.reconnect_count += 1
        self._awaiting_reconnect_count = False
        self._pending_disconnect_reason = None

    def consume_disconnect_reason(self) -> str | None:
        reason = self._pending_disconnect_reason
        self._pending_disconnect_reason = None
        for candidate in (self.guild.voice_client, self._recovering_client, self._owned_client):
            cand_reason = getattr(candidate, "last_disconnect_reason", None)
            if cand_reason:
                candidate.last_disconnect_reason = None
                if reason is None:
                    self.record_disconnect(cand_reason)
                    self._pending_disconnect_reason = None
                    reason = cand_reason
        return reason

    def diagnostics(self) -> dict[str, object]:
        client = self.connected_client()
        recovering = client is None and self.waiting_for_resume()
        active_client = client or (self._recovering_client if recovering else None)
        channel = getattr(active_client, "channel", None) if active_client is not None else None
        conn = getattr(client, "_connection", None) if client is not None else None
        dave_active = bool(getattr(conn, "can_encrypt", False) or getattr(client, "voice_privacy_code", None))
        return {
            "connected": client is not None,
            "recovering": recovering,
            "current_channel_id": getattr(channel, "id", None),
            "current_channel_name": getattr(channel, "name", None),
            "voice_ping_ms": safe_ping_ms(getattr(client, "latency", None)) if client is not None else None,
            "dave_active": dave_active,
            "resume_count": self.resume_count,
            "reconnect_count": self.reconnect_count,
            "last_disconnect_at": self.last_disconnect_at,
            "last_disconnect_reason": self.last_disconnect_summary,
        }

    def bind_guild(self, guild: discord.Guild):
        if guild is self.guild:
            return
        previous_client = self._owned_client
        if (
            previous_client is not None
            and guild.voice_client is not previous_client
            and not self._expected_leave
            and not self._awaiting_reconnect_count
        ):
            ping_ms = safe_ping_ms(getattr(previous_client, "latency", None))
            ping = f"{ping_ms}ms" if ping_ms is not None else "N/A"
            reason = f"Main Gateway cấp phiên mới và đặt lại kết nối Voice (ping cuối: {ping})"
            self.record_disconnect(reason)
            logger.warning("[%s] Voice [%s]: %s.", guild.name, previous_client.channel.name, reason)
        self.guild = guild
        if self.requested_channel is not None:
            self.requested_channel = guild.get_channel(self.requested_channel.id)

    def connected_client(self) -> discord.VoiceClient | None:
        client = self.guild.voice_client
        if client is None:
            self._recovering_client = None
            return None
        managed = isinstance(client, ManagedVoiceClient)
        poller_stopped = managed and client.poller_stopped
        recovering_ws = managed and client._connection._recovering_ws
        if client.is_connected() and not (poller_stopped or recovering_ws):
            self._recovering_client = None
            return client
        if client is not self._recovering_client:
            self._recovering_client = client
            self._recover_after = time.monotonic() + RECONNECT_GRACE
        if poller_stopped:
            self._recover_after = 0.0
        return None

    def waiting_for_resume(self) -> bool:
        return self._recovering_client is not None and time.monotonic() < self._recover_after

    def _can_connect(self) -> bool:
        return self.gateway_ready.is_set() and not self.guild.unavailable

    async def ensure(self, channel: VoiceChannel, *, wait_recovery: float = 0.0) -> discord.VoiceClient | None:
        deadline = time.monotonic() + wait_recovery
        async with self._lock:
            client = await self._ensure_locked(channel)
            if client is not None:
                self.requested_channel = channel
                return client
            if not self.waiting_for_resume():
                return None

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            await asyncio.sleep(min(0.15, remaining))
            if self._lock.locked():
                continue
            client = self.connected_client()
            if client is not None and client.channel.id == channel.id:
                self.requested_channel = channel
                return client
            if not self.waiting_for_resume():
                return None

    async def _ensure_locked(self, channel: VoiceChannel) -> discord.VoiceClient | None:
        client = self.connected_client()
        if client is not None and client.channel.id == channel.id:
            return client
        if not self._can_connect():
            return None

        if time.monotonic() < self._retry_after:
            return None

        try:
            if client is not None:
                await client.move_to(channel, timeout=CONNECT_TIMEOUT)
                if not client.is_connected() or client.channel.id != channel.id:
                    raise TimeoutError(f"Chưa chuyển được sang Voice {channel.name}")
            else:
                if self.waiting_for_resume():
                    return None
                if self._recovering_client is not None or self._owned_client is not None:
                    await self._disconnect_locked()
                    if not self._can_connect():
                        return None
                client = await channel.connect(
                    timeout=CONNECT_TIMEOUT, reconnect=True, self_deaf=True, cls=ManagedVoiceClient,
                )
        except asyncio.CancelledError:
            if client is None:
                await self._disconnect_locked()
            raise
        except Exception as error:
            if client is None:
                await self._disconnect_locked()
            self._failures = min(self._failures + 1, 6)
            delay = min(60, 2 ** self._failures)
            self._retry_after = time.monotonic() + delay
            logger.warning(
                "[%s] Lỗi Voice %s (%s). Thử lại sau ít nhất %s giây.",
                self.guild.name, type(error).__name__, error, delay,
            )
            return None

        self._failures = 0
        self._retry_after = 0.0
        self._recovering_client = None
        self._owned_client = client
        if isinstance(client, ManagedVoiceClient):
            client.owner = self
        if self._awaiting_reconnect_count:
            self.note_recovered(resumed=False)
        logger.info("[%s] Đã kết nối Voice: %s", self.guild.name, channel.name)
        return client

    async def maintain(
        self,
        standby_channel: VoiceChannel | None,
        is_busy: Callable[[], bool],
        should_disconnect: Callable[[discord.VoiceClient], bool],
    ):
        async with self._lock:
            client = self.connected_client()
            if not self._can_connect() or is_busy():
                return

            if client is not None:
                if client.is_playing() or client.is_paused():
                    return
                if should_disconnect(client):
                    self.mark_expected_leave(clear_reconnect_pending=True)
                    await self._disconnect_locked()
                    logger.info("[%s] Đã rời Voice khi không còn hoạt động.", self.guild.name)
                    return
                now = time.monotonic()
                if now - self._last_keepalive >= 15.0:
                    self._last_keepalive = now
                    try:
                        client.send_audio_packet(b"\xf8\xff\xfe", encode=False)
                    except Exception:
                        logger.debug("[%s] Không gửi được gói giữ kết nối Voice.", self.guild.name, exc_info=True)
                if has_human_listeners(client.channel):
                    return

            if standby_channel is not None:
                await self._ensure_locked(standby_channel)

    async def close(self):
        async with self._lock:
            self.mark_expected_leave(clear_reconnect_pending=True)
            await self._disconnect_locked()

    async def _disconnect_locked(self):
        client = self.guild.voice_client or self._owned_client
        try:
            if client is not None:
                self._expected_leave = True
                await asyncio.wait_for(client.disconnect(force=True), timeout=5.0)
        except Exception:
            logger.warning("[%s] Lỗi khi đóng kết nối Voice.", self.guild.name, exc_info=True)
            if self.guild.voice_client is client:
                client.cleanup()
        finally:
            self._recovering_client = None
            self._owned_client = None
