"""Discord スラッシュコマンド `/mcserver` の実装。"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..core.autostop import AutoStopMonitor
from ..core.compose import ComposeError
from ..core.discovery import DetectedServer
from ..core.runtime import ServerBusyError, ServerManager, ServerNotFoundError
from ..core.scaffold import ScaffoldError, resolve_display_name
from ..core.server_settings import (
    ServerSettings,
    ServerSettingsError,
    load_server_settings,
    save_server_settings,
    settings_path,
)
from ..ui.embeds import (
    SettingsEntry,
    build_scaffold_embed,
    build_server_list_embed,
    build_settings_all_embed,
    build_settings_embed,
    build_settings_update_all_embed,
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
        self.auto_stop = AutoStopMonitor(
            self.manager, default_minutes=self.settings.auto_stop_default_minutes
        )
        self._auto_stop_loop = tasks.loop(
            seconds=max(1.0, self.settings.auto_stop_poll_seconds)
        )(self._auto_stop_tick)
        if not self.settings.has_allowlist:
            # 許可リストを使わない場合は Manage Server 権限を持つ人のみ表示
            self.group.default_permissions = discord.Permissions(manage_guild=True)
            self.settings_command.default_permissions = discord.Permissions(manage_guild=True)

    # ---- ライフサイクル ------------------------------------------------
    async def cog_load(self) -> None:
        self._auto_stop_loop.start()

    def cog_unload(self) -> None:
        self._auto_stop_loop.cancel()

    async def _auto_stop_tick(self) -> None:
        try:
            outcomes = await self.auto_stop.tick()
        except Exception:  # noqa: BLE001 - 監視ループを止めない
            LOG.exception("自動停止の監視中にエラーが発生しました")
            return
        for outcome in outcomes:
            LOG.info(
                "プレイヤー不在が %d 分続いたため %s を自動停止しました",
                outcome.minutes,
                outcome.server_name,
            )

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

    @staticmethod
    async def _defer_public(interaction: discord.Interaction) -> None:
        """スラッシュコマンドを公開の「Bot is thinking...」状態にする。"""
        await interaction.response.defer(ephemeral=False, thinking=True)

    def _progress(
        self, interaction: discord.Interaction, name: str
    ) -> Callable[[str], Awaitable[None]]:
        async def progress(message: str) -> None:
            try:
                await interaction.edit_original_response(content=f"⏳ **{name}** — {message}")
            except discord.HTTPException:
                LOG.debug("進捗メッセージの更新に失敗しました", exc_info=True)

        return progress

    @staticmethod
    def _progress_for_message(
        message: discord.WebhookMessage, name: str
    ) -> Callable[[str], Awaitable[None]]:
        """メニューから実行したとき用。公開 followup メッセージを進捗表示に使う。"""

        async def progress(text: str) -> None:
            try:
                await message.edit(content=f"⏳ **{name}** — {text}")
            except discord.HTTPException:
                LOG.debug("進捗メッセージの更新に失敗しました", exc_info=True)

        return progress

    @staticmethod
    async def _send_flow_message(
        interaction: discord.Interaction,
        *,
        component: bool,
        content: str,
        view: discord.ui.View | None = None,
    ) -> discord.WebhookMessage | discord.InteractionMessage:
        """start/stop の公開メッセージを送る（または元メッセージを編集する）。

        スラッシュコマンドは defer した元の応答を編集する。メニューのボタンは
        元のメッセージが ephemeral なので、公開 followup を新しく送る。
        """
        if component:
            return await interaction.followup.send(content=content, view=view, wait=True)
        return await interaction.edit_original_response(content=content, view=view)

    # ---- フロー --------------------------------------------------------
    async def _flow_start(
        self,
        interaction: discord.Interaction,
        name: str,
        *,
        stop_running: bool = False,
    ) -> None:
        # 起動結果はサーバーを利用する全員が把握できるよう、公開メッセージで返す
        component = interaction.type is not discord.InteractionType.application_command
        message: discord.WebhookMessage | None = None
        if component:
            # メニュー本体は ephemeral なので、公開 followup を進捗表示に使う
            await interaction.response.defer()
            message = await interaction.followup.send(
                content=f"⏳ **{name}** — 起動準備中…", wait=True
            )
            progress = self._progress_for_message(message, name)
        else:
            await self._defer_public(interaction)
            progress = self._progress(interaction, name)

        try:
            outcome = await self.manager.start(
                name,
                progress=progress,
                stop_running=stop_running,
            )
        except HANDLED_ERRORS as exc:
            LOG.info("起動に失敗しました: %s (%s)", name, exc)
            content = f"❌ **{name}**: {self._error_text(exc)}"
            if message is None:
                await interaction.edit_original_response(content=content)
            else:
                await message.edit(content=content)
            return
        embed = build_start_embed(outcome)
        if message is None:
            await interaction.edit_original_response(content="", embed=embed)
        else:
            await message.edit(content="", embed=embed)

    async def _flow_stop(self, interaction: discord.Interaction, name: str) -> None:
        # 停止結果（および確認）も全員に見えるようにする
        component = interaction.type is not discord.InteractionType.application_command
        if component:
            await interaction.response.defer()
        else:
            await self._defer_public(interaction)
        try:
            running = await self.manager.is_running(name)
        except HANDLED_ERRORS as exc:
            await self._send_flow_message(
                interaction,
                component=component,
                content=f"❌ **{name}**: {self._error_text(exc)}",
            )
            return
        if not running:
            # 停止済みのコンテナが残っている場合に備え、ここでも down を実行する
            try:
                await self.manager.stop(name)
            except HANDLED_ERRORS as exc:
                LOG.info("停止済みコンテナの削除に失敗しました: %s (%s)", name, exc)
                await self._send_flow_message(
                    interaction,
                    component=component,
                    content=f"❌ **{name}**: {self._error_text(exc)}",
                )
                return
            await self._send_flow_message(
                interaction,
                component=component,
                content=(
                    f"ℹ️ **{name}** は起動していません。"
                    "（停止済みのコンテナがある場合は削除しました）"
                ),
            )
            return

        view = ConfirmView(author_id=interaction.user.id, confirm_label="停止する")
        message = await self._send_flow_message(
            interaction,
            component=component,
            content=(
                f"**{name}** を停止してコンテナを削除しますか？"
                "（ゲーム内のプレイヤーは切断されます。サーバーデータは残ります）"
            ),
            view=view,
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
    @app_commands.describe(
        name="起動するサーバーのフォルダ名",
        stop_running=(
            "起動前に、現在動いている他のサーバーをすべて停止してコンテナを削除する"
            "（既定: 停止しない）"
        ),
    )
    @app_commands.autocomplete(name=_name_autocomplete)
    @app_commands.checks.dynamic_cooldown(_cooldown_rate)
    async def start(
        self,
        interaction: discord.Interaction,
        name: str,
        stop_running: bool = False,
    ) -> None:
        if not await self._ensure_allowed(interaction):
            return
        await self._flow_start(interaction, name, stop_running=stop_running)

    @group.command(
        name="stop",
        description="指定したサーバーを停止してコンテナを削除します（確認あり）",
    )
    @app_commands.describe(name="停止してコンテナを削除するサーバーのフォルダ名")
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

    # ---- 設定 ----------------------------------------------------------
    def _settings_entry(self, server: DetectedServer) -> SettingsEntry:
        """1 サーバーの現在の設定を読む（失敗も SettingsEntry で返す）。"""
        try:
            settings = load_server_settings(
                server.path, default_minutes=self.settings.auto_stop_default_minutes
            )
        except ServerSettingsError as exc:
            return SettingsEntry(server_name=server.name, error=str(exc))
        return SettingsEntry(
            server_name=server.name,
            settings=settings,
            configured=settings_path(server.path).is_file(),
        )

    def _update_settings_entry(
        self,
        server: DetectedServer,
        *,
        auto_stop: bool | None,
        minutes: int | None,
    ) -> SettingsEntry:
        """1 サーバーの設定を更新する（指定した項目だけ変更）。"""
        try:
            current = load_server_settings(
                server.path, default_minutes=self.settings.auto_stop_default_minutes
            )
            updated = ServerSettings(
                auto_stop_enabled=current.auto_stop_enabled if auto_stop is None else auto_stop,
                auto_stop_minutes=current.auto_stop_minutes if minutes is None else int(minutes),
            )
            save_server_settings(server.path, updated)
        except ServerSettingsError as exc:
            return SettingsEntry(server_name=server.name, error=str(exc))
        return SettingsEntry(server_name=server.name, settings=updated, configured=True)

    async def _settings_all(
        self,
        interaction: discord.Interaction,
        *,
        auto_stop: bool | None,
        minutes: int | None,
    ) -> None:
        """`name` 省略時の表示・一括更新。"""
        servers = [server for server in self.manager.discover() if server.valid_name]
        if not servers:
            await interaction.edit_original_response(
                content=f"サーバーが見つかりません（検知フォルダ: `{self.settings.servers_dir}`）。"
            )
            return

        if auto_stop is None and minutes is None:
            embed = build_settings_all_embed(
                [self._settings_entry(server) for server in servers]
            )
        else:
            entries = [
                self._update_settings_entry(server, auto_stop=auto_stop, minutes=minutes)
                for server in servers
            ]
            embed = build_settings_update_all_embed(
                entries, auto_stop=auto_stop, minutes=minutes
            )
        await interaction.edit_original_response(content="", embed=embed)

    @app_commands.command(
        name="settings",
        description="サーバーごとの設定（プレイヤー不在時の自動停止など）を表示・変更します",
    )
    @app_commands.describe(
        name="設定するサーバーのフォルダ名（省略時はすべてのサーバー）",
        auto_stop="プレイヤー不在時に自動停止するか（省略時は変更しません）",
        minutes="自動停止までの無人の時間（分）。1〜1440、省略時は変更しません",
    )
    @app_commands.autocomplete(name=_name_autocomplete)
    async def settings_command(
        self,
        interaction: discord.Interaction,
        name: str | None = None,
        auto_stop: bool | None = None,
        minutes: app_commands.Range[int, 1, 1440] | None = None,
    ) -> None:
        if not await self._ensure_allowed(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        if name is None:
            await self._settings_all(interaction, auto_stop=auto_stop, minutes=minutes)
            return

        try:
            server = self.manager.get(name)
        except ServerNotFoundError as exc:
            LOG.info("設定の対象が見つかりません: %s (%s)", name, exc)
            await interaction.edit_original_response(content=f"❌ **{name}**: {self._error_text(exc)}")
            return

        entry = (
            self._settings_entry(server)
            if auto_stop is None and minutes is None
            else self._update_settings_entry(server, auto_stop=auto_stop, minutes=minutes)
        )
        if entry.error is not None or entry.settings is None:
            detail = entry.error or "設定を読み込めませんでした"
            LOG.info("設定の処理に失敗しました: %s (%s)", name, detail)
            await interaction.edit_original_response(content=f"❌ **{name}**: {detail}")
            return
        await interaction.edit_original_response(
            content="", embed=build_settings_embed(server, entry.settings)
        )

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
