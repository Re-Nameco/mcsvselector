"""検知・compose・SLP を組み合わせたサーバー操作。"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from ..config import Settings
from .compose import (
    CommandRunner,
    ComposeClient,
    ComposeError,
    config_uses_host_network,
    is_running_container,
    parse_container_published_ports,
    parse_container_target_ports,
    parse_published_ports,
)
from .discovery import SERVER_NAME_PATTERN, DetectedServer, discover_servers, find_server
from .locks import LockRegistry
from .scaffold import (
    ENV_FILENAME,
    ScaffoldResult,
    ensure_compose,
    read_env_port,
    read_server_properties,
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
    stopped_servers: tuple[str, ...] = ()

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
    declared_port: int | None = None


ProgressCallback = Callable[[str], Awaitable[None]]


def port_is_free(port: int) -> bool:
    """そのポートをホストで bind できるかを確認する。

    Bot が管理していない Minecraft サーバーや他コンテナが同じ PC で動いていても検知できるよう、
    実際に bind を試す（compose の走査だけでは Bot 管理外のポートは分からない）。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("0.0.0.0", port))
        except OSError:
            return False
    return True


def unavailable_host_ports(port_range: tuple[int, int]) -> set[int]:
    """PORT_RANGE のうち、ホスト上で既に使用中のポートを返す。"""
    start, end = port_range
    return {port for port in range(start, end + 1) if not port_is_free(port)}


class ServerManager:
    """Bot から使うサーバー管理の窓口。Discord に依存しない。"""

    def __init__(
        self,
        settings: Settings,
        *,
        runner: CommandRunner | None = None,
        probe: StatusProbe | None = None,
        port_probe: Callable[[tuple[int, int]], set[int]] | None = None,
    ) -> None:
        self.settings = settings
        self.runner = runner
        self.probe: StatusProbe = probe or McStatusProbe()
        self.port_probe = port_probe or unavailable_host_ports
        self.locks = LockRegistry()
        # stop_running=True の起動では他サーバーのロックも取るため、ロック取得順が
        # 交差しないよう切り替え操作を直列化する。
        self._switch_lock = asyncio.Lock()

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
                client = self.client(server)
                ports |= await client.published_ports()
                # シェル環境変数で上書きして起動された場合に備え、稼働中の実ポートも含める
                ports |= await client.running_ports()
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

    async def _published_ports(self, server: DetectedServer) -> set[int]:
        """compose 定義上の公開ポート（取得できなければ空）。"""
        if server.compose_file is None:
            return set()
        try:
            return await self.client(server).published_ports()
        except ComposeError:
            return set()

    async def _require_published_port(
        self, server: DetectedServer, client: ComposeClient
    ) -> None:
        """compose にホスト公開ポートがあることを起動前に確認する。

        既存 compose に `ports` が無いまま `up` すると、コンテナ自体は起動しても
        ホストから接続できない（`docker ps` の PORTS が空になる）。起動後に気付くより、
        対象ファイルと修正例を添えて事前に止める。
        """
        config = await client.compose_config()
        if parse_published_ports(config) or config_uses_host_network(config):
            return

        compose_path = server.compose_file or (server.path / "docker-compose.yml")
        declared = resolve_declared_port(server)
        fallback = declared or self.settings.port_range_start
        container_port = read_server_properties_port(server.path) or 25565
        raise ComposeError(
            f"`{server.name}` の compose に公開ポート（ports）がありません。"
            "このまま起動すると、コンテナは起動してもホストから接続できません。\n"
            f"対象: `{compose_path}`\n"
            "compose の対象サービスに次のような ports を追加してください:\n"
            "```yaml\n"
            "ports:\n"
            f"  - \"${{MC_PORT:-{fallback}}}:{container_port}\"\n"
            "```\n"
            "`network_mode: host` を使う構成なら ports は不要です。"
            f"compose を作り直してよければ `{compose_path.name}` と `.env` を削除し、"
            f"`/mcserver init {server.name}` を実行してください（データは残ります）。"
        )

    async def _expected_host_ports(
        self, server: DetectedServer, *, fallback: int | None
    ) -> set[int]:
        """このサーバーがホスト側で使う（使う予定の）ポート。

        既存 compose は `.env` より compose 定義を優先する。`.env` の `MC_PORT` が
        古い／compose 側でポートが固定されている場合に、実際と違うポートを待つのを防ぐ。
        """
        published = await self._published_ports(server)
        if published:
            return published
        declared = resolve_declared_port(server)
        if declared is not None:
            return {declared}
        return {fallback} if fallback is not None else set()

    async def _running_host_ports(self, server: DetectedServer) -> set[int]:
        """起動中のコンテナがホスト側で実際に使用しているポートを返す。

        停止中のサーバーはホストポートを占有しないため、起動前の重複チェック対象外。
        compose の `Publishers` が取れない場合だけ `.env` / `server.properties` に戻る。
        """
        if server.compose_file is None:
            return set()
        client = self.client(server)
        try:
            containers = await client.containers()
        except ComposeError:
            return set()
        running = [container for container in containers if is_running_container(container)]
        if not running:
            return set()
        ports = parse_container_published_ports(running)
        if ports:
            return ports
        declared = resolve_declared_port(server)
        return {declared} if declared is not None else set()

    async def _find_port_conflict(
        self, server: DetectedServer, ports: set[int]
    ) -> tuple[int, str] | None:
        """指定ポートが起動中の他サーバーの公開ポートと重複していれば (port, 名前) を返す。"""
        if not ports:
            return None
        for other in self.discover():
            if other.name == server.name or not other.valid_name:
                continue
            overlap = ports & await self._running_host_ports(other)
            if overlap:
                return min(overlap), other.name
        return None

    async def _wait_port(
        self,
        containers: list[dict],
        server: DetectedServer,
        *,
        fallback: int,
    ) -> int:
        """起動直後に SLP を送るポートを決める。

        `docker compose ps` に公開ポートが出ていないタイミングでも、compose 定義の
        公開ポートを優先する。`.env` と compose が食い違っている場合に、実際には
        使われない `.env` のポートを待ち続けないようにするため。
        """
        ports = parse_container_published_ports(containers)
        if ports:
            return min(ports)
        expected = await self._expected_host_ports(server, fallback=fallback)
        return min(expected) if expected else fallback

    # ---- 準備 / 生成 ---------------------------------------------------
    async def prepare(self, name: str) -> Preparation:
        """必要ならフォルダと compose を生成し、起動に必要な情報を返す。"""
        server = self.get_or_create(name)
        used_ports: set[int] = set()
        if server.compose_file is None:
            used_ports = await self.collect_used_ports(exclude=name)
            # Bot 管理外（同じ PC で動いている別のサーバー等）が使っているポートも避ける
            used_ports |= self.port_probe(self.settings.port_range)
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

    async def start(
        self,
        name: str,
        *,
        progress: ProgressCallback | None = None,
        stop_running: bool = False,
    ) -> StartOutcome:
        lock = self.locks.get(name)
        if lock.locked():
            raise ServerBusyError(f"{name} は他の操作を実行中です。しばらく待ってから再実行してください。")
        if not stop_running:
            async with lock:
                return await self._start_locked(
                    name, progress=progress, stop_running=False
                )
        async with self._switch_lock:
            if lock.locked():
                raise ServerBusyError(
                    f"{name} は他の操作を実行中です。しばらく待ってから再実行してください。"
                )
            async with lock:
                return await self._start_locked(name, progress=progress, stop_running=True)

    async def _start_locked(
        self,
        name: str,
        *,
        progress: ProgressCallback | None,
        stop_running: bool,
    ) -> StartOutcome:
        preparation = await self.prepare(name)
        if preparation.scaffold.created and progress is not None:
            await progress(f"compose を自動生成しました（ポート {preparation.port}）")

        client = self.client(preparation.server)
        await self._require_published_port(preparation.server, client)

        stopped_servers: tuple[str, ...] = ()
        if stop_running:
            stopped_servers = await self._stop_running_servers(
                preparation.server, progress=progress
            )

        containers = await self._containers(client)
        if any(is_running_container(container) for container in containers):
            port = self._pick_port(containers, fallback=preparation.port)
            ping = await self.probe.ping(
                self.settings.mc_status_host, port, self.settings.status_timeout_seconds
            )
            return StartOutcome(
                server=preparation.server,
                scaffold=preparation.scaffold,
                port=port,
                ping=ping,
                already_running=True,
                stopped_servers=stopped_servers,
            )

        # 2 つのサーバーが同じホストポートを公開していると、2 つめは起動できない。
        # Docker のエラー（port is already allocated）を待つ前に、対象を特定して返す。
        expected_ports = await self._expected_host_ports(
            preparation.server, fallback=preparation.port
        )
        conflict = await self._find_port_conflict(preparation.server, expected_ports)
        if conflict is not None:
            conflict_port, other_name = conflict
            declared = resolve_declared_port(preparation.server)
            env_hint = f"現在の `.env` は MC_PORT={declared} です。" if declared is not None else ""
            stop_hint = (
                ""
                if stop_running
                else "（そのサーバーを停止してよければ `stop_running:true` を指定してください）"
            )
            raise ComposeError(
                f"ポート {conflict_port} は {other_name} が使用するため起動できません。"
                f"{env_hint}`{name}` の compose の公開ポートを別にしてください"
                f"（例: `ports: \"${{MC_PORT:-25565}}:25565\"` にして `.env` の MC_PORT を変更）。"
                f"{stop_hint}"
            )

        if progress is not None:
            await progress("docker compose up を実行しています…")
        await client.up()

        # `.env` と実際の公開ポートが食い違う場合（手動で環境変数を上書きして起動した等）に備え、
        # 稼働中コンテナの実ポートを優先して待つ
        containers = await self._containers(client)
        port = await self._wait_port(
            containers, preparation.server, fallback=preparation.port
        )
        if progress is not None:
            hints = self._port_hints(containers, preparation.server)
            declared = resolve_declared_port(preparation.server)
            if declared is not None and declared != port:
                hints.append(
                    f".env の MC_PORT={declared} と実際の公開ポート {port} が一致しません"
                    "（compose の設定で起動しています）"
                )
            if hints:
                await progress("⚠️ " + " / ".join(hints))
            await progress(f"サーバーの応答を待っています（ポート {port}）…")
        ping = await wait_until_online(
            self.probe,
            self.settings.mc_status_host,
            port,
            timeout=self.settings.start_wait_seconds,
            interval=self.settings.start_poll_interval_seconds,
            probe_timeout=self.settings.status_timeout_seconds,
        )
        return StartOutcome(
            server=preparation.server,
            scaffold=preparation.scaffold,
            port=port,
            ping=ping,
            already_running=False,
            stopped_servers=stopped_servers,
        )

    async def _stop_running_servers(
        self, target: DetectedServer, *, progress: ProgressCallback | None
    ) -> tuple[str, ...]:
        """起動対象以外で稼働中のサーバーをすべて停止し、コンテナを削除する。

        `docker compose up` の前に呼ぶ。停止できなかった場合は、起動対象の
        ポートが空かない可能性があるため、起動を中止して例外を返す。
        """
        stopped: list[str] = []
        for other in self.discover():
            if (
                other.name == target.name
                or not other.valid_name
                or other.compose_file is None
            ):
                continue
            try:
                running = await self.is_running(other.name)
            except ComposeError as exc:
                raise ComposeError(
                    f"{other.name} の状態確認に失敗したため、{target.name} の起動を中止しました: {exc}",
                    stdout=exc.stdout,
                    stderr=exc.stderr,
                ) from exc
            if not running:
                continue
            if progress is not None:
                await progress(f"起動中の {other.name} を停止してコンテナを削除しています…")
            try:
                outcome = await self.stop(other.name)
            except ServerBusyError as exc:
                raise ComposeError(
                    f"{other.name} は他の操作を実行中です。"
                    f"{target.name} の起動を中止しました。しばらく待ってから再実行してください。"
                ) from exc
            except ComposeError as exc:
                raise ComposeError(
                    f"{other.name} の停止に失敗したため、{target.name} の起動を中止しました: {exc}",
                    stdout=exc.stdout,
                    stderr=exc.stderr,
                ) from exc
            if outcome.was_running:
                stopped.append(other.name)
                if progress is not None:
                    await progress(f"起動中の {other.name} を停止してコンテナを削除しました")

        return tuple(stopped)

    async def _containers(self, client: ComposeClient) -> list[dict]:
        """`docker compose ps` の結果（取得できなければ空）。"""
        try:
            return await client.containers()
        except ComposeError:
            return []

    @staticmethod
    def _pick_port(containers: list[dict], *, fallback: int) -> int:
        """稼働中コンテナの実公開ポート（無ければ fallback）。"""
        ports = parse_container_published_ports(containers)
        return min(ports) if ports else fallback

    async def stop(self, name: str) -> StopOutcome:
        """サーバーを停止し、コンテナを削除する（データは保持する）。"""
        lock = self.locks.get(name)
        if lock.locked():
            raise ServerBusyError(f"{name} は他の操作を実行中です。しばらく待ってから再実行してください。")
        async with lock:
            server = self.get(name)
            if server.compose_file is None:
                return StopOutcome(server=server, was_running=False)
            client = self.client(server)
            was_running = await client.is_running()
            # 停止だけでなく削除まで行い、次回起動時に新しいコンテナを作る。
            # `docker compose down` は `-v` を付けない限りデータ用ボリュームを削除しない。
            await client.down()
            return StopOutcome(server=server, was_running=was_running)

    async def status(self, name: str) -> ServerStatus:
        server = self.get(name)
        declared = resolve_declared_port(server)
        compose_running = False
        containers: list[dict] = []
        running_ports: set[int] = set()
        config_ports: set[int] = set()
        if server.compose_file is not None:
            client = self.client(server)
            try:
                containers = await client.containers()
            except ComposeError:
                containers = []
            compose_running = any(is_running_container(container) for container in containers)
            running_ports = parse_container_published_ports(containers)
            if not running_ports:
                # 停止中でも compose 定義上の公開ポートは分かる（.env が古い場合の補完）
                try:
                    config_ports = await client.published_ports()
                except ComposeError:
                    config_ports = set()
        if compose_running and running_ports:
            # 実際に公開されているポートを最優先（`.env` と食い違っていても実態を表示する）
            port: int | None = min(running_ports)
        elif config_ports:
            # 停止中でも compose が実際に公開するポートを優先する（`.env` が古い場合の補完）
            port = min(config_ports)
        elif declared is not None:
            port = declared
        else:
            port = None
        if port is None:
            # 未構築のフォルダで既定ポート（25565）を ping すると、同じ PC の別サーバーを
            # 誤って「このサーバー」として表示してしまうため、SLP は行わない
            ping = PingResult(online=False, error="compose と .env が未生成のため未構築です")
        else:
            ping = await self.probe.ping(
                self.settings.mc_status_host, port, self.settings.status_timeout_seconds
            )
        if not ping.online and compose_running:
            ping = self._annotate_offline_ping(ping, containers, server)
        return ServerStatus(
            server=server,
            port=port,
            compose_running=compose_running,
            ping=ping,
            declared_port=declared,
        )

    @staticmethod
    def _port_hints(containers: list[dict], server: DetectedServer) -> list[str]:
        """公開先ポートと server.properties の食い違いに関するヒント。"""
        properties = read_server_properties(server.path)
        hints: list[str] = []
        server_ip = properties.get("server-ip")
        if server_ip:
            hints.append(
                f"server.properties の server-ip={server_ip} が設定されています（コンテナでは空にしてください）"
            )

        raw_internal = properties.get("server-port", "25565")
        try:
            internal_port: int | None = int(raw_internal)
        except ValueError:
            internal_port = None
            hints.append(f"server.properties の server-port={raw_internal} が数値ではありません")

        targets = parse_container_target_ports(containers)
        if targets and internal_port is not None and internal_port not in targets:
            ports_text = ", ".join(str(port) for port in sorted(targets))
            hints.append(
                f"コンテナ側の公開先 {ports_text} と server.properties の "
                f"server-port={internal_port} が一致していません"
            )
        return hints

    @classmethod
    def _annotate_offline_ping(
        cls, ping: PingResult, containers: list[dict], server: DetectedServer
    ) -> PingResult:
        """応答なしのとき、設定の食い違いらしき原因をエラー文に添える。"""
        hints = cls._port_hints(containers, server)
        if not hints:
            return ping
        detail = ping.error or "応答を確認できませんでした"
        return PingResult(
            online=False,
            version=ping.version,
            motd=ping.motd,
            players_online=ping.players_online,
            players_max=ping.players_max,
            latency_ms=ping.latency_ms,
            error=f"{detail}（{' / '.join(hints)}）",
        )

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
