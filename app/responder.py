"""Bộ chuyển đổi phản hồi thống nhất cho cả Slash Command (Interaction) và lệnh văn bản (Message)."""

from typing import Any

import discord


def resolve_member_voice_channel(guild: discord.Guild | None, user: Any):
    """Tìm phòng Voice hiện tại của người dùng ngay cả khi tắt Intents.members."""
    direct_voice = getattr(user, "voice", None)
    direct_channel = getattr(direct_voice, "channel", None)
    if direct_channel is not None:
        return direct_channel

    user_id = getattr(user, "id", None)
    if guild is None or user_id is None:
        return None

    voice_state_lookup = getattr(guild, "_voice_state_for", None)
    if callable(voice_state_lookup):
        state = voice_state_lookup(user_id)
        channel = getattr(state, "channel", None)
        if channel is not None:
            return channel

    for channel in (*getattr(guild, "voice_channels", ()), *getattr(guild, "stage_channels", ())):
        voice_states = getattr(channel, "voice_states", None)
        if voice_states and user_id in voice_states:
            return channel

    return None


class _InteractionReplyHandle:
    """Cho phép chỉnh sửa hoặc xóa tin nhắn gốc của Interaction giống như discord.Message."""

    def __init__(self, interaction: discord.Interaction):
        self._interaction = interaction

    async def edit(self, **kwargs):
        return await self._interaction.edit_original_response(**kwargs)

    async def delete(self):
        await self._interaction.delete_original_response()


class CommandResponder:
    """Lớp bọc đồng nhất thao tác trả lời cho discord.Interaction và discord.Message."""

    def __init__(
        self,
        *,
        message: discord.Message | None = None,
        interaction: discord.Interaction | None = None,
    ):
        if (message is None) == (interaction is None):
            raise ValueError("Cần truyền đúng một trong hai: message hoặc interaction.")
        self._message = message
        self._interaction = interaction

    @classmethod
    def from_message(cls, message: discord.Message) -> "CommandResponder":
        return cls(message=message)

    @classmethod
    def from_interaction(cls, interaction: discord.Interaction) -> "CommandResponder":
        return cls(interaction=interaction)

    @property
    def is_interaction(self) -> bool:
        return self._interaction is not None

    @property
    def guild(self):
        return self._interaction.guild if self._interaction is not None else self._message.guild

    @property
    def channel(self):
        return self._interaction.channel if self._interaction is not None else self._message.channel

    @property
    def user(self):
        return self._interaction.user if self._interaction is not None else self._message.author

    async def defer(self, *, ephemeral: bool = False) -> None:
        if self._interaction is None:
            return
        if not self._interaction.response.is_done():
            await self._interaction.response.defer(ephemeral=ephemeral)

    async def reply(
        self,
        content: str | None = None,
        *,
        embed: discord.Embed | None = None,
        view: discord.ui.View | None = None,
        ephemeral: bool = False,
        delete_after: float | None = None,
    ):
        if self._message is not None:
            kwargs: dict[str, Any] = {}
            if embed is not None:
                kwargs["embed"] = embed
            if view is not None:
                kwargs["view"] = view
            if delete_after is not None:
                kwargs["delete_after"] = delete_after
            if content is not None:
                return await self._message.reply(content, **kwargs)
            return await self._message.reply(**kwargs)

        assert self._interaction is not None
        if self._interaction.response.is_done():
            edit_kwargs: dict[str, Any] = {"content": content, "embed": embed, "view": view}
            await self._interaction.edit_original_response(**edit_kwargs)
            return _InteractionReplyHandle(self._interaction)

        send_kwargs: dict[str, Any] = {}
        if embed is not None:
            send_kwargs["embed"] = embed
        if view is not None:
            send_kwargs["view"] = view
        if ephemeral:
            send_kwargs["ephemeral"] = True
        elif delete_after is not None:
            send_kwargs["delete_after"] = delete_after

        if content is not None:
            await self._interaction.response.send_message(content, **send_kwargs)
        else:
            await self._interaction.response.send_message(**send_kwargs)
        return _InteractionReplyHandle(self._interaction)


def ensure_responder(target: CommandResponder | discord.Interaction | discord.Message | Any) -> CommandResponder:
    """Chuyển đổi tự động Message / Interaction sang CommandResponder nếu chưa bọc."""
    if isinstance(target, CommandResponder):
        return target
    if hasattr(target, "response") and hasattr(target, "user"):
        return CommandResponder.from_interaction(target)
    return CommandResponder.from_message(target)
