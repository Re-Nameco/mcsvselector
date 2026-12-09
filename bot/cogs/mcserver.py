"""Discord スラッシュコマンド `/mcserver` の実装。"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from ..core.compose import ComposeError
from ..core.runtime import ServerBusyError, ServerManager, ServerNotFoundError
from ..core.scaffold import ScaffoldError, resolve_display_name
from ..ui.embeds import (
    build_scaffold_embed,
    build_server_list_embed,
    build_start_embed,
    build_status_all_embed,
    build_status_embed,
    build_stop_embed,
)
from ..ui.views import ConfirmView, MenuView

if TYPE_CHECKING:
    from ..main import MCSVSelectorBot

LOG = logging.getLogger(__name__)
ERROR_DETAIL_LIMIT = 1500

HANDLED_ERRORS = (ServerNotFoundError, ServerBusyError, ScaffoldError, ComposeError)


def _cooldown_rate(interaction: discord.Interaction) -> app_commands.Cooldown:
    settings = getattr(interaction.client, "settings", None)
    seconds = getattr(settings, "rate_limit_seconds", 10.0)
    return app_commands.Cooldown(1, float(seconds))


async def _name_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    manager: ServerManager | None = getattr(interaction.client, "server_manager", None)
    if manager is None:
        return []
    needle = current.lower()
    choices: list[app_commands.Choice[str]] = []
    for server in manager.discover():
        if not server.valid_name:
            continue
        label = resolve_display_name(server)
        if needle and needle not in server.name.lower() and needle not in label.lower():
            continue
        choice_name = server.name if label == server.name else f"{label} ({server.name})"
        choices.append(app_commands.Choice(name=choice_name[:100], value=server.name))
        if len(choices) >= 25:
            break
    return choices


class MCServerCog(commands.Cog):
    """Minecraft サーバーの一覧・起動・停止・状態確認。"""

    group = app_commands.Group(
        name="mcserver",
        description="Minecraft サーバーを選択して起動・停止します",
    )

    def __init__(self, bot: MCSVSelectorBot) -> None:
        self.bot = bot
        self.manager = bot.server_manager
        self.settings = bot.settings
        if not self.settings.has_allowlist:
            # 許可リストを使わない場合は Manage Server 権限を持つ人のみ表示
            self.group.default_permissions = discord.Permissions(manage_guild=True)

    # ---- 権限 ----------------------------------------------------------
    def _is_allowed(self, interaction: discord.Interaction) -> bool:
        member = interaction.user
        if not isinstance(member, discord.Member):
            return False
        if member.guild_permissions.manage_guild:
            return True
        if not self.settings.has_allowlist:
            return False
        if member.id in self.settings.allowed_user_ids:
            return True
        role_ids = {role.id for role in member.roles}
        return bool(role_ids & set(self.settings.allowed_role_ids))

    async def _respond(self, interaction: discord.Interaction, message: str, *, ephemeral: bool = True) -> None:
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=ephemeral)
            else:
                await interaction.response.send_message(message, ephemeral=ephemeral)
        except discord.HTTPException:
            LOG.warning("応答の送信に失敗しました", exc_info=True)

    async def _ensure_allowed(self, interaction: discord.Interaction) -> bool:
        if self._is_allowed(interaction):
            return True
        await self._respond(
            interaction,
            "このコマンドを使う権限がありません。"
            "（Manage Server 権限、または許可されたロール/ユーザーが必要です）",
        )
        return False

    @staticmethod
    def _error_text(exc: BaseException) -> str:
        if isinstance(exc, ComposeError) and exc.detail:
            detail = exc.detail
            if len(detail) > ERROR_DETAIL_LIMIT:
                # 原因は末尾に出るため、先頭ではなく末尾を残す
                detail = "…（省略）\n" + detail[-ERROR_DETAIL_LIMIT:]
            return f"{exc}\n```\n{detail}\n```"
        return str(exc) or exc.__class__.__name__

    def _progress(self, interaction: discord.Interaction, name: str):
        async def progress(message: str) -> None:
            try:
                await interaction.edit_original_response(content=f"⏳ **{name}** — {message}")
            except discord.HTTPException:
                LOG.debug("進捗メッセージの更新に失敗しました", exc_info=True)

        return progress

    # ---- フロー --------------------------------------------------------
    async def _flow_start(self, interaction: discord.Interaction, name: str) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            outcome = await self.manager.start(name, progress=self._progress(interaction, name))
        except HANDLED_ERRORS as exc:
            LOG.info("起動に失敗しました: %s (%s)", name, exc)
            await interaction.edit_original_response(content=f"❌ **{name}**: {self._error_text(exc)}")
            return
        await interaction.edit_original_response(content="", embed=build_start_embed(outcome))

    async def _flow_stop(self, interaction: discord.Interaction, name: str) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            running = await self.manager.is_running(name)
        except HANDLED_ERRORS as exc:
            await interaction.edit_original_response(content=f"❌ **{name}**: {self._error_text(exc)}")
            return
        if not running:
            await interaction.edit_original_response(content=f"ℹ️ **{name}** は起動していません。")
            return

        view = ConfirmView(author_id=interaction.user.id, confirm_label="停止する")
        message = await interaction.followup.send(
            f"**{name}** を停止しますか？（ゲーム内のプレイヤーは切断されます）",
            view=view,
            ephemeral=True,
            wait=True,
        )
        await view.wait()
        if view.value is not True:
            await message.edit(content=f"**{name}** の停止をキャンセルしました。", view=None)
            return
        try:
            outcome = await self.manager.stop(name)
        except HANDLED_ERRORS as exc:
            LOG.info("停止に失敗しました: %s (%s)", name, exc)
            await message.edit(content=f"❌ **{name}**: {self._error_text(exc)}", view=None)
            return
        await message.edit(content="", embed=build_stop_embed(outcome), view=None)

    async def _flow_status(self, interaction: discord.Interaction, name: str) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            status = await self.manager.status(name)
        except HANDLED_ERRORS as exc:
            await interaction.edit_original_response(content=f"❌ **{name}**: {self._error_text(exc)}")
            return
        await interaction.edit_original_response(content="", embed=build_status_embed(status))

    # ---- コマンド ------------------------------------------------------
    @group.command(name="menu", description="サーバー一覧から選択して起動・停止します")
    async def menu(self, interaction: discord.Interaction) -> None:
        if not await self._ensure_allowed(interaction):
            return
        servers = self.manager.discover()
        view = MenuView(
            servers,
            on_start=self._flow_start,
            on_stop=self._flow_stop,
            on_status=self._flow_status,
            author_id=interaction.user.id,
        )
        await interaction.response.send_message(
            embed=build_server_list_embed(servers, self.settings.servers_dir),
            view=view if servers else None,
            ephemeral=True,
        )

    @group.command(name="list", description="検知されたサーバーの一覧を表示します")
    async def list_servers(self, interaction: discord.Interaction) -> None:
        if not await self._ensure_allowed(interaction):
            return
        servers = self.manager.discover()
        await interaction.response.send_message(
            embed=build_server_list_embed(servers, self.settings.servers_dir), ephemeral=True
        )

    @group.command(name="start", description="指定したサーバーを起動します")
    @app_commands.describe(name="起動するサーバーのフォルダ名")
    @app_commands.autocomplete(name=_name_autocomplete)
    @app_commands.checks.dynamic_cooldown(_cooldown_rate)
    async def start(self, interaction: discord.Interaction, name: str) -> None:
        if not await self._ensure_allowed(interaction):
            return
        await self._flow_start(interaction, name)

    @group.command(name="stop", description="指定したサーバーを停止します（確認あり）")
    @app_commands.describe(name="停止するサーバーのフォルダ名")
    @app_commands.autocomplete(name=_name_autocomplete)
    @app_commands.checks.dynamic_cooldown(_cooldown_rate)
    async def stop(self, interaction: discord.Interaction, name: str) -> None:
        if not await self._ensure_allowed(interaction):
            return
        await self._flow_stop(interaction, name)

    @group.command(name="status", description="サーバーの状態を表示します（省略時は全サーバー）")
    @app_commands.describe(name="状態を確認するサーバーのフォルダ名（省略可）")
    @app_commands.autocomplete(name=_name_autocomplete)
    async def status(self, interaction: discord.Interaction, name: str | None = None) -> None:
        if not await self._ensure_allowed(interaction):
            return
        if name:
            await self._flow_status(interaction, name)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        statuses = await self.manager.status_all()
        await interaction.edit_original_response(content="", embed=build_status_all_embed(statuses))

    @group.command(name="init", description="compose を生成して内容を確認します（起動はしません）")
    @app_commands.describe(name="compose を生成するサーバーのフォルダ名")
    @app_commands.autocomplete(name=_name_autocomplete)
    @app_commands.checks.dynamic_cooldown(_cooldown_rate)
    async def init(self, interaction: discord.Interaction, name: str) -> None:
        if not await self._ensure_allowed(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            scaffold = await self.manager.init(name)
        except HANDLED_ERRORS as exc:
            LOG.info("compose 生成に失敗しました: %s (%s)", name, exc)
            await interaction.edit_original_response(content=f"❌ **{name}**: {self._error_text(exc)}")
            return
        await interaction.edit_original_response(content="", embed=build_scaffold_embed(name, scaffold))

    # ---- エラーハンドラ -------------------------------------------------
    async def cog_app_command_error(self, interaction: discord.Interaction, error: Exception) -> None:
        if isinstance(error, app_commands.CommandOnCooldown):
            await self._respond(
                interaction,
                f"⏳ 連続実行は控えてください。あと {error.retry_after:.1f} 秒待ってから再実行してください。",
            )
            return
        LOG.exception("コマンド実行中にエラーが発生しました", exc_info=error)
        await self._respond(interaction, "⚠️ コマンドの実行に失敗しました。Bot のログを確認してください。")


async def setup(bot: MCSVSelectorBot) -> None:
    await bot.add_cog(MCServerCog(bot))
