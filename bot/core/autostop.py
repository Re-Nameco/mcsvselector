"""プレイヤーが一定時間いないサーバーを自動停止する。"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from .compose import ComposeError
from .discovery import DetectedServer
from .runtime import ServerBusyError, ServerManager, ServerNotFoundError
from .server_settings import (
    DEFAULT_AUTO_STOP_MINUTES,
    ServerSettingsError,
    load_server_settings,
)


@dataclass(frozen=True)
class AutoStopOutcome:
    """自動停止を実行した結果。"""

    server_name: str
    minutes: int
    players_online: int


class AutoStopMonitor:
    """SLP のプレイヤー数を見て、無人時間が設定値を超えたサーバーを停止する。

    * 設定ファイル（`.mcsettings.json`）で `auto_stop_enabled` が true のサーバーだけが対象
    * SLP が応答しない間は人数が分からないため停止しない（起動中・クラッシュ時に安全）
    * 無人時間は Bot が「プレイヤー 0 人」を観測した時点から数える（Bot 再起動でリセット）
    """

    def __init__(
        self,
        manager: ServerManager,
        *,
        default_minutes: int = DEFAULT_AUTO_STOP_MINUTES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.manager = manager
        self.default_minutes = default_minutes
        self.clock = clock
        self._idle_since: dict[str, float] = {}

    def forget(self, server_name: str) -> None:
        """無人時間の計測をリセットする。"""
        self._idle_since.pop(server_name, None)

    def idle_minutes(self, server_name: str) -> float | None:
        """テスト・表示用: 計測中の無人時間（分）。未計測なら None。"""
        since = self._idle_since.get(server_name)
        if since is None:
            return None
        return max(0.0, (self.clock() - since) / 60.0)

    async def tick(self) -> list[AutoStopOutcome]:
        """1 回分の監視を行い、停止したサーバーを返す。"""
        servers = [server for server in self.manager.discover() if server.valid_name]
        active_names = {server.name for server in servers}
        for name in list(self._idle_since):
            if name not in active_names:
                self.forget(name)

        outcomes: list[AutoStopOutcome] = []
        for server in servers:
            try:
                outcome = await self._check(server)
            except ServerBusyError:
                # start/stop が進行中。無人時間は保持したまま次の機会に再試行する
                continue
            except (ServerSettingsError, ComposeError, ServerNotFoundError):
                # 設定が壊れている / docker が使えない等はそのサーバーだけスキップ
                self.forget(server.name)
                continue
            if outcome is not None:
                outcomes.append(outcome)
        return outcomes

    async def _check(self, server: DetectedServer) -> AutoStopOutcome | None:
        settings = load_server_settings(server.path, default_minutes=self.default_minutes)
        if not settings.auto_stop_enabled:
            self.forget(server.name)
            return None

        status = await self.manager.status(server.name)
        if not status.compose_running:
            self.forget(server.name)
            return None
        if not status.ping.online:
            # 起動中・停止処理中などは人数が分からないため停止しない
            return None

        players = status.ping.players_online
        if players is None:
            self.forget(server.name)
            return None
        if players > 0:
            self.forget(server.name)
            return None

        now = self.clock()
        since = self._idle_since.setdefault(server.name, now)
        threshold = settings.auto_stop_minutes * 60
        if now - since < threshold:
            return None

        outcome = await self.manager.stop(server.name)
        self.forget(server.name)
        if not outcome.was_running:
            return None
        return AutoStopOutcome(
            server_name=server.name,
            minutes=settings.auto_stop_minutes,
            players_online=players,
        )
