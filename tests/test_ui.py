"""Discord UI（Cog 登録・メニュー）のスモークテスト。"""

from __future__ import annotations

from pathlib import Path

import pytest

discord = pytest.importorskip("discord")

from bot.cogs import mcserver  # noqa: E402
from bot.core.discovery import DetectedServer  # noqa: E402
from bot.ui.embeds import build_server_list_embed, build_start_embed  # noqa: E402
from bot.ui.views import PAGE_SIZE, MenuView  # noqa: E402


def make_server(name: str, *, compose: bool = False) -> DetectedServer:
    return DetectedServer(
        name=name,
        path=Path("/tmp") / name,
        compose_file=Path("/tmp") / name / "docker-compose.yml" if compose else None,
        has_server_files=False,
        valid_name=True,
    )


def test_bot_module_imports() -> None:
    import bot.main as main_module

    assert main_module.MCSVSelectorBot.__name__ == "MCSVSelectorBot"


def test_cog_registers_expected_commands() -> None:
    names = {command.name for command in mcserver.MCServerCog.group.commands}
    assert names == {"menu", "list", "start", "stop", "status", "init"}
    assert mcserver.MCServerCog.group.name == "mcserver"


async def _noop(interaction, name: str) -> None:  # pragma: no cover - 呼ばれない
    return None


def test_menu_view_builds_select_and_buttons() -> None:
    servers = [make_server("Aserver"), make_server("Bserver", compose=True)]
    view = MenuView(servers, on_start=_noop, on_stop=_noop, on_status=_noop, author_id=1)

    assert view.page_count == 1
    assert view.selected is None
    labels = [item.label for item in view.children if isinstance(item, discord.ui.Button)]
    assert "起動" in labels
    assert "停止" in labels


def test_menu_view_paginates() -> None:
    servers = [make_server(f"S{i:02d}") for i in range(PAGE_SIZE + 5)]
    view = MenuView(servers, on_start=_noop, on_stop=_noop, on_status=_noop)

    assert view.page_count == 2
    labels = [item.label for item in view.children if isinstance(item, discord.ui.Button)]
    assert "次へ" in labels
    select = next(item for item in view.children if isinstance(item, discord.ui.Select))
    assert len(select.options) == PAGE_SIZE
    view.page = 1
    view._build()
    select = next(item for item in view.children if isinstance(item, discord.ui.Select))
    assert len(select.options) == 5


def test_embed_renders_server_list() -> None:
    embed = build_server_list_embed([make_server("Aserver"), make_server("Bserver", compose=True)], Path("/srv"))
    assert embed.title == "Minecraft サーバー一覧"
    text = "\n".join(field.value for field in embed.fields)
    assert "Aserver" in text
    assert "compose あり" in text


def test_embed_renders_start_result() -> None:
    from bot.core.runtime import StartOutcome
    from bot.core.scaffold import ScaffoldResult
    from bot.core.status import PingResult

    server = make_server("Aserver", compose=True)
    outcome = StartOutcome(
        server=server,
        scaffold=ScaffoldResult(
            created=True,
            compose_path=server.path / "docker-compose.yml",
            content="",
            port=25565,
            template="compose_fresh.yml.tmpl",
            data_dir="data",
        ),
        port=25565,
        ping=PingResult(online=True, version="1.21.4", players_online=1, players_max=20, latency_ms=12.5),
    )
    embed = build_start_embed(outcome)
    assert "起動しました" in (embed.title or "")
