"""docker compose CLI の薄い非同期ラッパー。

シェルを経由せず引数配列で実行する（コマンドインジェクション防止）。
テストでは `CommandRunner` を差し替えて、docker 無しでも検証できる。
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .discovery import DetectedServer

DEFAULT_UP_TIMEOUT = 900.0
DEFAULT_DOWN_TIMEOUT = 180.0
DEFAULT_QUERY_TIMEOUT = 60.0
DEFAULT_VERSION_TIMEOUT = 30.0

_KNOWN_SUBCOMMANDS = ("version", "config", "ps", "up", "stop", "start", "logs", "down")

# イメージ取得中に docker compose が stderr へ出す進捗行（例: " a1b2c3d4e5f6 Downloading 1.2MB"）
_PROGRESS_PATTERNS = (
    re.compile(r"^\s*[0-9a-f]{12,64}\s"),
    re.compile(r"^\s*#\d+\s"),
)
_PROGRESS_KEYWORDS = (
    "Pulling fs layer",
    "Pull complete",
    "Pulling",
    "Pulled",
    "Waiting",
    "Downloading",
    "Download complete",
    "Verifying Checksum",
    "Extracting",
    "Already exists",
)


def _is_progress_line(line: str) -> bool:
    if any(keyword in line for keyword in _PROGRESS_KEYWORDS):
        return True
    return any(pattern.match(line) for pattern in _PROGRESS_PATTERNS)


def summarize_compose_output(stdout: str, stderr: str, *, max_lines: int = 20) -> str:
    """エラー表示用に compose の出力を要約する。

    `docker compose up` はイメージ取得の進捗を stderr に大量に出すため、そのまま表示すると
    本当のエラーが Discord の文字数上限で切れてしまう。進捗行を除いた末尾を返す。
    """
    text = "\n".join(part.strip() for part in (stderr, stdout) if part and part.strip())
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    meaningful = [line for line in lines if not _is_progress_line(line)]
    selected = meaningful or lines
    return "\n".join(selected[-max_lines:])


class ComposeError(RuntimeError):
    """docker compose 実行に関するエラー。"""

    def __init__(self, message: str, *, stdout: str = "", stderr: str = "") -> None:
        super().__init__(message)
        self.stdout = stdout
        self.stderr = stderr

    @property
    def detail(self) -> str:
        return summarize_compose_output(self.stdout, self.stderr)


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


class CommandRunner(Protocol):
    async def run(
        self, args: Sequence[str], *, cwd: Path | None = None, timeout: float | None = None
    ) -> CommandResult: ...


class SubprocessRunner:
    """`asyncio.create_subprocess_exec` による実装。"""

    async def run(
        self, args: Sequence[str], *, cwd: Path | None = None, timeout: float | None = None
    ) -> CommandResult:
        argv = [str(arg) for arg in args]
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(cwd) if cwd is not None else None,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise ComposeError(f"コマンドが見つかりません: {argv[0]}") from exc
        except OSError as exc:
            raise ComposeError(f"コマンドを実行できません: {argv[0]} ({exc})") from exc

        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            proc.kill()
            with suppress(ProcessLookupError):
                await proc.wait()
            raise ComposeError(f"コマンドがタイムアウトしました（{timeout} 秒）: {' '.join(argv[:3])} ...") from exc

        return CommandResult(
            returncode=proc.returncode or 0,
            stdout=stdout.decode("utf-8", "replace"),
            stderr=stderr.decode("utf-8", "replace"),
        )


def _find_subcommand(args: Sequence[str]) -> str | None:
    for arg in args:
        if arg in _KNOWN_SUBCOMMANDS:
            return arg
    return None


def parse_ps_output(text: str) -> list[dict]:
    """`docker compose ps --format json` の出力を解釈する。

    Compose のバージョンによって「JSON 配列」と「JSON Lines」の両方があり得る。
    """
    text = (text or "").strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, list):
        return [item for item in parsed if isinstance(item, dict)]
    if isinstance(parsed, dict):
        return [parsed]

    containers: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            containers.append(item)
    return containers


def is_running_container(container: dict) -> bool:
    state = str(container.get("State") or container.get("Status") or "").strip().lower()
    return state.startswith("running") or state.startswith("up")


def parse_published_ports(config: dict) -> set[int]:
    """`docker compose config --format json` の出力から公開ポートを集める。"""
    ports: set[int] = set()
    services = config.get("services") if isinstance(config, dict) else None
    if not isinstance(services, dict):
        return ports
    for service in services.values():
        if not isinstance(service, dict):
            continue
        entries = service.get("ports")
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            published = entry.get("published")
            if published in (None, ""):
                continue
            try:
                ports.add(int(published))
            except (TypeError, ValueError):
                continue
    return ports


def config_uses_host_network(config: dict) -> bool:
    """compose 定義のいずれかのサービスがホストネットワークを使っているか。

    `network_mode: host` の場合は `ports` が無くてもホストから直接接続できるため、
    公開ポート必須のチェックから除外する。
    """
    services = config.get("services") if isinstance(config, dict) else None
    if not isinstance(services, dict):
        return False
    for service in services.values():
        if not isinstance(service, dict):
            continue
        if str(service.get("network_mode") or "").strip().lower() == "host":
            return True
    return False


def parse_container_published_ports(containers: list[dict]) -> set[int]:
    """`docker compose ps --format json` の `Publishers` から実際の公開ポートを集める。

    `docker compose config` は `.env` を元に解決するため、シェルの環境変数で上書きして
    起動されたコンテナの実際のポートとは食い違うことがある。稼働中の実ポートはこちらで取る。
    """
    ports: set[int] = set()
    for container in containers:
        publishers = container.get("Publishers")
        if not isinstance(publishers, list):
            continue
        for entry in publishers:
            if not isinstance(entry, dict):
                continue
            published = entry.get("PublishedPort")
            try:
                port = int(published)
            except (TypeError, ValueError):
                continue
            if port > 0:
                ports.add(port)
    return ports


def parse_container_target_ports(containers: list[dict]) -> set[int]:
    """`docker compose ps --format json` の `Publishers` からコンテナ側ポートを集める。"""
    ports: set[int] = set()
    for container in containers:
        publishers = container.get("Publishers")
        if not isinstance(publishers, list):
            continue
        for entry in publishers:
            if not isinstance(entry, dict):
                continue
            target = entry.get("TargetPort")
            try:
                port = int(target)
            except (TypeError, ValueError):
                continue
            if port > 0:
                ports.add(port)
    return ports


async def compose_version(docker_bin: str = "docker", runner: CommandRunner | None = None) -> tuple[bool, str]:
    """docker compose が使えるかを確認する（起動時に警告するだけ）。"""
    runner = runner or SubprocessRunner()
    try:
        result = await runner.run([docker_bin, "compose", "version"], timeout=DEFAULT_VERSION_TIMEOUT)
    except ComposeError as exc:
        return False, str(exc)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip() or f"exit code {result.returncode}"
        return False, detail
    return True, result.stdout.strip()


class ComposeClient:
    """1 サーバーフォルダに対する docker compose 操作。"""

    def __init__(
        self,
        server: DetectedServer,
        *,
        docker_bin: str = "docker",
        runner: CommandRunner | None = None,
    ) -> None:
        self.server = server
        self.docker_bin = docker_bin
        self.runner = runner or SubprocessRunner()

    def base_args(self) -> list[str]:
        args = [self.docker_bin, "compose"]
        if self.server.compose_file is not None:
            args.extend(["-f", str(self.server.compose_file)])
        args.extend(["-p", self.server.project_name, "--project-directory", str(self.server.path)])
        env_file = self.server.path / ".env"
        if env_file.is_file():
            # MC_PORT などの変数展開を確実にするため明示的に渡す
            args.extend(["--env-file", str(env_file)])
        return args

    async def _run(
        self,
        *args: str,
        timeout: float | None = DEFAULT_QUERY_TIMEOUT,
        check: bool = True,
    ) -> CommandResult:
        command = [*self.base_args(), *args]
        result = await self.runner.run(command, cwd=self.server.path, timeout=timeout)
        if check and result.returncode != 0:
            subcommand = _find_subcommand(args) or (args[0] if args else "compose")
            detail = summarize_compose_output(result.stdout, result.stderr)
            message = f"docker compose {subcommand} が失敗しました（exit {result.returncode}）"
            if detail:
                # 最後の行が実際の原因（no space left on device など）になることが多い
                if "port is already allocated" in detail:
                    message = (
                        f"{message} **公開ポートが既に使われています。"
                        "現在起動しているサーバーを停止するか、`.env` の MC_PORT を変更してください"
                    )
                else:
                    message = f"{message}: {detail.splitlines()[-1]}"
            raise ComposeError(message, stdout=result.stdout, stderr=result.stderr)
        return result

    async def up(self) -> CommandResult:
        return await self._run("up", "-d", "--remove-orphans", timeout=DEFAULT_UP_TIMEOUT)

    async def down(self) -> CommandResult:
        """コンテナとネットワークを削除する（データ用ボリュームは削除しない）。"""
        return await self._run("down", "--remove-orphans", timeout=DEFAULT_DOWN_TIMEOUT)

    async def containers(self) -> list[dict]:
        result = await self._run("ps", "--all", "--format", "json", timeout=DEFAULT_QUERY_TIMEOUT)
        return parse_ps_output(result.stdout)

    async def is_running(self) -> bool:
        return any(is_running_container(container) for container in await self.containers())

    async def running_ports(self) -> set[int]:
        """稼働中コンテナの実際の公開ポート（`docker compose ps` の Publishers）。"""
        return parse_container_published_ports(await self.containers())

    async def compose_config(self) -> dict:
        """`docker compose config --format json` の内容を返す。

        JSON を解釈できない場合は「公開ポートが無い」と誤判定しないよう、
        空の設定ではなくエラーとして扱う。
        """
        result = await self._run("config", "--format", "json", timeout=DEFAULT_QUERY_TIMEOUT)
        text = (result.stdout or "").strip()
        if not text:
            return {}
        try:
            config = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ComposeError("docker compose config の JSON を解釈できません") from exc
        return config if isinstance(config, dict) else {}

    async def published_ports(self) -> set[int]:
        return parse_published_ports(await self.compose_config())
