"""autostop.py（自動停止モニタ）のテスト。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from bot.config import Settings
from bot.core.autostop import AutoStopMonitor
from bot.core.runtime import ServerManager
from bot.core.server_settings import (
    SETTINGS_FILENAME,
    ServerSettings,
    save_server_settings,
)
from bot.core.status import PingResult
from tests.fakes import FakeProbe, FakeRunner, make_detected

RUNNING_PS_WITH_PORTS = json.dumps(
    [
        {
            "State": "running",
            "Status": "Up 1 minute",
            "Publishers": [
                {"URL": "0.0.0.0", "TargetPort": 25565, "PublishedPort": 25565, "Protocol": "tcp"}
            ],
        }
    ]
)
STOPPED_PS = "[]"


class Clock:
    """テスト用の時計（monotonic の代わり）。"""

    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def make_settings(root: Path) -> Settings:
    return Settings(token="token", servers_dir=root, status_timeout_seconds=0.5)


def make_manager(
    root: Path, *, ps: str, probe_results: list[PingResult]
) -> tuple[ServerManager, FakeRunner]:
    runner = FakeRunner(ps_outputs=[ps])
    probe = FakeProbe(probe_results)
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)
    return manager, runner


def empty_ping() -> PingResult:
    return PingResult(online=True, players_online=0, players_max=20)


def test_disabled_server_is_ignored(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, compose=True)
    manager, runner = make_manager(root, ps=RUNNING_PS_WITH_PORTS, probe_results=[empty_ping()])
    clock = Clock()
    monitor = AutoStopMonitor(manager, clock=clock)

    clock.now += 24 * 60 * 60
    assert asyncio.run(monitor.tick()) == []
    assert runner.subcommands() == []


def test_stops_after_threshold_and_resets(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    server = make_detected(root, compose=True)
    save_server_settings(server.path, ServerSettings(auto_stop_enabled=True, auto_stop_minutes=10))
    manager, runner = make_manager(root, ps=RUNNING_PS_WITH_PORTS, probe_results=[empty_ping()])
    clock = Clock()
    monitor = AutoStopMonitor(manager, clock=clock)

    assert asyncio.run(monitor.tick()) == []
    assert monitor.idle_minutes(server.name) == 0.0

    clock.now += 9 * 60
    assert asyncio.run(monitor.tick()) == []
    assert "down" not in runner.subcommands()

    clock.now += 60
    outcomes = asyncio.run(monitor.tick())
    assert [outcome.server_name for outcome in outcomes] == [server.name]
    assert outcomes[0].minutes == 10
    assert outcomes[0].players_online == 0
    assert runner.subcommands().count("down") == 1
    assert monitor.idle_minutes(server.name) is None

    # 停止直後に再度 tick しても、カウントは最初からやり直しになる
    assert asyncio.run(monitor.tick()) == []
    assert runner.subcommands().count("down") == 1


def test_players_present_resets_countdown(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    server = make_detected(root, compose=True)
    save_server_settings(server.path, ServerSettings(auto_stop_enabled=True, auto_stop_minutes=10))
    manager, runner = make_manager(
        root,
        ps=RUNNING_PS_WITH_PORTS,
        probe_results=[
            PingResult(online=True, players_online=1, players_max=20),
            empty_ping(),
        ],
    )
    clock = Clock()
    monitor = AutoStopMonitor(manager, clock=clock)

    asyncio.run(monitor.tick())  # プレイヤー 1 人
    clock.now += 30 * 60
    asyncio.run(monitor.tick())  # 退出を観測 → ここからカウント
    assert monitor.idle_minutes(server.name) == 0.0

    clock.now += 10 * 60 - 1
    assert asyncio.run(monitor.tick()) == []
    assert "down" not in runner.subcommands()

    clock.now += 1
    outcomes = asyncio.run(monitor.tick())
    assert [outcome.server_name for outcome in outcomes] == [server.name]
    assert runner.subcommands().count("down") == 1


def test_offline_server_is_not_stopped(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    server = make_detected(root, compose=True)
    save_server_settings(server.path, ServerSettings(auto_stop_enabled=True))
    manager, runner = make_manager(
        root,
        ps=RUNNING_PS_WITH_PORTS,
        probe_results=[PingResult(online=False, error="connection refused")],
    )
    clock = Clock()
    monitor = AutoStopMonitor(manager, clock=clock)

    asyncio.run(monitor.tick())
    clock.now += 120 * 60
    assert asyncio.run(monitor.tick()) == []
    assert "down" not in runner.subcommands()


def test_unknown_player_count_is_not_stopped(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    server = make_detected(root, compose=True)
    save_server_settings(server.path, ServerSettings(auto_stop_enabled=True))
    manager, runner = make_manager(
        root,
        ps=RUNNING_PS_WITH_PORTS,
        probe_results=[PingResult(online=True, players_online=None)],
    )
    clock = Clock()
    monitor = AutoStopMonitor(manager, clock=clock)

    asyncio.run(monitor.tick())
    clock.now += 120 * 60
    assert asyncio.run(monitor.tick()) == []
    assert "down" not in runner.subcommands()


def test_stopped_container_is_ignored(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    server = make_detected(root, compose=True)
    save_server_settings(server.path, ServerSettings(auto_stop_enabled=True))
    manager, runner = make_manager(root, ps=STOPPED_PS, probe_results=[empty_ping()])
    clock = Clock()
    monitor = AutoStopMonitor(manager, clock=clock)

    asyncio.run(monitor.tick())
    clock.now += 120 * 60
    assert asyncio.run(monitor.tick()) == []
    assert "down" not in runner.subcommands()

def test_broken_settings_file_is_skipped(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    server = make_detected(root, compose=True)
    (server.path / SETTINGS_FILENAME).write_text("{broken", encoding="utf-8")
    runner = FakeRunner(ps_outputs=[RUNNING_PS_WITH_PORTS])
    probe = FakeProbe([empty_ping()])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)
    monitor = AutoStopMonitor(manager, clock=Clock())

    assert asyncio.run(monitor.tick()) == []
    assert probe.calls == []
    assert "down" not in runner.subcommands()


def test_busy_server_is_retried_on_next_tick(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    server = make_detected(root, compose=True)
    save_server_settings(server.path, ServerSettings(auto_stop_enabled=True, auto_stop_minutes=10))
    manager, runner = make_manager(root, ps=RUNNING_PS_WITH_PORTS, probe_results=[empty_ping()])
    clock = Clock()
    monitor = AutoStopMonitor(manager, clock=clock)

    asyncio.run(monitor.tick())
    clock.now += 10 * 60

    async def busy_tick():
        lock = manager.locks.get(server.name)
        async with lock:
            return await monitor.tick()

    assert asyncio.run(busy_tick()) == []
    assert "down" not in runner.subcommands()

    outcomes = asyncio.run(monitor.tick())
    assert [outcome.server_name for outcome in outcomes] == [server.name]


def test_default_minutes_applies_when_file_omits_it(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    server = make_detected(root, compose=True)
    (server.path / SETTINGS_FILENAME).write_text('{"auto_stop_enabled": true}\n', encoding="utf-8")
    manager, runner = make_manager(root, ps=RUNNING_PS_WITH_PORTS, probe_results=[empty_ping()])
    clock = Clock()
    monitor = AutoStopMonitor(manager, default_minutes=5, clock=clock)

    asyncio.run(monitor.tick())
    clock.now += 5 * 60

    outcomes = asyncio.run(monitor.tick())
    assert [outcome.minutes for outcome in outcomes] == [5]
    assert runner.subcommands().count("down") == 1

