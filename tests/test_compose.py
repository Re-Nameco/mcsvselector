"""compose.py のテスト。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from bot.core.compose import (
    CommandResult,
    ComposeClient,
    ComposeError,
    compose_version,
    config_uses_host_network,
    is_running_container,
    parse_container_published_ports,
    parse_container_target_ports,
    parse_ps_output,
    parse_published_ports,
    summarize_compose_output,
)
from tests.fakes import FakeRunner, make_detected


def test_base_args_include_file_project_and_directory(tmp_path: Path) -> None:
    server = make_detected(tmp_path, "MyServer", compose=True)
    client = ComposeClient(server, docker_bin="docker", runner=FakeRunner())
    args = client.base_args()

    assert args[:2] == ["docker", "compose"]
    assert "-f" in args
    assert str(server.compose_file) in args
    assert "-p" in args and "myserver" in args
    assert "--project-directory" in args
    assert str(server.path) in args


def test_base_args_without_compose_file(tmp_path: Path) -> None:
    server = make_detected(tmp_path, "Aserver", compose=False)
    client = ComposeClient(server, runner=FakeRunner())
    args = client.base_args()
    assert "-f" not in args
    assert "--project-directory" in args


def test_env_file_is_passed_when_present(tmp_path: Path) -> None:
    server = make_detected(tmp_path, "Aserver", compose=True)
    env_file = server.path / ".env"
    env_file.write_text("MC_PORT=25565\n", encoding="utf-8")

    args = ComposeClient(server, runner=FakeRunner()).base_args()

    assert "--env-file" in args
    assert str(env_file) in args


def test_up_runs_docker_compose_up(tmp_path: Path) -> None:
    server = make_detected(tmp_path, "Aserver", compose=True)
    runner = FakeRunner()
    client = ComposeClient(server, runner=runner)

    asyncio.run(client.up())

    call = runner.calls[0]
    assert call[-3:] == ["up", "-d", "--remove-orphans"]
    assert runner.cwds[0] == server.path
    assert runner.timeouts[0] == pytest.approx(900.0)


def test_down_runs_docker_compose_down(tmp_path: Path) -> None:
    server = make_detected(tmp_path, "Aserver", compose=True)
    runner = FakeRunner()
    client = ComposeClient(server, runner=runner)

    asyncio.run(client.down())

    call = runner.calls[0]
    assert call[-2:] == ["down", "--remove-orphans"]
    assert runner.cwds[0] == server.path
    assert runner.timeouts[0] == pytest.approx(180.0)


def test_down_failure_raises_compose_error(tmp_path: Path) -> None:
    server = make_detected(tmp_path, "Aserver", compose=True)
    runner = FakeRunner(down_result=CommandResult(1, "", "down failed"))
    client = ComposeClient(server, runner=runner)

    with pytest.raises(ComposeError) as excinfo:
        asyncio.run(client.down())

    assert "down" in str(excinfo.value)
    assert "down failed" in excinfo.value.detail


def test_up_failure_raises_compose_error(tmp_path: Path) -> None:
    server = make_detected(tmp_path, "Aserver", compose=True)
    runner = FakeRunner(up_result=CommandResult(1, "", "Error response from daemon: boom"))
    client = ComposeClient(server, runner=runner)

    with pytest.raises(ComposeError) as excinfo:
        asyncio.run(client.up())

    assert "up" in str(excinfo.value)
    assert "boom" in excinfo.value.detail


def test_up_failure_message_ignores_pull_progress(tmp_path: Path) -> None:
    server = make_detected(tmp_path, "Aserver", compose=True)
    stderr = "\n".join(
        [
            " Image itzg/minecraft-server:latest Pulling",
            " 4f4fb700ef54 Pulling fs layer 0B",
            " eac9fc1d0891 Downloading 3.146MB",
            " eac9fc1d0891 Download complete 0B",
            "failed to register layer: write /var/lib/docker/tmp/GetImageBlob123: no space left on device",
        ]
    )
    runner = FakeRunner(up_result=CommandResult(1, "", stderr))
    client = ComposeClient(server, runner=runner)

    with pytest.raises(ComposeError) as excinfo:
        asyncio.run(client.up())

    message = str(excinfo.value)
    assert "no space left on device" in message
    assert "Downloading" not in message
    detail = excinfo.value.detail
    assert "no space left on device" in detail
    assert "Downloading" not in detail


def test_up_port_conflict_message_suggests_changing_ports(tmp_path: Path) -> None:
    server = make_detected(tmp_path, "Aserver", compose=True)
    stderr = (
        "Error response from daemon: driver failed programming external connectivity\n"
        "Bind for 0.0.0.0:20099 failed: port is already allocated"
    )
    runner = FakeRunner(up_result=CommandResult(1, "", stderr))
    client = ComposeClient(server, runner=runner)

    with pytest.raises(ComposeError) as excinfo:
        asyncio.run(client.up())

    message = str(excinfo.value)
    assert "公開ポートが既に使われています" in message
    assert "MC_PORT" in message


def test_summarize_compose_output_keeps_error_lines() -> None:
    stderr = "\n".join(
        [
            " a1b2c3d4e5f6 Downloading 1.049MB",
            " a1b2c3d4e5f6 Pull complete 0B",
            "Error response from daemon: driver failed programming external connectivity",
            "Bind for 0.0.0.0:25565 failed: port is already allocated",
        ]
    )
    summary = summarize_compose_output("", stderr)
    assert summary.splitlines()[-1] == "Bind for 0.0.0.0:25565 failed: port is already allocated"
    assert "Downloading" not in summary
    # 進捗行しかない場合は元の末尾をそのまま返す
    only_progress = " a1b2c3d4e5f6 Downloading 1.049MB"
    assert summarize_compose_output("", only_progress).strip() == only_progress.strip()


def test_ps_parsing_json_array(tmp_path: Path) -> None:
    server = make_detected(tmp_path, "Aserver", compose=True)
    runner = FakeRunner(ps_outputs=['[{"Name": "x", "State": "running"}]'])
    client = ComposeClient(server, runner=runner)

    containers = asyncio.run(client.containers())
    assert containers == [{"Name": "x", "State": "running"}]
    assert asyncio.run(client.is_running()) is True


def test_ps_parsing_json_lines(tmp_path: Path) -> None:
    output = '{"State":"exited"}\n{"State":"running"}\n'
    runner = FakeRunner(ps_outputs=[output])
    server = make_detected(tmp_path, "Aserver", compose=True)
    client = ComposeClient(server, runner=runner)

    containers = asyncio.run(client.containers())
    assert [item["State"] for item in containers] == ["exited", "running"]
    assert asyncio.run(client.is_running()) is True


def test_is_running_false_for_stopped_containers(tmp_path: Path) -> None:
    server = make_detected(tmp_path, "Aserver", compose=True)
    runner = FakeRunner(ps_outputs=['[{"State": "exited", "Status": "Exited (0) 2 hours ago"}]'])
    client = ComposeClient(server, runner=runner)
    assert asyncio.run(client.is_running()) is False


def test_ps_empty_output(tmp_path: Path) -> None:
    server = make_detected(tmp_path, "Aserver", compose=True)
    client = ComposeClient(server, runner=FakeRunner(ps_outputs=[""]))
    assert asyncio.run(client.containers()) == []
    assert asyncio.run(client.is_running()) is False


def test_published_ports(tmp_path: Path) -> None:
    config = {
        "services": {
            "minecraft": {
                "ports": [
                    {"published": "25570", "target": 25565},
                    {"published": 25571, "target": 25566},
                    {"published": None, "target": 25567},
                ]
            }
        }
    }
    server = make_detected(tmp_path, "Aserver", compose=True)
    client = ComposeClient(server, runner=FakeRunner(config_output=json.dumps(config)))
    assert asyncio.run(client.published_ports()) == {25570, 25571}


def test_config_uses_host_network() -> None:
    assert config_uses_host_network({"services": {"minecraft": {"network_mode": "host"}}}) is True
    assert config_uses_host_network({"services": {"minecraft": {"network_mode": "HOST"}}}) is True
    assert config_uses_host_network({"services": {"minecraft": {"network_mode": "bridge"}}}) is False
    assert config_uses_host_network({"services": {"minecraft": {}}}) is False
    assert config_uses_host_network({}) is False


def test_compose_config_invalid_json_raises(tmp_path: Path) -> None:
    server = make_detected(tmp_path, "Aserver", compose=True)
    client = ComposeClient(server, runner=FakeRunner(config_output="not-json"))

    with pytest.raises(ComposeError):
        asyncio.run(client.compose_config())


def test_running_ports_from_ps_publishers(tmp_path: Path) -> None:
    containers = [
        {
            "State": "running",
            "Publishers": [
                {"URL": "0.0.0.0", "TargetPort": 25565, "PublishedPort": 20099, "Protocol": "tcp"},
                {"URL": "0.0.0.0", "TargetPort": 25575, "PublishedPort": 0, "Protocol": "tcp"},
            ],
        },
        {"State": "exited"},
    ]
    server = make_detected(tmp_path, "Aserver", compose=True)
    client = ComposeClient(server, runner=FakeRunner(ps_outputs=[json.dumps(containers)]))

    assert asyncio.run(client.running_ports()) == {20099}
    assert parse_container_published_ports(containers) == {20099}
    assert parse_container_published_ports([]) == set()
    assert parse_container_target_ports(containers) == {25565, 25575}
    assert parse_container_target_ports([]) == set()


def test_parse_ps_and_ports_helpers() -> None:
    assert parse_ps_output("") == []
    assert parse_ps_output("not-json") == []
    assert parse_ps_output('{"State": "running"}') == [{"State": "running"}]
    assert is_running_container({"State": "running"}) is True
    assert is_running_container({"Status": "Up 2 minutes"}) is True
    assert is_running_container({"State": "exited"}) is False
    assert is_running_container({}) is False
    assert parse_published_ports({"services": {"a": {"ports": [{"published": "25565"}]}}}) == {25565}
    assert parse_published_ports({"services": {"a": {"ports": "oops"}}}) == set()
    assert parse_published_ports({}) == set()


def test_compose_version_available() -> None:
    ok, detail = asyncio.run(compose_version(runner=FakeRunner()))
    assert ok is True
    assert "Docker Compose" in detail


def test_compose_version_unavailable() -> None:
    ok, detail = asyncio.run(compose_version(runner=FakeRunner(version_ok=False)))
    assert ok is False
    assert "compose" in detail
