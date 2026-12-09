"""SERVERS_DIR 直下のフォルダを Minecraft サーバーとして検知する。

検知ルール
----------
* `compose.yaml` / `compose.yml` / `docker-compose.yaml` / `docker-compose.yml`
  のいずれかを含むフォルダ → 既存 compose をそのまま利用（Bot は書き換えない）
* compose は無いが `server.jar` / `server.properties` / `eula.txt` / `world` /
  `mods` / `plugins` / `*.jar` のいずれかを含むフォルダ → サーバーとして検知
* 上記いずれにも当てはまらないフォルダも「未初期化」として一覧に出す
  （起動時に compose を自動生成する）

`.` または `_` で始まるフォルダは検知対象外。
フォルダ名はそのままサーバー ID として扱い、`[A-Za-z0-9][A-Za-z0-9_-]{0,63}`
に一致しない名前は「使用不可」として表示のみ行う。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

COMPOSE_FILENAMES: tuple[str, ...] = (
    "compose.yaml",
    "compose.yml",
    "docker-compose.yaml",
    "docker-compose.yml",
)
SERVER_MARKERS: tuple[str, ...] = (
    "server.jar",
    "server.properties",
    "eula.txt",
    "world",
    "mods",
    "plugins",
)
SERVER_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_PROJECT_NAME_PATTERN = re.compile(r"[^a-z0-9_-]+")


@dataclass(frozen=True)
class DetectedServer:
    """検知された 1 サーバー分の情報。"""

    name: str
    path: Path
    compose_file: Path | None
    has_server_files: bool
    valid_name: bool

    @property
    def project_name(self) -> str:
        """docker compose のプロジェクト名（英小文字化）。"""
        name = _PROJECT_NAME_PATTERN.sub("-", self.name.lower()).strip("-")
        if not name or not name[0].isalnum():
            name = f"srv-{name}".rstrip("-")
        return name

    @property
    def can_be_managed(self) -> bool:
        return self.valid_name

    @property
    def needs_scaffold(self) -> bool:
        """compose が無く、自動生成が必要か。"""
        return self.valid_name and self.compose_file is None

    @property
    def state_label(self) -> str:
        if self.compose_file is not None:
            return "compose あり"
        if self.has_server_files:
            return "compose 自動生成（既存ファイル利用）"
        return "compose 自動生成（新規構築）"


def _has_server_files(path: Path) -> bool:
    if any((path / marker).exists() for marker in SERVER_MARKERS):
        return True
    return any(path.glob("*.jar"))


def _find_compose_file(path: Path) -> Path | None:
    for filename in COMPOSE_FILENAMES:
        candidate = path / filename
        if candidate.is_file():
            return candidate
    return None


def discover_servers(servers_dir: Path) -> list[DetectedServer]:
    """サーバーフォルダを列挙する（毎回スキャン。フォルダ追加が即反映される）。"""
    servers_dir = Path(servers_dir)
    if not servers_dir.is_dir():
        return []

    servers: list[DetectedServer] = []
    try:
        entries = sorted(servers_dir.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []

    for entry in entries:
        if not entry.is_dir() or entry.is_symlink():
            continue
        if entry.name.startswith((".", "_")):
            continue
        servers.append(
            DetectedServer(
                name=entry.name,
                path=entry.resolve(),
                compose_file=_find_compose_file(entry),
                has_server_files=_has_server_files(entry),
                valid_name=bool(SERVER_NAME_PATTERN.match(entry.name)),
            )
        )
    return servers


def find_server(servers_dir: Path, name: str) -> DetectedServer | None:
    """フォルダ名の完全一致でのみサーバーを解決する（パス脱出を防ぐ）。"""
    for server in discover_servers(servers_dir):
        if server.name == name:
            return server
    return None
