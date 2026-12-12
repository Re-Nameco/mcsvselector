"""Discord UI（Cog 登録・メニュー）のスモークテスト。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

discord = pytest.importorskip("discord")

from bot.cogs import mcserver  # noqa: E402
from bot.core.discovery import DetectedServer  # noqa: E402
from bot.ui.embeds import (  # noqa: E402
    SettingsEntry,
    build_server_list_embed,
    build_settings_all_embed,
    build_settings_embed,
    build_settings_update_all_embed,
    build_start_embed,
)
from bot.ui.views import PAGE_SIZE, MenuView  # noqa: E402


def make_server(name: str, *, compose: bool = False) -> DetectedServer:
    return DetectedServer(
        name=name,
        path=Path("/tmp") / name,
        compose_file=Path("/tmp") / name / "docker-compose.yml" if compose else None,
        has_server_files=False,
        valid_name=True,
    )


def make_cog(servers_dir: Path):
    from bot.config import Settings
    from bot.core.runtime import ServerManager

    class FakeBot:
        pass

    bot = FakeBot()
    bot.settings = Settings(token="token", servers_dir=servers_dir)
    bot.server_manager = ServerManager(bot.settings)
    return mcserver.MCServerCog(bot)


class _FakeResponse:
    def __init__(self) -> None:
        self.done = False
        self.defer_kwargs: dict | None = None

    def is_done(self) -> bool:
        return self.done

    async def defer(self, **kwargs) -> None:
        self.defer_kwargs = kwargs
        self.done = True


class _FakeMessage:
    def __init__(self) -> None:
        self.content: str | None = None
        self.embed = None
        self.view = None

    async def edit(self, **kwargs) -> None:
        self.content = kwargs.get("content", self.content)
        self.embed = kwargs.get("embed", self.embed)
        self.view = kwargs.get("view", self.view)


class _FakeFollowup:
    def __init__(self) -> None:
        self.sent: list[tuple[dict, _FakeMessage]] = []

    async def send(self, **kwargs) -> _FakeMessage:
        message = _FakeMessage()
        message.content = kwargs.get("content")
        message.view = kwargs.get("view")
        self.sent.append((kwargs, message))
        return message


class _FakeInteraction:
    def __init__(self) -> None:
        self.response = _FakeResponse()
        self.followup = _FakeFollowup()
        self.user = SimpleNamespace(id=1)
        self.type = discord.InteractionType.application_command
        self.edits: list[dict] = []
        self.original_message = _FakeMessage()

    async def edit_original_response(self, **kwargs) -> _FakeMessage:
        self.edits.append(kwargs)
        self.original_message.content = kwargs.get("content", self.original_message.content)
        self.original_message.embed = kwargs.get("embed", self.original_message.embed)
        self.original_message.view = kwargs.get("view", self.original_message.view)
        return self.original_message


def test_bot_module_imports() -> None:
    import bot.main as main_module

    assert main_module.MCSVSelectorBot.__name__ == "MCSVSelectorBot"


def test_cog_registers_expected_commands() -> None:
    names = {command.name for command in mcserver.MCServerCog.group.commands}
    assert names == {"menu", "list", "start", "stop", "status", "init"}
    assert mcserver.MCServerCog.group.name == "mcserver"


def test_cog_start_command_accepts_stop_running() -> None:
    command = mcserver.MCServerCog.start
    parameters = {parameter.name: parameter for parameter in command.parameters}

    assert list(parameters) == ["name", "stop_running"]
    assert parameters["name"].required is True
    assert parameters["stop_running"].required is False
    assert parameters["stop_running"].default is False


def test_start_flow_defers_publicly(tmp_path: Path) -> None:
    from bot.core.runtime import StartOutcome
    from bot.core.scaffold import ScaffoldResult
    from bot.core.status import PingResult

    cog = make_cog(tmp_path)
    server = make_server("Aserver", compose=True)
    outcome = StartOutcome(
        server=server,
        scaffold=ScaffoldResult(
            created=False,
            compose_path=server.path / "docker-compose.yml",
            content="",
            port=25565,
            template="existing",
            data_dir=None,
        ),
        port=25565,
        ping=PingResult(online=True),
    )

    async def fake_start(name: str, *, progress=None, stop_running: bool = False):
        return outcome

    cog.manager = SimpleNamespace(start=fake_start)
    interaction = _FakeInteraction()

    asyncio.run(cog._flow_start(interaction, "Aserver"))

    assert interaction.response.defer_kwargs == {"ephemeral": False, "thinking": True}
    assert interaction.original_message.embed is not None
    assert "起動しました" in (interaction.original_message.embed.title or "")


def test_start_flow_from_menu_uses_public_followup(tmp_path: Path) -> None:
    from bot.core.runtime import StartOutcome
    from bot.core.scaffold import ScaffoldResult
    from bot.core.status import PingResult

    cog = make_cog(tmp_path)
    server = make_server("Aserver", compose=True)
    outcome = StartOutcome(
        server=server,
        scaffold=ScaffoldResult(
            created=False,
            compose_path=server.path / "docker-compose.yml",
            content="",
            port=25565,
            template="existing",
            data_dir=None,
        ),
        port=25565,
        ping=PingResult(online=True),
    )

    async def fake_start(name: str, *, progress=None, stop_running: bool = False):
        return outcome

    cog.manager = SimpleNamespace(start=fake_start)
    interaction = _FakeInteraction()
    interaction.type = discord.InteractionType.component

    asyncio.run(cog._flow_start(interaction, "Aserver"))

    # メニュー（ephemeral）は更新せず、公開 followup を送る
    assert interaction.response.defer_kwargs == {}
    assert len(interaction.followup.sent) == 1
    kwargs, message = interaction.followup.sent[0]
    assert "ephemeral" not in kwargs
    assert message.embed is not None
    assert "起動しました" in (message.embed.title or "")


def test_stop_flow_defers_publicly_and_edits_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bot.core.runtime import StopOutcome

    cog = make_cog(tmp_path)
    server = make_server("Aserver", compose=True)

    async def fake_is_running(name: str) -> bool:
        return True

    async def fake_stop(name: str) -> StopOutcome:
        return StopOutcome(server=server, was_running=True)

    cog.manager = SimpleNamespace(is_running=fake_is_running, stop=fake_stop)

    class FakeConfirmView:
        def __init__(self, **kwargs) -> None:
            self.value = True

        async def wait(self) -> None:
            return None

    monkeypatch.setattr(mcserver, "ConfirmView", FakeConfirmView)
    interaction = _FakeInteraction()

    asyncio.run(cog._flow_stop(interaction, "Aserver"))

    assert interaction.response.defer_kwargs == {"ephemeral": False, "thinking": True}
    # 確認も結果も、defer で作られた元の公開メッセージを編集して表示する
    assert interaction.edits[0]["content"].startswith("**Aserver** を停止してコンテナを削除しますか")
    assert isinstance(interaction.edits[0]["view"], FakeConfirmView)
    assert interaction.original_message.embed is not None
    assert "停止しました" in (interaction.original_message.embed.title or "")
    assert "削除" in (interaction.original_message.embed.description or "")


def test_stop_flow_when_not_running_cleans_up_stopped_container(tmp_path: Path) -> None:
    from bot.core.runtime import StopOutcome

    cog = make_cog(tmp_path)
    server = make_server("Aserver", compose=True)
    stopped: list[str] = []

    async def fake_is_running(name: str) -> bool:
        return False

    async def fake_stop(name: str) -> StopOutcome:
        stopped.append(name)
        return StopOutcome(server=server, was_running=False)

    cog.manager = SimpleNamespace(is_running=fake_is_running, stop=fake_stop)
    interaction = _FakeInteraction()

    asyncio.run(cog._flow_stop(interaction, "Aserver"))

    # 起動していなくても、停止済みコンテナの削除のために stop（down）を呼ぶ
    assert stopped == ["Aserver"]
    assert interaction.response.defer_kwargs == {"ephemeral": False, "thinking": True}
    assert interaction.original_message.content is not None
    assert "起動していません" in interaction.original_message.content
    assert "削除" in interaction.original_message.content


def test_cog_registers_settings_command() -> None:
    command = mcserver.MCServerCog.settings_command

    assert command.name == "settings"
    parameters = {parameter.name: parameter for parameter in command.parameters}
    assert list(parameters) == ["name", "auto_stop", "minutes"]
    # name を省略すると全サーバーが対象になる
    assert parameters["name"].required is False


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


def test_cog_init_registers_settings_and_monitor(tmp_path: Path) -> None:
    cog = make_cog(tmp_path)

    assert cog.settings_command.name == "settings"
    # 許可リストが空なら Manage Server 権限保持者だけに表示する
    assert cog.settings_command.default_permissions.manage_guild is True
    assert cog.auto_stop.default_minutes == 10
    assert cog._auto_stop_loop.is_running() is False


def test_embed_renders_settings() -> None:
    from bot.core.server_settings import ServerSettings

    embed = build_settings_embed(
        make_server("Aserver"), ServerSettings(auto_stop_enabled=True, auto_stop_minutes=10)
    )

    assert embed.title == "設定: Aserver"
    values = "\n".join(field.value for field in embed.fields)
    assert "有効" in values
    assert "10 分" in values


def test_embed_renders_all_settings() -> None:
    from bot.core.server_settings import ServerSettings

    entries = [
        SettingsEntry(
            "Aserver",
            ServerSettings(auto_stop_enabled=True, auto_stop_minutes=10),
            configured=True,
        ),
        SettingsEntry("Bserver", ServerSettings(auto_stop_minutes=10)),
        SettingsEntry("Cserver", error="設定が壊れています"),
    ]

    embed = build_settings_all_embed(entries)

    assert embed.title == "全サーバーの設定"
    text = "\n".join(field.value for field in embed.fields)
    assert "Aserver" in text
    assert "✅ 有効" in text
    assert "未設定" in text
    assert "設定が壊れています" in text


def test_embed_renders_settings_update_all() -> None:
    from bot.core.server_settings import ServerSettings

    entries = [
        SettingsEntry(
            "Aserver",
            ServerSettings(auto_stop_enabled=True, auto_stop_minutes=15),
            configured=True,
        )
    ]

    embed = build_settings_update_all_embed(entries, auto_stop=True, minutes=15)

    assert "更新しました" in (embed.title or "")
    assert "自動停止 → ✅ 有効" in (embed.description or "")
    assert "無人時間 → 15 分" in (embed.description or "")
    assert "成功 1" in (embed.footer.text or "")


def test_cog_applies_settings_to_all_servers(tmp_path: Path) -> None:
    from bot.core.server_settings import (
        SETTINGS_FILENAME,
        ServerSettings,
        load_server_settings,
    )

    servers_dir = tmp_path / "Servers"
    servers_dir.mkdir()
    for name in ("Aserver", "Bserver"):
        (servers_dir / name).mkdir()
    (servers_dir / "invalid name").mkdir()
    cog = make_cog(servers_dir)

    servers = [server for server in cog.manager.discover() if server.valid_name]
    entries = [
        cog._update_settings_entry(server, auto_stop=True, minutes=10) for server in servers
    ]

    assert {entry.server_name for entry in entries} == {"Aserver", "Bserver"}
    assert all(entry.error is None for entry in entries)
    for name in ("Aserver", "Bserver"):
        assert (servers_dir / name / SETTINGS_FILENAME).is_file()
        assert load_server_settings(servers_dir / name) == ServerSettings(
            auto_stop_enabled=True, auto_stop_minutes=10
        )
    # フォルダ名が不正なものは対象外
    assert not (servers_dir / "invalid name" / SETTINGS_FILENAME).exists()


def test_cog_all_update_keeps_unspecified_values_and_skips_broken_file(tmp_path: Path) -> None:
    from bot.core.server_settings import (
        SETTINGS_FILENAME,
        ServerSettings,
        load_server_settings,
        save_server_settings,
    )

    servers_dir = tmp_path / "Servers"
    servers_dir.mkdir()
    (servers_dir / "Aserver").mkdir()
    (servers_dir / "Bserver").mkdir()
    save_server_settings(servers_dir / "Aserver", ServerSettings(True, 30))
    (servers_dir / "Bserver" / SETTINGS_FILENAME).write_text("{not json", encoding="utf-8")
    cog = make_cog(servers_dir)

    servers = [server for server in cog.manager.discover() if server.valid_name]
    entries = [
        cog._update_settings_entry(server, auto_stop=None, minutes=5) for server in servers
    ]
    by_name = {entry.server_name: entry for entry in entries}

    # 指定していない自動停止の有効/無効は維持し、分数だけ変更する
    assert by_name["Aserver"].error is None
    assert load_server_settings(servers_dir / "Aserver") == ServerSettings(True, 5)
    # 壊れた設定ファイルは上書きせず、そのサーバーだけ失敗として返す
    assert by_name["Bserver"].error is not None
    assert (servers_dir / "Bserver" / SETTINGS_FILENAME).read_text(encoding="utf-8") == "{not json"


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
        stopped_servers=("Bserver",),
    )
    embed = build_start_embed(outcome)
    assert "起動しました" in (embed.title or "")
    field_names = {field.name for field in embed.fields}
    assert "起動前に停止したサーバー" in field_names
    values = "\n".join(field.value for field in embed.fields)
    assert "Bserver" in values
