"""環境変数（.env）からアプリケーション設定を読み込む。

systemd では `EnvironmentFile` で .env が環境変数として渡される。
開発時（Windows）や pm2 等では python-dotenv が無ければ環境変数のみで動作する。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .core.server_settings import (
    DEFAULT_AUTO_STOP_MINUTES,
    MAX_AUTO_STOP_MINUTES,
    MIN_AUTO_STOP_MINUTES,
)


class ConfigError(RuntimeError):
    """設定が不正なときに送出する。"""


REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SERVERS_DIR = "./Servers"


def _load_dotenv() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:  # python-dotenv 未導入でも環境変数だけで動作する
        return
    env_path = REPO_ROOT / ".env"
    if env_path.is_file():
        load_dotenv(env_path, override=False)


def _get_str(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def _get_int(name: str, default: int) -> int:
    raw = _get_str(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} は整数で指定してください: {raw!r}") from exc


def _get_float(name: str, default: float) -> float:
    raw = _get_str(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} は数値で指定してください: {raw!r}") from exc


def _get_id_set(name: str) -> frozenset[int]:
    raw = (_get_str(name) or "").replace(" ", "")
    ids: set[int] = set()
    for part in raw.split(","):
        if not part:
            continue
        try:
            ids.add(int(part))
        except ValueError as exc:
            raise ConfigError(f"{name} に数値以外の値が含まれています: {part!r}") from exc
    return frozenset(ids)


def _get_port(name: str, default: int) -> int:
    value = _get_int(name, default)
    if not 1 <= value <= 65535:
        raise ConfigError(f"{name} は 1〜65535 の範囲で指定してください: {value}")
    return value


@dataclass(frozen=True)
class Settings:
    """Bot 全体の設定。"""

    token: str
    servers_dir: Path
    guild_id: int | None = None

    allowed_role_ids: frozenset[int] = frozenset()
    allowed_user_ids: frozenset[int] = frozenset()

    rate_limit_seconds: float = 10.0
    status_timeout_seconds: float = 3.0
    start_wait_seconds: float = 120.0
    start_poll_interval_seconds: float = 2.0
    mc_status_host: str = "127.0.0.1"

    # プレイヤー不在時の自動停止（/settings でサーバーごとに有効化する）
    auto_stop_poll_seconds: float = 60.0
    auto_stop_default_minutes: int = DEFAULT_AUTO_STOP_MINUTES

    compose_image: str = "itzg/minecraft-server:latest"
    default_type: str = "PAPER"
    default_version: str = "LATEST"
    default_memory: str = "4G"
    port_range_start: int = 25565
    port_range_end: int = 25600

    docker_bin: str = "docker"
    log_level: str = "INFO"

    @property
    def port_range(self) -> tuple[int, int]:
        return (self.port_range_start, self.port_range_end)

    @property
    def has_allowlist(self) -> bool:
        return bool(self.allowed_role_ids or self.allowed_user_ids)

    @classmethod
    def from_env(cls, *, env_file: bool = True) -> Settings:
        """環境変数から設定を構築する。"""
        if env_file:
            _load_dotenv()

        token = _get_str("DISCORD_TOKEN")
        if not token:
            raise ConfigError(
                "DISCORD_TOKEN が設定されていません。.env（systemd では EnvironmentFile）を確認してください。"
            )

        guild_raw = _get_str("DISCORD_GUILD_ID")
        guild_id: int | None = None
        if guild_raw is not None:
            try:
                guild_id = int(guild_raw)
            except ValueError as exc:
                raise ConfigError(f"DISCORD_GUILD_ID は整数で指定してください: {guild_raw!r}") from exc

        servers_raw = _get_str("SERVERS_DIR") or DEFAULT_SERVERS_DIR
        if servers_raw.startswith("~"):
            servers_raw = os.path.expanduser(servers_raw)
        servers_dir = Path(servers_raw).expanduser()
        servers_dir = servers_dir.resolve() if servers_dir.is_absolute() else (REPO_ROOT / servers_dir).resolve()

        port_start = _get_port("PORT_RANGE_START", 25565)
        port_end = _get_port("PORT_RANGE_END", 25600)
        if port_start > port_end:
            raise ConfigError(
                f"PORT_RANGE_START({port_start}) は PORT_RANGE_END({port_end}) 以下にしてください。"
            )

        settings = cls(
            token=token,
            servers_dir=servers_dir,
            guild_id=guild_id,
            allowed_role_ids=_get_id_set("ALLOWED_ROLE_IDS"),
            allowed_user_ids=_get_id_set("ALLOWED_USER_IDS"),
            rate_limit_seconds=_get_float("RATE_LIMIT_SECONDS", 10.0),
            status_timeout_seconds=_get_float("STATUS_TIMEOUT_SECONDS", 3.0),
            start_wait_seconds=_get_float("START_WAIT_SECONDS", 120.0),
            start_poll_interval_seconds=_get_float("START_POLL_INTERVAL_SECONDS", 2.0),
            mc_status_host=_get_str("MC_STATUS_HOST") or "127.0.0.1",
            auto_stop_poll_seconds=_get_float("AUTO_STOP_POLL_SECONDS", 60.0),
            auto_stop_default_minutes=_get_int("AUTO_STOP_DEFAULT_MINUTES", DEFAULT_AUTO_STOP_MINUTES),
            compose_image=_get_str("COMPOSE_IMAGE") or "itzg/minecraft-server:latest",
            default_type=_get_str("DEFAULT_TYPE") or "PAPER",
            default_version=_get_str("DEFAULT_VERSION") or "LATEST",
            default_memory=_get_str("DEFAULT_MEMORY") or "4G",
            port_range_start=port_start,
            port_range_end=port_end,
            docker_bin=_get_str("DOCKER_BIN") or "docker",
            log_level=(_get_str("LOG_LEVEL") or "INFO").upper(),
        )
        if settings.status_timeout_seconds <= 0:
            raise ConfigError("STATUS_TIMEOUT_SECONDS は正の数値で指定してください。")
        if settings.start_poll_interval_seconds <= 0:
            raise ConfigError("START_POLL_INTERVAL_SECONDS は正の数値で指定してください。")
        if settings.start_wait_seconds <= 0:
            raise ConfigError("START_WAIT_SECONDS は正の数値で指定してください。")
        if settings.auto_stop_poll_seconds <= 0:
            raise ConfigError("AUTO_STOP_POLL_SECONDS は正の数値で指定してください。")
        if not MIN_AUTO_STOP_MINUTES <= settings.auto_stop_default_minutes <= MAX_AUTO_STOP_MINUTES:
            raise ConfigError(
                f"AUTO_STOP_DEFAULT_MINUTES は {MIN_AUTO_STOP_MINUTES}〜{MAX_AUTO_STOP_MINUTES} の範囲で"
                f"指定してください: {settings.auto_stop_default_minutes}"
            )
        return settings
