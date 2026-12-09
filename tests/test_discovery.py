"""discovery.py のテスト。"""

from __future__ import annotations

from pathlib import Path

from bot.core.discovery import DetectedServer, discover_servers, find_server


def _mkdir(root: Path, name: str) -> Path:
    path = root / name
    path.mkdir(parents=True)
    return path


def test_detects_compose_folder(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    path = _mkdir(root, "Aserver")
    (path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")

    servers = discover_servers(root)
    assert [server.name for server in servers] == ["Aserver"]
    server = servers[0]
    assert server.compose_file == path / "docker-compose.yml"
    assert server.needs_scaffold is False
    assert server.state_label == "compose あり"
    assert server.project_name == "aserver"


def test_detects_compose_variants(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    for name, filename in (("a", "compose.yaml"), ("b", "compose.yml"), ("c", "docker-compose.yaml")):
        path = _mkdir(root, name)
        (path / filename).write_text("services: {}\n", encoding="utf-8")

    servers = discover_servers(root)
    assert {server.name for server in servers} == {"a", "b", "c"}
    assert all(server.compose_file is not None for server in servers)


def test_detects_server_files_without_compose(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    path = _mkdir(root, "Bserver")
    (path / "server.jar").write_bytes(b"")
    (path / "server.properties").write_text("server-port=25570\n", encoding="utf-8")

    server = discover_servers(root)[0]
    assert server.compose_file is None
    assert server.has_server_files is True
    assert server.needs_scaffold is True
    assert "既存ファイル利用" in server.state_label


def test_detects_any_jar(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    path = _mkdir(root, "Cserver")
    (path / "paper-1.21.4.jar").write_bytes(b"")
    server = discover_servers(root)[0]
    assert server.has_server_files is True


def test_empty_folder_is_detected_as_uninitialized(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    _mkdir(root, "Empty")
    server = discover_servers(root)[0]
    assert server.compose_file is None
    assert server.has_server_files is False
    assert "新規構築" in server.state_label


def test_skips_hidden_and_underscore_folders(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    _mkdir(root, ".hidden")
    _mkdir(root, "_backup")
    _mkdir(root, "Visible")
    (root / "file.txt").write_text("", encoding="utf-8")

    servers = discover_servers(root)
    assert [server.name for server in servers] == ["Visible"]


def test_invalid_folder_name_is_flagged(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    _mkdir(root, "bad name!")
    server = discover_servers(root)[0]
    assert server.valid_name is False
    assert server.can_be_managed is False
    assert server.needs_scaffold is False


def test_project_name_is_sanitized() -> None:
    server = DetectedServer(
        name="My Server_01", path=Path("/tmp/x"), compose_file=None, has_server_files=False, valid_name=False
    )
    assert server.project_name == "my-server_01"


def test_find_server_matches_exact_name_only(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    _mkdir(root, "Aserver")
    _mkdir(root, "Bserver")

    assert find_server(root, "Aserver") is not None
    assert find_server(root, "aserver") is None
    assert find_server(root, "Aserver/..") is None
    assert find_server(root, "../Aserver") is None


def test_missing_servers_dir_returns_empty(tmp_path: Path) -> None:
    assert discover_servers(tmp_path / "nope") == []
