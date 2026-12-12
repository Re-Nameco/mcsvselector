"""runtime.py（ServerManager）のテスト。"""

from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path

import pytest

from bot.config import Settings
from bot.core.compose import CommandResult, ComposeError
from bot.core.runtime import (
    ServerBusyError,
    ServerManager,
    ServerNotFoundError,
    unavailable_host_ports,
)
from bot.core.scaffold import ENV_FILENAME, OVERRIDE_FILENAME
from bot.core.status import PingResult
from tests.fakes import FakeProbe, FakeRunner, make_detected

RUNNING_PS = '[{"State": "running", "Status": "Up 1 minute"}]'
RUNNING_PS_WITH_PORTS = json.dumps(
    [
        {
            "State": "running",
            "Status": "Up 1 minute",
            "Publishers": [
                {"URL": "0.0.0.0", "TargetPort": 25565, "PublishedPort": 20099, "Protocol": "tcp"}
            ],
        }
    ]
)


RUNNING_PS_TARGET_20099 = json.dumps(
    [
        {
            "State": "running",
            "Status": "Up 1 minute",
            "Publishers": [
                {"URL": "0.0.0.0", "TargetPort": 20099, "PublishedPort": 20099, "Protocol": "tcp"}
            ],
        }
    ]
)


def no_host_ports(_port_range: tuple[int, int]) -> set[int]:
    """ホストのポート走査を行わない（テストを実行環境に依存させない）。"""
    return set()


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
    manager = ServerManager(
        make_settings(root), runner=runner, probe=probe, port_probe=no_host_ports
    )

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


def test_start_rejects_compose_without_published_ports(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    runner = FakeRunner(ps_outputs=["[]"], config_output="{}")
    probe = FakeProbe([PingResult(online=True)])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)

    with pytest.raises(ComposeError) as excinfo:
        asyncio.run(manager.start("Aserver"))

    message = str(excinfo.value)
    assert "公開ポート" in message
    assert "docker-compose.yml" in message
    assert "MC_PORT" in message
    # 接続できないコンテナを起動しない（up を実行しない）
    assert "up" not in runner.subcommands()
    assert probe.calls == []


def test_start_allows_compose_using_host_network(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    config = {"services": {"minecraft": {"network_mode": "host"}}}
    runner = FakeRunner(ps_outputs=["[]"], config_output=json.dumps(config))
    probe = FakeProbe([PingResult(online=True)])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)

    outcome = asyncio.run(manager.start("Aserver"))

    assert outcome.already_running is False
    assert "up" in runner.subcommands()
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


def test_start_stop_running_stops_other_running_server(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    make_detected(root, "Bserver", compose=True)
    config = {"services": {"minecraft": {"ports": [{"published": "25566", "target": 25565}]}}}
    # stop(A): 稼働確認 → stop() 内の再確認 → 停止後の競合確認
    runner = FakeRunner(
        ps_outputs=[RUNNING_PS, RUNNING_PS, "[]"],
        config_output=json.dumps(config),
    )
    probe = FakeProbe([PingResult(online=True)])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)
    progress: list[str] = []

    async def on_progress(message: str) -> None:
        progress.append(message)

    outcome = asyncio.run(
        manager.start("Bserver", stop_running=True, progress=on_progress)
    )

    assert outcome.stopped_servers == ("Aserver",)
    assert outcome.already_running is False
    assert outcome.port == 25566
    assert "down" in runner.subcommands()
    assert "up" in runner.subcommands()
    assert any("Aserver" in message and "停止" in message for message in progress)


def test_start_without_stop_running_keeps_other_running_server(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    make_detected(root, "Bserver", compose=True)
    config = {"services": {"minecraft": {"ports": [{"published": "25566", "target": 25565}]}}}
    # B 自身の ps → 競合確認で Aserver の ps → up 後の ps
    runner = FakeRunner(
        ps_outputs=["[]", RUNNING_PS_WITH_PORTS, "[]"],
        config_output=json.dumps(config),
    )
    probe = FakeProbe([PingResult(online=True)])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)

    outcome = asyncio.run(manager.start("Bserver"))

    assert outcome.stopped_servers == ()
    assert outcome.port == 25566
    assert "down" not in runner.subcommands()
    assert "up" in runner.subcommands()
    assert probe.calls[-1][1] == 25566


def test_start_stop_running_stops_others_when_target_already_running(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    make_detected(root, "Bserver", compose=True)
    runner = FakeRunner(
        ps_outputs=[RUNNING_PS, RUNNING_PS, RUNNING_PS_WITH_PORTS]
    )
    probe = FakeProbe([PingResult(online=True)])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)

    outcome = asyncio.run(manager.start("Bserver", stop_running=True))

    assert outcome.already_running is True
    assert outcome.stopped_servers == ("Aserver",)
    assert outcome.port == 20099
    assert "down" in runner.subcommands()
    assert "up" not in runner.subcommands()


def test_start_stop_running_aborts_when_stop_fails(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    make_detected(root, "Bserver", compose=True)
    runner = FakeRunner(
        ps_outputs=[RUNNING_PS],
        down_result=CommandResult(1, "", "down failed"),
    )
    manager = ServerManager(make_settings(root), runner=runner, probe=FakeProbe())

    with pytest.raises(ComposeError) as excinfo:
        asyncio.run(manager.start("Bserver", stop_running=True))

    message = str(excinfo.value)
    assert "Aserver" in message
    assert "起動を中止" in message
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


def test_stop_running_server_calls_compose_down(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    runner = FakeRunner(ps_outputs=[RUNNING_PS])
    manager = ServerManager(make_settings(root), runner=runner, probe=FakeProbe())

    outcome = asyncio.run(manager.stop("Aserver"))

    assert outcome.was_running is True
    assert "down" in runner.subcommands()
    assert "stop" not in runner.subcommands()


def test_is_running_propagates_docker_errors(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    manager = ServerManager(make_settings(root), runner=BrokenRunner(), probe=FakeProbe())

    with pytest.raises(ComposeError):
        asyncio.run(manager.is_running("Aserver"))


def test_stop_when_already_stopped_still_removes_container(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    runner = FakeRunner(ps_outputs=["[]"])
    manager = ServerManager(make_settings(root), runner=runner, probe=FakeProbe())

    outcome = asyncio.run(manager.stop("Aserver"))

    assert outcome.was_running is False
    # 停止済みでも、残っているコンテナを削除する
    assert "down" in runner.subcommands()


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


def test_status_prefers_actual_running_port(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    server = make_detected(root, "Aserver", compose=True)
    (server.path / ENV_FILENAME).write_text("MC_PORT=25565\n", encoding="utf-8")
    config = {"services": {"minecraft": {"ports": [{"published": "25565", "target": 25565}]}}}
    runner = FakeRunner(ps_outputs=[RUNNING_PS_WITH_PORTS], config_output=json.dumps(config))
    probe = FakeProbe([PingResult(online=True, players_online=4, players_max=20)])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)

    status = asyncio.run(manager.status("Aserver"))

    # `.env` が古くても、稼働中コンテナの実ポートを表示・SLP する
    assert status.port == 20099
    assert status.declared_port == 25565
    assert status.compose_running is True
    assert probe.calls[-1] == ("127.0.0.1", 20099, 0.5)


def test_status_stopped_prefers_compose_port_over_stale_env(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    server = make_detected(root, "Aserver", compose=True)
    (server.path / ENV_FILENAME).write_text("MC_PORT=25566\n", encoding="utf-8")
    config = {"services": {"minecraft": {"ports": [{"published": "20099", "target": 25565}]}}}
    runner = FakeRunner(ps_outputs=["[]"], config_output=json.dumps(config))
    probe = FakeProbe([PingResult(online=True)])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)

    status = asyncio.run(manager.status("Aserver"))

    assert status.port == 20099
    assert status.declared_port == 25566
    assert probe.calls[-1][1] == 20099


def test_status_offline_mentions_container_port_mismatch(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    server = make_detected(root, "Aserver", compose=True)
    (server.path / ENV_FILENAME).write_text("MC_PORT=20099\n", encoding="utf-8")
    (server.path / "server.properties").write_text("server-port=25570\n", encoding="utf-8")
    runner = FakeRunner(ps_outputs=[RUNNING_PS_WITH_PORTS])
    probe = FakeProbe([PingResult(online=False, error="BrokenPipeError: [Errno 32] Broken pipe")])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)

    status = asyncio.run(manager.status("Aserver"))

    assert status.port == 20099
    assert status.ping.online is False
    error = status.ping.error or ""
    assert "BrokenPipeError" in error
    assert "server-port=25570" in error


def test_status_offline_mentions_server_ip(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    server = make_detected(root, "Aserver", compose=True)
    (server.path / ENV_FILENAME).write_text("MC_PORT=20099\n", encoding="utf-8")
    (server.path / "server.properties").write_text(
        "server-port=25565\nserver-ip=127.0.0.1\n", encoding="utf-8"
    )
    runner = FakeRunner(ps_outputs=[RUNNING_PS_WITH_PORTS])
    probe = FakeProbe([PingResult(online=False, error="BrokenPipeError: [Errno 32] Broken pipe")])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)

    status = asyncio.run(manager.status("Aserver"))

    assert "server-ip=127.0.0.1" in (status.ping.error or "")


def test_status_offline_error_unchanged_when_settings_match(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    server = make_detected(root, "Aserver", compose=True)
    (server.path / ENV_FILENAME).write_text("MC_PORT=20099\n", encoding="utf-8")
    (server.path / "server.properties").write_text("server-port=25565\n", encoding="utf-8")
    runner = FakeRunner(ps_outputs=[RUNNING_PS_WITH_PORTS])
    probe = FakeProbe([PingResult(online=False, error="TimeoutError: timed out")])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)

    status = asyncio.run(manager.status("Aserver"))

    assert status.ping.error == "TimeoutError: timed out"


def test_start_already_running_uses_actual_port(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    server = make_detected(root, "Aserver", compose=True)
    (server.path / ENV_FILENAME).write_text("MC_PORT=25565\n", encoding="utf-8")
    runner = FakeRunner(ps_outputs=[RUNNING_PS_WITH_PORTS])
    probe = FakeProbe([PingResult(online=True)])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)

    outcome = asyncio.run(manager.start("Aserver"))

    assert outcome.already_running is True
    assert outcome.port == 20099
    assert "up" not in runner.subcommands()
    assert probe.calls[-1][1] == 20099


def test_start_waits_on_actual_running_port(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    (root / "Aserver").mkdir()
    runner = FakeRunner(ps_outputs=["[]", RUNNING_PS_WITH_PORTS])
    probe = FakeProbe([PingResult(online=True)])
    manager = ServerManager(
        make_settings(root), runner=runner, probe=probe, port_probe=no_host_ports
    )

    outcome = asyncio.run(manager.start("Aserver"))

    assert outcome.already_running is False
    assert outcome.port == 20099
    assert probe.calls[-1][1] == 20099


def test_start_warns_when_container_target_differs_from_properties(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    (root / "Aserver").mkdir()
    runner = FakeRunner(ps_outputs=["[]", RUNNING_PS_TARGET_20099])
    probe = FakeProbe([PingResult(online=True)])
    manager = ServerManager(
        make_settings(root), runner=runner, probe=probe, port_probe=no_host_ports
    )
    progress: list[str] = []

    async def on_progress(message: str) -> None:
        progress.append(message)

    outcome = asyncio.run(manager.start("Aserver", progress=on_progress))

    assert outcome.port == 20099
    warnings = [message for message in progress if message.startswith("⚠️")]
    assert len(warnings) == 1
    assert "20099" in warnings[0]
    assert "server-port=25565" in warnings[0]


def test_start_waits_on_compose_port_when_env_is_stale(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    server = make_detected(root, "Aserver", compose=True)
    (server.path / ENV_FILENAME).write_text("MC_PORT=25566\n", encoding="utf-8")
    config = {"services": {"minecraft": {"ports": [{"published": "20099", "target": 25565}]}}}
    runner = FakeRunner(ps_outputs=["[]"], config_output=json.dumps(config))
    probe = FakeProbe([PingResult(online=True)])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)

    progress: list[str] = []

    async def on_progress(message: str) -> None:
        progress.append(message)

    outcome = asyncio.run(manager.start("Aserver", progress=on_progress))

    # `.env` が古くても、compose が実際に公開するポートを待つ
    assert outcome.port == 20099
    assert probe.calls[-1][1] == 20099
    assert any("MC_PORT=25566" in message and "20099" in message for message in progress)


def test_start_rejects_port_used_by_another_server(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    make_detected(root, "Bserver", compose=True)
    config = {"services": {"minecraft": {"ports": [{"published": "20099", "target": 25565}]}}}
    # 1 回目: Bserver 自身の ps（未起動）、2 回目: 起動中の Aserver の ps
    runner = FakeRunner(ps_outputs=["[]", RUNNING_PS_WITH_PORTS], config_output=json.dumps(config))
    manager = ServerManager(make_settings(root), runner=runner, probe=FakeProbe())

    with pytest.raises(ComposeError) as excinfo:
        asyncio.run(manager.start("Bserver"))

    message = str(excinfo.value)
    assert "20099" in message
    assert "Aserver" in message
    assert "MC_PORT" in message
    # ポート競合は起動前に分かるので up は実行しない
    assert "up" not in runner.subcommands()


def test_start_allows_port_used_by_stopped_server(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    make_detected(root, "Aserver", compose=True)
    make_detected(root, "Bserver", compose=True)
    config = {"services": {"minecraft": {"ports": [{"published": "20099", "target": 25565}]}}}
    runner = FakeRunner(ps_outputs=["[]"], config_output=json.dumps(config))
    probe = FakeProbe([PingResult(online=True)])
    manager = ServerManager(make_settings(root), runner=runner, probe=probe)

    outcome = asyncio.run(manager.start("Bserver"))

    # 停止中のサーバーはポートを占有しないので、同じポートでも起動できる
    assert outcome.port == 20099
    assert "up" in runner.subcommands()
    assert probe.calls[-1][1] == 20099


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

    manager = ServerManager(
        make_settings(root), runner=FakeRunner(config_output="{}"), probe=FakeProbe(), port_probe=no_host_ports
    )
    preparation = asyncio.run(manager.prepare("Bserver"))

    assert preparation.port == 25566
    assert preparation.scaffold.created is True


def test_override_port_is_respected(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    path = root / "Aserver"
    path.mkdir()
    (path / OVERRIDE_FILENAME).write_text("port: 25999\n", encoding="utf-8")

    manager = ServerManager(
        make_settings(root), runner=FakeRunner(), probe=FakeProbe(), port_probe=no_host_ports
    )
    preparation = asyncio.run(manager.prepare("Aserver"))

    assert preparation.port == 25999


def test_prepare_skips_ports_in_use_on_host(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    (root / "Aserver").mkdir()

    manager = ServerManager(
        make_settings(root),
        runner=FakeRunner(),
        probe=FakeProbe(),
        port_probe=lambda _port_range: {25565},
    )
    preparation = asyncio.run(manager.prepare("Aserver"))

    assert preparation.port == 25566
    assert preparation.scaffold.created is True


def test_status_without_scaffold_does_not_ping_default_port(tmp_path: Path) -> None:
    root = tmp_path / "servers"
    root.mkdir()
    (root / "Aserver").mkdir()
    probe = FakeProbe([PingResult(online=True)])
    manager = ServerManager(make_settings(root), runner=FakeRunner(), probe=probe)

    status = asyncio.run(manager.status("Aserver"))

    # 未構築のフォルダで既定ポート 25565 を ping すると、同じ PC の別サーバーを誤表示する
    assert status.port is None
    assert status.ping.online is False
    assert probe.calls == []


def test_unavailable_host_ports_detects_listening_socket() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("0.0.0.0", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        assert port in unavailable_host_ports((port, port))

    assert port not in unavailable_host_ports((port, port))
