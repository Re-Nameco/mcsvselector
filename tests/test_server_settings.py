"""server_settings.py（`.mcsettings.json`）のテスト。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bot.core.server_settings import (
    SETTINGS_FILENAME,
    ServerSettings,
    ServerSettingsError,
    load_server_settings,
    save_server_settings,
)


def make_root(tmp_path: Path) -> Path:
    root = tmp_path / "Aserver"
    root.mkdir()
    return root


def test_defaults_when_missing(tmp_path: Path) -> None:
    root = make_root(tmp_path)

    settings = load_server_settings(root)

    assert settings == ServerSettings(auto_stop_enabled=False, auto_stop_minutes=10)
    assert not (root / SETTINGS_FILENAME).exists()


def test_default_minutes_can_be_overridden(tmp_path: Path) -> None:
    root = make_root(tmp_path)

    assert load_server_settings(root, default_minutes=25).auto_stop_minutes == 25


def test_roundtrip(tmp_path: Path) -> None:
    root = make_root(tmp_path)

    path = save_server_settings(root, ServerSettings(auto_stop_enabled=True, auto_stop_minutes=15))

    assert path == root / SETTINGS_FILENAME
    assert load_server_settings(root) == ServerSettings(
        auto_stop_enabled=True, auto_stop_minutes=15
    )
    assert path.read_text(encoding="utf-8").endswith("\n")
    # 一時ファイルは残さない
    assert [item.name for item in root.iterdir()] == [SETTINGS_FILENAME]


def test_partial_file_uses_defaults(tmp_path: Path) -> None:
    root = make_root(tmp_path)
    (root / SETTINGS_FILENAME).write_text('{"auto_stop_enabled": true}\n', encoding="utf-8")

    settings = load_server_settings(root, default_minutes=30)

    assert settings.auto_stop_enabled is True
    assert settings.auto_stop_minutes == 30


def test_empty_file_uses_defaults(tmp_path: Path) -> None:
    root = make_root(tmp_path)
    (root / SETTINGS_FILENAME).write_text("", encoding="utf-8")

    assert load_server_settings(root) == ServerSettings()


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        "[]",
        '{"auto_stop_enabled": "yes"}',
        '{"auto_stop_minutes": "10"}',
        '{"auto_stop_minutes": true}',
        '{"auto_stop_minutes": 0}',
        '{"auto_stop_minutes": 1441}',
    ],
)
def test_invalid_file_raises(tmp_path: Path, content: str) -> None:
    root = make_root(tmp_path)
    (root / SETTINGS_FILENAME).write_text(content, encoding="utf-8")

    with pytest.raises(ServerSettingsError):
        load_server_settings(root)


def test_save_validates_minutes(tmp_path: Path) -> None:
    root = make_root(tmp_path)

    with pytest.raises(ServerSettingsError):
        save_server_settings(root, ServerSettings(auto_stop_enabled=True, auto_stop_minutes=0))


def test_save_requires_existing_folder(tmp_path: Path) -> None:
    with pytest.raises(ServerSettingsError):
        save_server_settings(tmp_path / "missing", ServerSettings())


def test_saved_file_is_valid_json(tmp_path: Path) -> None:
    root = make_root(tmp_path)

    save_server_settings(root, ServerSettings(auto_stop_enabled=True, auto_stop_minutes=20))

    data = json.loads((root / SETTINGS_FILENAME).read_text(encoding="utf-8"))
    assert data == {"auto_stop_enabled": True, "auto_stop_minutes": 20}
