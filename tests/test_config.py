"""config.py のテスト。"""

from __future__ import annotations

import pytest

from bot.config import REPO_ROOT, ConfigError, Settings


def test_requires_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DISCORD_TOKEN", raising=False)
    with pytest.raises(ConfigError):
        Settings.from_env(env_file=False)


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISCORD_TOKEN", "token")
    for name in (
        "DISCORD_GUILD_ID",
        "ALLOWED_ROLE_IDS",
        "ALLOWED_USER_IDS",
        "RATE_LIMIT_SECONDS",
        "SERVERS_DIR",
        "PORT_RANGE_START",
        "PORT_RANGE_END",
        "START_WAIT_SECONDS",
        "AUTO_STOP_POLL_SECONDS",
        "AUTO_STOP_DEFAULT_MINUTES",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = Settings.from_env(env_file=False)
    assert settings.guild_id is None
    assert settings.allowed_role_ids == frozenset()
    assert settings.allowed_user_ids == frozenset()
    assert settings.has_allowlist is False
    assert settings.rate_limit_seconds == 10.0
    assert settings.port_range == (25565, 25600)
    assert settings.start_wait_seconds == 120.0
    assert settings.auto_stop_poll_seconds == 60.0
    assert settings.auto_stop_default_minutes == 10
    # 相対パスはリポジトリルート基準で解決される
    assert settings.servers_dir == (REPO_ROOT / "Servers").resolve()


def test_parses_values(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("DISCORD_TOKEN", "secret")
    monkeypatch.setenv("DISCORD_GUILD_ID", "123456789")
    monkeypatch.setenv("SERVERS_DIR", str(tmp_path / "servers"))
    monkeypatch.setenv("ALLOWED_ROLE_IDS", "10, 20")
    monkeypatch.setenv("ALLOWED_USER_IDS", "30")
    monkeypatch.setenv("RATE_LIMIT_SECONDS", "5")
    monkeypatch.setenv("PORT_RANGE_START", "30000")
    monkeypatch.setenv("PORT_RANGE_END", "30010")
    monkeypatch.setenv("DEFAULT_MEMORY", "6G")
    monkeypatch.setenv("AUTO_STOP_POLL_SECONDS", "30")
    monkeypatch.setenv("AUTO_STOP_DEFAULT_MINUTES", "15")

    settings = Settings.from_env(env_file=False)
    assert settings.token == "secret"
    assert settings.guild_id == 123456789
    assert settings.servers_dir == (tmp_path / "servers").resolve()
    assert settings.allowed_role_ids == frozenset({10, 20})
    assert settings.allowed_user_ids == frozenset({30})
    assert settings.has_allowlist is True
    assert settings.rate_limit_seconds == 5.0
    assert settings.port_range == (30000, 30010)
    assert settings.default_memory == "6G"
    assert settings.auto_stop_poll_seconds == 30.0
    assert settings.auto_stop_default_minutes == 15


def test_invalid_id_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISCORD_TOKEN", "token")
    monkeypatch.setenv("ALLOWED_ROLE_IDS", "10,abc")
    with pytest.raises(ConfigError):
        Settings.from_env(env_file=False)


def test_invalid_port_range(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISCORD_TOKEN", "token")
    monkeypatch.setenv("PORT_RANGE_START", "30010")
    monkeypatch.setenv("PORT_RANGE_END", "30000")
    with pytest.raises(ConfigError):
        Settings.from_env(env_file=False)


def test_invalid_guild_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISCORD_TOKEN", "token")
    monkeypatch.setenv("DISCORD_GUILD_ID", "not-a-number")
    with pytest.raises(ConfigError):
        Settings.from_env(env_file=False)


def test_invalid_auto_stop_default_minutes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISCORD_TOKEN", "token")
    monkeypatch.setenv("AUTO_STOP_DEFAULT_MINUTES", "0")
    with pytest.raises(ConfigError):
        Settings.from_env(env_file=False)


def test_invalid_auto_stop_poll_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DISCORD_TOKEN", "token")
    monkeypatch.setenv("AUTO_STOP_POLL_SECONDS", "0")
    with pytest.raises(ConfigError):
        Settings.from_env(env_file=False)
