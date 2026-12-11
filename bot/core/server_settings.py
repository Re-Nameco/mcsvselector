"""サーバーごとの運用設定（`.mcsettings.json`）の読み書き。

compose 自動生成用の `.mcbot.yml` とは用途を分け、起動後の運用設定を保存する。
現時点ではプレイヤー不在時の自動停止のみ。
"""

from __future__ import annotations

import contextlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

SETTINGS_FILENAME = ".mcsettings.json"
DEFAULT_AUTO_STOP_MINUTES = 10
MIN_AUTO_STOP_MINUTES = 1
MAX_AUTO_STOP_MINUTES = 1440


class ServerSettingsError(RuntimeError):
    """設定ファイルの読み書きに失敗したときに送出する。"""


@dataclass(frozen=True)
class ServerSettings:
    """1 サーバー分の運用設定。"""

    auto_stop_enabled: bool = False
    auto_stop_minutes: int = DEFAULT_AUTO_STOP_MINUTES


def validate_auto_stop_minutes(minutes: object) -> int:
    """自動停止までの分数を検証する（bool は不可）。"""
    if isinstance(minutes, bool) or not isinstance(minutes, int):
        raise ServerSettingsError(f"auto_stop_minutes は整数で指定してください: {minutes!r}")
    if not MIN_AUTO_STOP_MINUTES <= minutes <= MAX_AUTO_STOP_MINUTES:
        raise ServerSettingsError(
            f"auto_stop_minutes は {MIN_AUTO_STOP_MINUTES}〜{MAX_AUTO_STOP_MINUTES} の範囲で指定してください: {minutes}"
        )
    return minutes


def settings_path(root: Path) -> Path:
    """サーバーフォルダ内の設定ファイルパス。"""
    return Path(root) / SETTINGS_FILENAME


def load_server_settings(
    root: Path, *, default_minutes: int = DEFAULT_AUTO_STOP_MINUTES
) -> ServerSettings:
    """設定ファイルを読む。無い場合は既定値（自動停止は無効）。"""
    fallback = validate_auto_stop_minutes(default_minutes)
    path = settings_path(root)
    if not path.is_file():
        return ServerSettings(auto_stop_minutes=fallback)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ServerSettingsError(f"{SETTINGS_FILENAME} を読み込めません: {exc}") from exc
    if not raw.strip():
        return ServerSettings(auto_stop_minutes=fallback)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ServerSettingsError(f"{SETTINGS_FILENAME} が JSON として壊れています: {exc}") from exc
    if data is None:
        return ServerSettings(auto_stop_minutes=fallback)
    if not isinstance(data, dict):
        raise ServerSettingsError(f"{SETTINGS_FILENAME} は JSON オブジェクトで記述してください。")

    enabled = data.get("auto_stop_enabled", False)
    if not isinstance(enabled, bool):
        raise ServerSettingsError(
            f"{SETTINGS_FILENAME} の auto_stop_enabled は true/false で指定してください: {enabled!r}"
        )
    minutes = validate_auto_stop_minutes(data.get("auto_stop_minutes", fallback))
    return ServerSettings(auto_stop_enabled=enabled, auto_stop_minutes=minutes)


def save_server_settings(root: Path, settings: ServerSettings) -> Path:
    """設定ファイルを書く（一時ファイル経由で置き換える）。"""
    minutes = validate_auto_stop_minutes(settings.auto_stop_minutes)
    root = Path(root)
    if not root.is_dir():
        raise ServerSettingsError(f"サーバーフォルダが見つかりません: {root}")
    path = settings_path(root)
    payload = {
        "auto_stop_enabled": bool(settings.auto_stop_enabled),
        "auto_stop_minutes": minutes,
    }
    content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp_path = root / f"{SETTINGS_FILENAME}.{os.getpid()}.tmp"
    try:
        with tmp_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(tmp_path, path)
    except OSError as exc:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise ServerSettingsError(f"{SETTINGS_FILENAME} を書き込めません: {exc}") from exc
    return path
