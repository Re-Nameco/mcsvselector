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
    is_running_container,
    parse_ps_output,
    parse_published_ports,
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


def test_up_failure_raises_compose_error(tmp_path: Path) -> None:
    server = make_detected(tmp_path, "Aserver", compose=True)
    runner = FakeRunner(up_result=CommandResult(1, "", "Error response from daemon: boom"))
    client = ComposeClient(server, runner=runner)

    with pytest.raises(ComposeError) as excinfo:
        asyncio.run(client.up())

    assert "up" in str(excinfo.value)
    assert "boom" in excinfo.value.detail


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
