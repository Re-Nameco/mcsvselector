"""Minecraft Server List Ping (SLP) による稼働確認。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class PingResult:
    online: bool
    version: str | None = None
    motd: str | None = None
    players_online: int | None = None
    players_max: int | None = None
    latency_ms: float | None = None
    error: str | None = None


class StatusProbe(Protocol):
    async def ping(self, host: str, port: int, timeout: float) -> PingResult: ...


class McStatusProbe:
    """mcstatus を使った SLP 実装。"""

    async def ping(self, host: str, port: int, timeout: float) -> PingResult:
        try:
            from mcstatus import JavaServer
        except ImportError as exc:  # pragma: no cover - 依存不足は環境エラー
            return PingResult(online=False, error=f"mcstatus がインストールされていません: {exc}")

        address = f"{host}:{port}"
        try:
            try:
                server = await asyncio.wait_for(
                    JavaServer.async_lookup(address, timeout=timeout), timeout=timeout + 1.0
                )
            except TypeError:
                # 古い mcstatus では timeout 引数が無い
                server = await asyncio.wait_for(JavaServer.async_lookup(address), timeout=timeout + 1.0)
            try:
                status = await asyncio.wait_for(server.async_status(), timeout=timeout)
            except TypeError:
                status = await asyncio.wait_for(server.async_status(timeout), timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - 接続失敗はそのまま結果として返す
            return PingResult(online=False, error=f"{type(exc).__name__}: {exc}")

        return _to_ping_result(status)


def _to_ping_result(status: object) -> PingResult:
    version_obj = getattr(status, "version", None)
    version = getattr(version_obj, "name", None) if version_obj is not None else None

    motd: str | None = None
    motd_obj = getattr(status, "motd", None)
    if motd_obj is not None:
        to_plain = getattr(motd_obj, "to_plain", None)
        motd = to_plain() if callable(to_plain) else str(motd_obj)

    players = getattr(status, "players", None)
    online = getattr(players, "online", None) if players is not None else None
    maximum = getattr(players, "max", None) if players is not None else None
    latency = getattr(status, "latency", None)
    latency_ms = round(float(latency) * 1000, 1) if isinstance(latency, int | float) else None

    return PingResult(
        online=True,
        version=version,
        motd=motd,
        players_online=online,
        players_max=maximum,
        latency_ms=latency_ms,
    )


async def wait_until_online(
    probe: StatusProbe,
    host: str,
    port: int,
    *,
    timeout: float,
    interval: float = 2.0,
    probe_timeout: float = 3.0,
) -> PingResult:
    """サーバーが応答するまでポーリングする。タイムアウト時は最後の結果を返す。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    last = PingResult(online=False, error="応答を確認できませんでした")
    while True:
        last = await probe.ping(host, port, probe_timeout)
        if last.online:
            return last
        remaining = deadline - loop.time()
        if remaining <= 0:
            return last
        await asyncio.sleep(min(interval, remaining))


def offline_result(error: str) -> PingResult:
    return PingResult(online=False, error=error)
