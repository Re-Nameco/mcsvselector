"""scaffold.py のテスト。"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("yaml")

from bot.config import Settings  # noqa: E402
from bot.core.discovery import discover_servers  # noqa: E402
from bot.core.scaffold import (  # noqa: E402
    COMPOSE_OUTPUT_NAME,
    ENV_FILENAME,
    GENERATED_MARKER,
    OVERRIDE_FILENAME,
    ScaffoldError,
    allocate_port,
    ensure_compose,
    load_overrides,
    read_env_port,
    read_server_properties,
    read_server_properties_port,
    resolve_declared_port,
    resolve_display_name,
)


def make_settings(tmp_path: Path, **overrides) -> Settings:
    values = {"token": "token", "servers_dir": tmp_path}
    values.update(overrides)
    return Settings(**values)


def make_server(root: Path, name: str = "Aserver"):
    path = root / name
    path.mkdir(parents=True, exist_ok=True)
    return discover_servers(root)[0]


def test_generates_fresh_compose(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    server = make_server(root)
    settings = make_settings(root)

    result = ensure_compose(server, settings=settings, used_ports=set())

    assert result.created is True
    assert result.compose_path == server.path / COMPOSE_OUTPUT_NAME
    assert result.port == 25565
    assert result.template == "compose_fresh.yml.tmpl"
    assert result.data_dir == "data"
    assert result.content.startswith(GENERATED_MARKER)
    assert "./data:/data" in result.content
    assert 'TYPE: "PAPER"' in result.content
    assert 'VERSION: "LATEST"' in result.content
    assert 'EULA: "TRUE"' in result.content
    assert "${MC_PORT:-25565}:25565" in result.content
    assert (server.path / "data").is_dir()
    assert read_env_port(server.path / ENV_FILENAME) == 25565


def test_fresh_template_matches_data_properties_port(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    path = root / "Aserver"
    (path / "data").mkdir(parents=True)
    (path / "data" / "server.properties").write_text("server-port=25570\n", encoding="utf-8")
    server = discover_servers(root)[0]

    result = ensure_compose(server, settings=make_settings(root), used_ports=set())

    assert result.template == "compose_fresh.yml.tmpl"
    assert result.port == 25570
    assert read_env_port(path / ENV_FILENAME) == 25570
    assert '"${MC_PORT:-25565}:25570"' in result.content


def test_uses_existing_files_template(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    path = root / "Aserver"
    path.mkdir(parents=True)
    (path / "server.jar").write_bytes(b"")
    (path / "server.properties").write_text("server-port=25570\n", encoding="utf-8")
    server = discover_servers(root)[0]
    settings = make_settings(root)

    result = ensure_compose(server, settings=settings, used_ports={25570})

    assert result.created is True
    assert result.template == "compose_existing_root.yml.tmpl"
    assert "./:/data" in result.content
    assert 'TYPE: "CUSTOM"' in result.content
    assert 'CUSTOM_SERVER: "server.jar"' in result.content
    # server.properties のポートが使われているので別ポートが割り当てられる
    assert result.port == 25565
    assert read_env_port(path / ENV_FILENAME) == 25565
    # コンテナ内は server.properties の server-port で待ち受けるので公開先も合わせる
    assert '"${MC_PORT:-25565}:25570"' in result.content


def test_picks_other_jar_when_server_jar_absent(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    path = root / "Aserver"
    path.mkdir(parents=True)
    (path / "paper-1.21.4.jar").write_bytes(b"")
    server = discover_servers(root)[0]

    result = ensure_compose(server, settings=make_settings(root), used_ports=set())
    assert 'CUSTOM_SERVER: "paper-1.21.4.jar"' in result.content


def test_override_file_is_applied(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    server = make_server(root)
    (server.path / OVERRIDE_FILENAME).write_text(
        "\n".join(
            [
                "type: FABRIC",
                'version: "1.21.4"',
                "memory: 6G",
                "port: 25570",
                "data_dir: data",
                'display_name: "サバイバル"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    overrides = load_overrides(server.path / OVERRIDE_FILENAME)
    assert overrides.type == "FABRIC"
    assert overrides.port == 25570

    result = ensure_compose(server, settings=make_settings(root), used_ports=set())
    assert 'TYPE: "FABRIC"' in result.content
    assert 'VERSION: "1.21.4"' in result.content
    assert 'MEMORY: "6G"' in result.content
    assert result.port == 25570
    assert resolve_display_name(server) == "サバイバル"


def test_override_data_dir_dot_uses_existing_template(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    server = make_server(root)
    (server.path / OVERRIDE_FILENAME).write_text("data_dir: .\n", encoding="utf-8")

    result = ensure_compose(server, settings=make_settings(root), used_ports=set())
    assert result.template == "compose_existing_root.yml.tmpl"
    assert "./:/data" in result.content


def test_existing_compose_is_not_modified(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    path = root / "Aserver"
    path.mkdir(parents=True)
    custom = "# my own compose\nservices:\n  minecraft:\n    image: custom:latest\n"
    (path / "docker-compose.yml").write_text(custom, encoding="utf-8")
    server = discover_servers(root)[0]

    result = ensure_compose(server, settings=make_settings(root), used_ports=set())

    assert result.created is False
    assert result.template == "existing"
    assert result.content == custom
    assert (path / "docker-compose.yml").read_text(encoding="utf-8") == custom
    assert not (path / ENV_FILENAME).exists()


def test_second_call_is_idempotent(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    server = make_server(root)
    settings = make_settings(root)

    first = ensure_compose(server, settings=settings, used_ports=set())
    server = discover_servers(root)[0]
    second = ensure_compose(server, settings=settings, used_ports=set())

    assert first.created is True
    assert second.created is False
    assert second.content == first.content
    assert read_env_port(server.path / ENV_FILENAME) == first.port


def test_prefers_server_properties_port(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    path = root / "Aserver"
    path.mkdir(parents=True)
    (path / "server.jar").write_bytes(b"")
    (path / "server.properties").write_text("server-port=25570\n", encoding="utf-8")
    server = discover_servers(root)[0]

    result = ensure_compose(server, settings=make_settings(root), used_ports={25565})

    assert result.port == 25570
    assert read_env_port(path / ENV_FILENAME) == 25570
    assert '"${MC_PORT:-25565}:25570"' in result.content


def test_existing_properties_port_outside_range_is_kept(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    path = root / "Aserver"
    path.mkdir(parents=True)
    (path / "server.jar").write_bytes(b"")
    (path / "server.properties").write_text("server-port=20099\n", encoding="utf-8")
    server = discover_servers(root)[0]

    result = ensure_compose(server, settings=make_settings(root), used_ports=set())

    # PORT_RANGE 外でも既存サーバーの待ち受けポートを尊重する（コンテナ側も 20099）
    assert result.port == 20099
    assert read_env_port(path / ENV_FILENAME) == 20099
    assert '"${MC_PORT:-25565}:20099"' in result.content


def test_allocate_port_prefers_free_port() -> None:
    assert allocate_port(set(), 25580, (25565, 25600)) == 25580
    assert allocate_port({25580}, 25580, (25565, 25600)) == 25565
    assert allocate_port({25565, 25566}, None, (25565, 25600)) == 25567


def test_allocate_port_raises_when_range_is_full() -> None:
    with pytest.raises(ScaffoldError):
        allocate_port({25565, 25566}, None, (25565, 25566))


def test_invalid_override_key(tmp_path: Path) -> None:
    path = tmp_path / OVERRIDE_FILENAME
    path.write_text("typo_key: true\n", encoding="utf-8")
    with pytest.raises(ScaffoldError):
        load_overrides(path)


def test_invalid_override_data_dir(tmp_path: Path) -> None:
    path = tmp_path / OVERRIDE_FILENAME
    path.write_text('data_dir: "../escape"\n', encoding="utf-8")
    with pytest.raises(ScaffoldError):
        load_overrides(path)


def test_invalid_override_port(tmp_path: Path) -> None:
    path = tmp_path / OVERRIDE_FILENAME
    path.write_text("port: 70000\n", encoding="utf-8")
    with pytest.raises(ScaffoldError):
        load_overrides(path)


def test_invalid_folder_name_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    (root / "bad name").mkdir(parents=True)
    server = discover_servers(root)[0]
    with pytest.raises(ScaffoldError):
        ensure_compose(server, settings=make_settings(root), used_ports=set())


def test_read_server_properties_prefers_root(tmp_path: Path) -> None:
    (tmp_path / "server.properties").write_text(
        "server-port=25570\nserver-ip=127.0.0.1\n", encoding="utf-8"
    )
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "server.properties").write_text(
        "server-port=25580\nmotd=data\n", encoding="utf-8"
    )

    properties = read_server_properties(tmp_path)

    assert properties["server-port"] == "25570"
    assert properties["server-ip"] == "127.0.0.1"
    assert properties["motd"] == "data"


def test_read_server_properties_port_from_data_dir(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "server.properties").write_text(
        "# comment\nmotd=hello\nserver-port=25599\n", encoding="utf-8"
    )
    assert read_server_properties_port(tmp_path) == 25599


def test_read_env_port_handles_quotes_and_comments(tmp_path: Path) -> None:
    env = tmp_path / ENV_FILENAME
    env.write_text('# comment\nMC_PORT="25577"\n', encoding="utf-8")
    assert read_env_port(env) == 25577


def test_resolve_declared_port_prefers_env(tmp_path: Path) -> None:
    path = tmp_path / "Aserver"
    path.mkdir()
    (path / "server.properties").write_text("server-port=25570\n", encoding="utf-8")
    (path / ENV_FILENAME).write_text("MC_PORT=25580\n", encoding="utf-8")
    (path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    server = discover_servers(tmp_path)[0]
    assert resolve_declared_port(server) == 25580


def test_settings_defaults_used_in_compose(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    server = make_server(root)
    settings = make_settings(root, default_type="VANILLA", default_version="1.20.6", default_memory="2G")
    result = ensure_compose(server, settings=settings, used_ports=set())
    assert 'TYPE: "VANILLA"' in result.content
    assert 'VERSION: "1.20.6"' in result.content
    assert 'MEMORY: "2G"' in result.content


def test_data_dir_permission_error_has_actionable_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "servers"
    server = make_server(root)
    original_mkdir = Path.mkdir

    def fake_mkdir(self: Path, *args, **kwargs):
        if self.name == "data":
            raise PermissionError(13, "Permission denied", str(self))
        return original_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", fake_mkdir)
    with pytest.raises(ScaffoldError) as excinfo:
        ensure_compose(server, settings=make_settings(root), used_ports=set())

    message = str(excinfo.value)
    assert "データディレクトリを作成できません" in message
    assert "chown -R" in message

