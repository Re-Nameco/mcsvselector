"""サーバー選択メニューと確認ダイアログ。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import discord

from ..core.discovery import DetectedServer
from ..core.scaffold import resolve_display_name

PAGE_SIZE = 25

ActionCallback = Callable[[discord.Interaction, str], Awaitable[None]]


class ConfirmView(discord.ui.View):
    """はい / いいえ の 2 択。`value` に結果が入る。"""

    def __init__(
        self, *, author_id: int | None = None, confirm_label: str = "実行する", timeout: float = 60.0
    ) -> None:
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.value: bool | None = None

        confirm = discord.ui.Button(label=confirm_label, style=discord.ButtonStyle.danger)
        confirm.callback = self._on_confirm
        cancel = discord.ui.Button(label="キャンセル", style=discord.ButtonStyle.secondary)
        cancel.callback = self._on_cancel
        self.add_item(confirm)
        self.add_item(cancel)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.author_id is not None and interaction.user.id != self.author_id:
            await interaction.response.send_message("この確認は実行者だけが操作できます。", ephemeral=True)
            return False
        return True

    async def _on_confirm(self, interaction: discord.Interaction) -> None:
        self.value = True
        await interaction.response.defer()
        self.stop()

    async def _on_cancel(self, interaction: discord.Interaction) -> None:
        self.value = False
        await interaction.response.defer()
        self.stop()


class MenuView(discord.ui.View):
    """サーバー選択（ページング付き）＋ 起動 / 停止 / 状態 ボタン。"""

    def __init__(
        self,
        servers: list[DetectedServer],
        *,
        on_start: ActionCallback,
        on_stop: ActionCallback,
        on_status: ActionCallback,
        author_id: int | None = None,
        timeout: float = 300.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.servers = servers
        self.on_start = on_start
        self.on_stop = on_stop
        self.on_status = on_status
        self.author_id = author_id
        self.page = 0
        self.selected: str | None = None
        self._build()

    @property
    def page_count(self) -> int:
        return max(1, (len(self.servers) + PAGE_SIZE - 1) // PAGE_SIZE)

    def _page_servers(self) -> list[DetectedServer]:
        start = self.page * PAGE_SIZE
        return self.servers[start : start + PAGE_SIZE]

    def _build(self) -> None:
        self.clear_items()
        page_servers = self._page_servers()
        options: list[discord.SelectOption] = []
        for server in page_servers:
            label = resolve_display_name(server)
            if not server.valid_name:
                label = f"{label}（使用不可）"
            options.append(
                discord.SelectOption(
                    label=label[:100],
                    value=server.name,
                    description=server.state_label[:100],
                    default=server.name == self.selected,
                )
            )
        if not options:
            options = [discord.SelectOption(label="サーバーがありません", value="__none__")]

        select: discord.ui.Select = discord.ui.Select(
            placeholder=f"サーバーを選択（{self.page + 1}/{self.page_count} ページ）",
            min_values=1,
            max_values=1,
            options=options,
            disabled=not page_servers,
        )
        select.callback = self._on_select
        self.add_item(select)

        if self.page_count > 1:
            prev_button = discord.ui.Button(
                label="前へ", style=discord.ButtonStyle.secondary, disabled=self.page == 0
            )
            prev_button.callback = self._on_prev
            next_button = discord.ui.Button(
                label="次へ", style=discord.ButtonStyle.secondary, disabled=self.page >= self.page_count - 1
            )
            next_button.callback = self._on_next
            self.add_item(prev_button)
            self.add_item(next_button)

        has_selection = self.selected is not None
        start_button = discord.ui.Button(
            label="起動", style=discord.ButtonStyle.success, disabled=not has_selection
        )
        start_button.callback = self._on_start
        stop_button = discord.ui.Button(
            label="停止", style=discord.ButtonStyle.danger, disabled=not has_selection
        )
        stop_button.callback = self._on_stop
        status_button = discord.ui.Button(
            label="状態", style=discord.ButtonStyle.primary, disabled=not has_selection
        )
        status_button.callback = self._on_status
        self.add_item(start_button)
        self.add_item(stop_button)
        self.add_item(status_button)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.author_id is not None and interaction.user.id != self.author_id:
            await interaction.response.send_message("このメニューは実行者だけが操作できます。", ephemeral=True)
            return False
        return True

    async def _on_select(self, interaction: discord.Interaction) -> None:
        values = interaction.data.get("values") if interaction.data else None
        if values:
            self.selected = str(values[0])
        self._build()
        await interaction.response.edit_message(view=self)

    async def _on_prev(self, interaction: discord.Interaction) -> None:
        self.page = max(0, self.page - 1)
        self._build()
        await interaction.response.edit_message(view=self)

    async def _on_next(self, interaction: discord.Interaction) -> None:
        self.page = min(self.page_count - 1, self.page + 1)
        self._build()
        await interaction.response.edit_message(view=self)

    async def _on_start(self, interaction: discord.Interaction) -> None:
        if self.selected is None:
            await interaction.response.send_message("先にサーバーを選択してください。", ephemeral=True)
            return
        await self.on_start(interaction, self.selected)

    async def _on_stop(self, interaction: discord.Interaction) -> None:
        if self.selected is None:
            await interaction.response.send_message("先にサーバーを選択してください。", ephemeral=True)
            return
        await self.on_stop(interaction, self.selected)

    async def _on_status(self, interaction: discord.Interaction) -> None:
        if self.selected is None:
            await interaction.response.send_message("先にサーバーを選択してください。", ephemeral=True)
            return
        await self.on_status(interaction, self.selected)
