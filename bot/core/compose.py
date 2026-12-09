"""docker compose CLI の薄い非同期ラッパー。

シェルを経由せず引数配列で実行する（コマンドインジェクション防止）。
テストでは `CommandRunner` を差し替えて、docker 無しでも検証できる。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .discovery import DetectedServer

DEFAULT_UP_TIMEOUT = 900.0
DEFAULT_STOP_TIMEOUT = 180.0
DEFAULT_QUERY_TIMEOUT = 60.0
DEFAULT_VERSION_TIMEOUT = 30.0

_KNOWN_SUBCOMMANDS = ("version", "config", "ps", "up", "stop", "start", "logs", "down")


class ComposeError(RuntimeError):
    """docker compose 実行に関するエラー。"""

    def __init__(self, message: str, *, stdout: str = "", stderr: str = "") -> None:
        super().__init__(message)
        self.stdout = stdout
        self.stderr = stderr

    @property
    def detail(self) -> str:
        parts = [part.strip() for part in (self.stderr, self.stdout) if part and part.strip()]
        return "\n".join(parts)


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
            detail = (result.stderr or result.stdout).strip()
            message = f"docker compose {subcommand} が失敗しました（exit {result.returncode}）"
            if detail:
                message = f"{message}: {detail.splitlines()[0]}"
            raise ComposeError(message, stdout=result.stdout, stderr=result.stderr)
        return result

    async def up(self) -> CommandResult:
        return await self._run("up", "-d", "--remove-orphans", timeout=DEFAULT_UP_TIMEOUT)

    async def stop(self) -> CommandResult:
        return await self._run("stop", timeout=DEFAULT_STOP_TIMEOUT)

    async def containers(self) -> list[dict]:
        result = await self._run("ps", "--all", "--format", "json", timeout=DEFAULT_QUERY_TIMEOUT)
        return parse_ps_output(result.stdout)

    async def is_running(self) -> bool:
        return any(is_running_container(container) for container in await self.containers())

    async def published_ports(self) -> set[int]:
        result = await self._run("config", "--format", "json", timeout=DEFAULT_QUERY_TIMEOUT)
        text = (result.stdout or "").strip()
        if not text:
            return set()
        try:
            config = json.loads(text)
        except json.JSONDecodeError:
            return set()
        return parse_published_ports(config)
