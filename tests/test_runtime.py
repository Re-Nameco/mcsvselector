"""runtime.py（ServerManager）のテスト。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from bot.config import Settings
from bot.core.compose import ComposeError
from bot.core.runtime import ServerBusyError, ServerManager, ServerNotFoundError
from bot.core.scaffold import ENV_FILENAME, OVERRIDE_FILENAME
from bot.core.status import PingResult
from tests.fakes import FakeProbe, FakeRunner, make_detected

RUNNING_PS = '[{"State": "running", "Status": "Up 1 minute"}]'


class BrokenRunner:
    """docker 自体が使えない状況を再現する。"""

    async def run(self, args, *, cwd=None, timeout=None):
        raise ComposeError("コマンドが見つかりません: docker")


def make_settings(root: Path, **overrides) -> Settings:
    values = {
        "token": "token",
        "servers_dir": root,
        "start_wait_seconds": 1.0,
        "start_poll_interval_seconds": 0.0,
        "status_timeout_seconds": 0.5,
    }
    values.update(overrides)
    return Settings(**values)


def test_start_fresh_server_scaffolds_and_waits(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    runner = FakeRunner(ps_outputs=["[]"])
    probe = FakeProbe([PingResult(online=True, version="1.21.4", players_online=0, players_max=20)])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)

    progress: list[str] = []

    async def on_progress(message: str) -> None:
        progress.append(message)

    outcome = asyncio.run(manager.start("Aserver", progress=on_progress))

    assert outcome.ready is True
    assert outcome.already_running is False
    assert outcome.scaffold.created is True
    assert outcome.port == 25565
    assert (root / "Aserver" / "docker-compose.yml").is_file()
    assert "up" in runner.subcommands()
    assert any("compose" in message for message in progress)
    assert probe.calls[-1][1] == 25565


def test_start_already_running_does_not_call_up(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    runner = FakeRunner(ps_outputs=[RUNNING_PS])
    probe = FakeProbe([PingResult(online=True)])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)

    outcome = asyncio.run(manager.start("Aserver"))

    assert outcome.already_running is True
    assert "up" not in runner.subcommands()


def test_start_unknown_server_creates_folder(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    runner = FakeRunner(ps_outputs=["[]"])
    probe = FakeProbe([PingResult(online=False, error="offline")])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)

    outcome = asyncio.run(manager.start("NewServer"))

    assert (root / "NewServer").is_dir()
    assert outcome.scaffold.created is True
    assert outcome.ready is False


def test_stop_unknown_server_raises(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    manager = ServerManager(make_settings(root), runner=FakeRunner(), probe=FakeProbe())
    with pytest.raises(ServerNotFoundError):
        asyncio.run(manager.stop("Missing"))


def test_start_rejects_invalid_name(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    manager = ServerManager(make_settings(root), runner=FakeRunner(), probe=FakeProbe())
    with pytest.raises(ServerNotFoundError):
        asyncio.run(manager.start("bad name"))


def test_start_rejects_path_traversal_name(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    manager = ServerManager(make_settings(root), runner=FakeRunner(), probe=FakeProbe())
    with pytest.raises(ServerNotFoundError):
        asyncio.run(manager.start("../etc"))


def test_start_is_exclusive_per_server(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    manager = ServerManager(make_settings(root), runner=FakeRunner(), probe=FakeProbe())

    async def scenario() -> None:
        lock = manager.locks.get("Aserver")
        async with lock:
            with pytest.raises(ServerBusyError):
                await manager.start("Aserver")

    asyncio.run(scenario())


def test_stop_returns_not_running_when_compose_absent(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    (root / "Aserver").mkdir()
    manager = ServerManager(make_settings(root), runner=FakeRunner(), probe=FakeProbe())

    outcome = asyncio.run(manager.stop("Aserver"))
    assert outcome.was_running is False


def test_stop_running_server_calls_compose_stop(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    runner = FakeRunner(ps_outputs=[RUNNING_PS])
    manager = ServerManager(make_settings(root), runner=runner, probe=FakeProbe())

    outcome = asyncio.run(manager.stop("Aserver"))

    assert outcome.was_running is True
    assert "stop" in runner.subcommands()


def test_is_running_propagates_docker_errors(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    manager = ServerManager(make_settings(root), runner=BrokenRunner(), probe=FakeProbe())

    with pytest.raises(ComposeError):
        asyncio.run(manager.is_running("Aserver"))


def test_stop_when_already_stopped_does_not_call_stop(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    runner = FakeRunner(ps_outputs=["[]"])
    manager = ServerManager(make_settings(root), runner=runner, probe=FakeProbe())

    outcome = asyncio.run(manager.stop("Aserver"))

    assert outcome.was_running is False
    assert "stop" not in runner.subcommands()


def test_init_only_generates_compose(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    runner = FakeRunner()
    manager = ServerManager(make_settings(root), runner=runner, probe=FakeProbe())

    scaffold = asyncio.run(manager.init("Aserver"))

    assert scaffold.created is True
    assert "up" not in runner.subcommands()
    assert (root / "Aserver" / "docker-compose.yml").is_file()


def test_status_uses_compose_and_slp(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    config = {"services": {"minecraft": {"ports": [{"published": "25560", "target": 25565}]}}}
    runner = FakeRunner(ps_outputs=[RUNNING_PS], config_output=json.dumps(config))
    probe = FakeProbe([PingResult(online=True, players_online=2, players_max=10)])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)

    status = asyncio.run(manager.status("Aserver"))

    assert status.port == 25560
    assert status.compose_running is True
    assert status.ping.online is True
    assert probe.calls[-1] == ("127.0.0.1", 25560, 0.5)


def test_status_all_returns_each_server(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    make_detected(root, "Bserver", compose=False)
    probe = FakeProbe([PingResult(online=False, error="offline")])
    manager = ServerManager(make_settings(root), runner=FakeRunner(), probe=probe)

    statuses = asyncio.run(manager.status_all())

    assert {status.server.name for status in statuses} == {"Aserver", "Bserver"}
    assert all(status.ping.online is False for status in statuses)


def test_port_allocation_skips_other_servers(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    existing = root / "Aserver"
    existing.mkdir()
    (existing / ENV_FILENAME).write_text("MC_PORT=25565\n", encoding="utf-8")
    (root / "Bserver").mkdir()

    manager = ServerManager(make_settings(root), runner=FakeRunner(config_output="{}"), probe=FakeProbe())
    preparation = asyncio.run(manager.prepare("Bserver"))

    assert preparation.port == 25566
    assert preparation.scaffold.created is True


def test_override_port_is_respected(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    path = root / "Aserver"
    path.mkdir()
    (path / OVERRIDE_FILENAME).write_text("port: 25999\n", encoding="utf-8")

    manager = ServerManager(make_settings(root), runner=FakeRunner(), probe=FakeProbe())
    preparation = asyncio.run(manager.prepare("Aserver"))

    assert preparation.port == 25999
