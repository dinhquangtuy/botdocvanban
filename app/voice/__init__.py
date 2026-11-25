"""Quản lý kết nối Discord Voice, tự khôi phục RESUME ngầm và chẩn đoán 24/7."""

from app.voice.connection import (
    CONNECT_TIMEOUT,
    NON_RESUMABLE_VOICE_CODES,
    RECONNECT_GRACE,
    GuildVoiceConnection,
    ManagedVoiceClient,
    ManagedVoiceConnectionState,
    VoiceChannel,
    has_human_listeners,
    safe_ping_ms,
)

__all__ = [
    "CONNECT_TIMEOUT",
    "NON_RESUMABLE_VOICE_CODES",
    "RECONNECT_GRACE",
    "GuildVoiceConnection",
    "ManagedVoiceClient",
    "ManagedVoiceConnectionState",
    "VoiceChannel",
    "has_human_listeners",
    "safe_ping_ms",
]
