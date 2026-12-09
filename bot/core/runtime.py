"""検知・compose・SLP を組み合わせたサーバー操作。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from ..config import Settings
from .compose import CommandRunner, ComposeClient, ComposeError
from .discovery import SERVER_NAME_PATTERN, DetectedServer, discover_servers, find_server
from .locks import LockRegistry
from .scaffold import (
    ENV_FILENAME,
    ScaffoldResult,
    ensure_compose,
    read_env_port,
    read_server_properties_port,
    resolve_declared_port,
)
from .status import McStatusProbe, PingResult, StatusProbe, wait_until_online


class ServerNotFoundError(RuntimeError):
    """存在しないサーバー名、または使用できないフォルダ名。"""


class ServerBusyError(RuntimeError):
    """同じサーバーに対して別の操作が進行中。"""


@dataclass(frozen=True)
class Preparation:
    """起動前の準備結果。"""

    server: DetectedServer
    scaffold: ScaffoldResult
    port: int


@dataclass(frozen=True)
class StartOutcome:
    server: DetectedServer
    scaffold: ScaffoldResult
    port: int
    ping: PingResult
    already_running: bool = False

    @property
    def ready(self) -> bool:
        return self.ping.online


@dataclass(frozen=True)
class StopOutcome:
    server: DetectedServer
    was_running: bool


@dataclass(frozen=True)
class ServerStatus:
    server: DetectedServer
    port: int | None
    compose_running: bool
    ping: PingResult


ProgressCallback = Callable[[str], Awaitable[None]]


class ServerManager:
    """Bot から使うサーバー管理の窓口。Discord に依存しない。"""

    def __init__(
        self,
        settings: Settings,
        *,
        runner: CommandRunner | None = None,
        probe: StatusProbe | None = None,
    ) -> None:
        self.settings = settings
        self.runner = runner
        self.probe: StatusProbe = probe or McStatusProbe()
        self.locks = LockRegistry()

    # ---- 検知 ----------------------------------------------------------
    def discover(self) -> list[DetectedServer]:
        return discover_servers(self.settings.servers_dir)

    def get(self, name: str) -> DetectedServer:
        server = find_server(self.settings.servers_dir, name)
        if server is None:
            raise ServerNotFoundError(f"サーバーが見つかりません: {name}")
        if not server.valid_name:
            raise ServerNotFoundError(f"フォルダ名が不正なため操作できません: {name}")
        return server

    def get_or_create(self, name: str) -> DetectedServer:
        """起動・init 用。フォルダが無ければ新規作成する（名前は厳格に検証）。"""
        server = find_server(self.settings.servers_dir, name)
        if server is not None:
            if not server.valid_name:
                raise ServerNotFoundError(f"フォルダ名が不正なため操作できません: {name}")
            return server
        if not SERVER_NAME_PATTERN.match(name):
            raise ServerNotFoundError(
                f"サーバー名として使用できません: {name!r}"
                "（英数字で始まり、英数字・ハイフン・アンダースコアのみ 1〜64 文字）"
            )
        try:
            self.settings.servers_dir.mkdir(parents=True, exist_ok=True)
            (self.settings.servers_dir / name).mkdir(exist_ok=True)
        except PermissionError as exc:
            raise ServerNotFoundError(
                f"サーバーフォルダを作成できません: {name} ({exc})"
                f"／ {self.settings.servers_dir} の所有者・権限を確認してください"
            ) from exc
        except OSError as exc:
            raise ServerNotFoundError(f"サーバーフォルダを作成できません: {name} ({exc})") from exc
        server = find_server(self.settings.servers_dir, name)
        if server is None:
            raise ServerNotFoundError(f"サーバーが見つかりません: {name}")
        return server

    def client(self, server: DetectedServer) -> ComposeClient:
        return ComposeClient(server, docker_bin=self.settings.docker_bin, runner=self.runner)

    # ---- ポート --------------------------------------------------------
    async def collect_used_ports(self, *, exclude: str | None = None) -> set[int]:
        """他サーバーが使っている公開ポートを集める（失敗は無視）。"""
        ports: set[int] = set()
        for server in self.discover():
            if exclude is not None and server.name == exclude:
                continue
            declared = read_env_port(server.path / ENV_FILENAME) or read_server_properties_port(server.path)
            if declared:
                ports.add(declared)
            if server.compose_file is None:
                continue
            try:
                ports |= await self.client(server).published_ports()
            except ComposeError:
                continue
        return ports

    async def resolve_port(self, server: DetectedServer, scaffold: ScaffoldResult | None = None) -> int:
        """公開ポートを解決する（.env → server.properties → compose config → 既定値）。"""
        if scaffold is not None and scaffold.port:
            return scaffold.port
        declared = resolve_declared_port(server)
        if declared:
            return declared
        if server.compose_file is not None:
            try:
                published = await self.client(server).published_ports()
            except ComposeError:
                published = set()
            if published:
                return min(published)
        return self.settings.port_range_start

    # ---- 準備 / 生成 ---------------------------------------------------
    async def prepare(self, name: str) -> Preparation:
        """必要ならフォルダと compose を生成し、起動に必要な情報を返す。"""
        server = self.get_or_create(name)
        used_ports: set[int] = set()
        if server.compose_file is None:
            used_ports = await self.collect_used_ports(exclude=name)
        scaffold = ensure_compose(server, settings=self.settings, used_ports=used_ports)
        # 生成後は compose_file が変わるため再検知する
        server = self.get(name)
        port = await self.resolve_port(server, scaffold)
        return Preparation(server=server, scaffold=scaffold, port=port)

    async def init(self, name: str) -> ScaffoldResult:
        """compose を生成するだけ（起動しない）。"""
        lock = self.locks.get(name)
        if lock.locked():
            raise ServerBusyError(f"{name} は他の操作を実行中です。しばらく待ってから再実行してください。")
        async with lock:
            preparation = await self.prepare(name)
            return preparation.scaffold

    # ---- 起動 / 停止 / 状態 --------------------------------------------
    async def is_running(self, name: str) -> bool:
        server = self.get(name)
        if server.compose_file is None:
            return False
        return await self.client(server).is_running()

    async def start(self, name: str, *, progress: ProgressCallback | None = None) -> StartOutcome:
        lock = self.locks.get(name)
        if lock.locked():
            raise ServerBusyError(f"{name} は他の操作を実行中です。しばらく待ってから再実行してください。")
        async with lock:
            return await self._start_locked(name, progress=progress)

    async def _start_locked(self, name: str, *, progress: ProgressCallback | None) -> StartOutcome:
        preparation = await self.prepare(name)
        if preparation.scaffold.created and progress is not None:
            await progress(f"compose を自動生成しました（ポート {preparation.port}）")

        client = self.client(preparation.server)
        if await client.is_running():
            ping = await self.probe.ping(
                self.settings.mc_status_host, preparation.port, self.settings.status_timeout_seconds
            )
            return StartOutcome(
                server=preparation.server,
                scaffold=preparation.scaffold,
                port=preparation.port,
                ping=ping,
                already_running=True,
            )

        if progress is not None:
            await progress("docker compose up を実行しています…")
        await client.up()

        if progress is not None:
            await progress(f"サーバーの応答を待っています（ポート {preparation.port}）…")
        ping = await wait_until_online(
            self.probe,
            self.settings.mc_status_host,
            preparation.port,
            timeout=self.settings.start_wait_seconds,
            interval=self.settings.start_poll_interval_seconds,
            probe_timeout=self.settings.status_timeout_seconds,
        )
        return StartOutcome(
            server=preparation.server,
            scaffold=preparation.scaffold,
            port=preparation.port,
            ping=ping,
            already_running=False,
        )

    async def stop(self, name: str) -> StopOutcome:
        lock = self.locks.get(name)
        if lock.locked():
            raise ServerBusyError(f"{name} は他の操作を実行中です。しばらく待ってから再実行してください。")
        async with lock:
            server = self.get(name)
            if server.compose_file is None:
                return StopOutcome(server=server, was_running=False)
            client = self.client(server)
            if not await client.is_running():
                return StopOutcome(server=server, was_running=False)
            await client.stop()
            return StopOutcome(server=server, was_running=True)

    async def status(self, name: str) -> ServerStatus:
        server = self.get(name)
        port: int | None = await self.resolve_port(server)
        compose_running = False
        if server.compose_file is not None:
            try:
                compose_running = await self.client(server).is_running()
            except ComposeError:
                compose_running = False
        ping = await self.probe.ping(
            self.settings.mc_status_host, port, self.settings.status_timeout_seconds
        )
        return ServerStatus(server=server, port=port, compose_running=compose_running, ping=ping)

    async def status_all(self) -> list[ServerStatus]:
        servers = [server for server in self.discover() if server.valid_name]
        if not servers:
            return []
        results = await asyncio.gather(
            *(self.status(server.name) for server in servers), return_exceptions=True
        )
        statuses: list[ServerStatus] = []
        for result in results:
            if isinstance(result, ServerStatus):
                statuses.append(result)
        return statuses
