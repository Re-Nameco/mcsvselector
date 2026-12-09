"""Discord の Embed / 文字列整形。"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import discord

from ..core.discovery import DetectedServer
from ..core.runtime import ServerStatus, StartOutcome, StopOutcome
from ..core.scaffold import ScaffoldResult

FIELD_VALUE_LIMIT = 1000
CODE_BLOCK_LIMIT = 1800


def _chunks(lines: Iterable[str], limit: int = FIELD_VALUE_LIMIT) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for line in lines:
        if size + len(line) + 1 > limit and current:
            chunks.append("\n".join(current))
            current = []
            size = 0
        current.append(line)
        size += len(line) + 1
    if current:
        chunks.append("\n".join(current))
    return chunks or [""]


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def server_state_line(server: DetectedServer) -> str:
    if not server.valid_name:
        return "⚠️ フォルダ名が不正（操作不可）"
    return f"⚙️ {server.state_label}" if server.compose_file is None else f"📦 {server.state_label}"


def build_server_list_embed(servers: list[DetectedServer], servers_dir: Path) -> discord.Embed:
    embed = discord.Embed(
        title="Minecraft サーバー一覧",
        description=f"検知フォルダ: `{servers_dir}`",
        color=discord.Color.blurple(),
    )
    if not servers:
        embed.add_field(
            name="サーバーが見つかりません",
            value=(
                f"`{servers_dir}` 直下にサーバーフォルダを作成してください。\n"
                "compose が無いフォルダは起動時に自動生成されます。"
            ),
            inline=False,
        )
        return embed

    lines = [f"• **{server.name}** — {server_state_line(server)}" for server in servers]
    for index, chunk in enumerate(_chunks(lines), start=1):
        name = "サーバー" if index == 1 else f"サーバー（続き {index}）"
        embed.add_field(name=name, value=chunk, inline=False)
    embed.set_footer(text="フォルダを追加するだけで一覧に反映されます（Bot 再起動不要）")
    return embed


def _ping_fields(ping, *, include_error: bool = True) -> list[tuple[str, str, bool]]:
    if ping.online:
        fields = [
            ("バージョン", ping.version or "不明", True),
            ("プレイヤー", _players_text(ping), True),
            ("応答", f"{ping.latency_ms} ms" if ping.latency_ms is not None else "不明", True),
        ]
        if ping.motd:
            fields.append(("MOTD", _truncate(ping.motd, 300), False))
        return fields
    if include_error:
        return [("SLP 応答", f"❌ 応答なし（{_truncate(ping.error or '原因不明', 300)}）", False)]
    return [("SLP 応答", "❌ 応答なし", False)]


def _players_text(ping) -> str:
    if ping.players_online is None:
        return "不明"
    if ping.players_max is None:
        return str(ping.players_online)
    return f"{ping.players_online} / {ping.players_max}"


def build_status_embed(status: ServerStatus) -> discord.Embed:
    ping = status.ping
    color = discord.Color.green() if ping.online else discord.Color.dark_grey()
    embed = discord.Embed(title=f"状態: {status.server.name}", color=color)
    if status.port is None:
        port_text = "未設定"
        slp_text = "未構築"
    else:
        port_text = str(status.port)
        slp_text = "オンライン" if ping.online else "オフライン"
    embed.add_field(name="ポート", value=port_text, inline=True)
    embed.add_field(
        name="コンテナ",
        value="起動中" if status.compose_running else "停止中",
        inline=True,
    )
    embed.add_field(name="SLP", value=slp_text, inline=True)
    if status.declared_port and status.port and status.declared_port != status.port:
        embed.add_field(
            name="⚠️ ポート不一致",
            value=(
                f"`.env` の `MC_PORT={status.declared_port}` と実際の公開ポート "
                f"{status.port} が一致しません。`.env` を直して再起動してください。"
            ),
            inline=False,
        )
    for name, value, inline in _ping_fields(ping):
        embed.add_field(name=name, value=value, inline=inline)
    # どのフォルダを読んでいるか分かると SERVERS_DIR の設定ミスに気付ける
    embed.set_footer(text=f"フォルダ: {status.server.path}")
    return embed


def build_status_all_embed(statuses: list[ServerStatus]) -> discord.Embed:
    embed = discord.Embed(title="全サーバーの状態", color=discord.Color.blurple())
    if not statuses:
        embed.description = "サーバーが見つかりません。"
        return embed
    lines = []
    for status in statuses:
        ping = status.ping
        icon = "🟢" if ping.online else ("🟡" if status.compose_running else "⚫")
        players = _players_text(ping) if ping.online else "-"
        mismatch = (
            f" ⚠️(.env は {status.declared_port})"
            if status.declared_port and status.port and status.declared_port != status.port
            else ""
        )
        lines.append(
            f"{icon} **{status.server.name}** — port {status.port or '?'}{mismatch}"
            f" / プレイヤー {players}"
            f" / コンテナ {'起動中' if status.compose_running else '停止中'}"
        )
    for index, chunk in enumerate(_chunks(lines), start=1):
        embed.add_field(name="状態" if index == 1 else f"状態（続き {index}）", value=chunk, inline=False)
    embed.set_footer(text="🟢 SLP応答あり / 🟡 コンテナ起動中だが応答なし / ⚫ 停止中")
    return embed


def build_start_embed(outcome: StartOutcome) -> discord.Embed:
    ping = outcome.ping
    if outcome.already_running:
        title = f"{outcome.server.name} は既に起動しています"
        color = discord.Color.blurple()
    elif ping.online:
        title = f"{outcome.server.name} を起動しました"
        color = discord.Color.green()
    else:
        title = f"{outcome.server.name} の起動処理を実行しました"
        color = discord.Color.orange()

    embed = discord.Embed(title=title, color=color)
    embed.add_field(name="ポート", value=str(outcome.port), inline=True)
    embed.add_field(
        name="compose",
        value="自動生成" if outcome.scaffold.created else "既存を利用",
        inline=True,
    )
    embed.add_field(name="SLP", value="オンライン" if ping.online else "まだ応答なし", inline=True)
    for name, value, inline in _ping_fields(ping):
        embed.add_field(name=name, value=value, inline=inline)
    if not ping.online:
        embed.set_footer(
            text="起動に時間がかかる場合は /mcserver status で状態を確認してください。"
        )
    return embed


def build_stop_embed(outcome: StopOutcome) -> discord.Embed:
    if outcome.was_running:
        return discord.Embed(
            title=f"{outcome.server.name} を停止しました",
            color=discord.Color.orange(),
        )
    return discord.Embed(
        title=f"{outcome.server.name} は起動していません",
        color=discord.Color.dark_grey(),
    )


def build_scaffold_embed(server_name: str, scaffold: ScaffoldResult) -> discord.Embed:
    if scaffold.created:
        title = f"{server_name}: compose を生成しました"
        color = discord.Color.green()
    else:
        title = f"{server_name}: 既存の compose を使用します"
        color = discord.Color.blurple()

    embed = discord.Embed(title=title, color=color)
    embed.add_field(name="ファイル", value=f"`{scaffold.compose_path}`", inline=False)
    if scaffold.port:
        embed.add_field(name="ポート", value=str(scaffold.port), inline=True)
    if scaffold.data_dir:
        embed.add_field(name="データ", value=f"`{scaffold.data_dir}`", inline=True)
    content = scaffold.content or "(内容を読み取れませんでした)"
    if len(content) > CODE_BLOCK_LIMIT:
        content = content[:CODE_BLOCK_LIMIT] + "\n... (省略)"
    embed.add_field(name="内容", value=f"```yaml\n{content}\n```", inline=False)
    return embed
