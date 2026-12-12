"""テスト共通のフェイク実装（docker / SLP を差し替える）。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from bot.core.compose import CommandResult
from bot.core.discovery import DetectedServer
from bot.core.status import PingResult

_SUBCOMMANDS = ("version", "config", "ps", "up", "stop")

# 既存 compose のテストでも「公開ポートあり」を既定にする（実運用の compose と同じ）。
DEFAULT_CONFIG = json.dumps(
    {"services": {"minecraft": {"ports": [{"published": "25565", "target": 25565}]}}}
)


def subcommand_of(args: Sequence[str]) -> str | None:
    for token in args:
        if token in _SUBCOMMANDS:
            return token
    return None


class FakeRunner:
    """`CommandRunner` のフェイク。docker を起動せずに compose 操作を検証する。"""

    def __init__(
        self,
        *,
        ps_outputs: list[str] | None = None,
        config_output: str = DEFAULT_CONFIG,
        up_result: CommandResult | None = None,
        stop_result: CommandResult | None = None,
        version_ok: bool = True,
    ) -> None:
        self.ps_outputs = list(ps_outputs or ["[]"])
        self.config_output = config_output
        self.up_result = up_result or CommandResult(0, "", "")
        self.stop_result = stop_result or CommandResult(0, "", "")
        self.version_ok = version_ok
        self.calls: list[list[str]] = []
        self.timeouts: list[float | None] = []
        self.cwds: list[Path | None] = []

    async def run(
        self, args: Sequence[str], *, cwd: Path | None = None, timeout: float | None = None
    ) -> CommandResult:
        call = [str(arg) for arg in args]
        self.calls.append(call)
        self.timeouts.append(timeout)
        self.cwds.append(cwd)
        command = subcommand_of(call)
        if command == "version":
            if self.version_ok:
                return CommandResult(0, "Docker Compose version v2.30.0\n", "")
            return CommandResult(1, "", "docker: 'compose' is not a docker command.")
        if command == "ps":
            output = self.ps_outputs.pop(0) if len(self.ps_outputs) > 1 else self.ps_outputs[0]
            return CommandResult(0, output, "")
        if command == "config":
            return CommandResult(0, self.config_output, "")
        if command == "up":
            return self.up_result
        if command == "stop":
            return self.stop_result
        return CommandResult(0, "", "")

    def subcommands(self) -> list[str | None]:
        return [subcommand_of(call) for call in self.calls]


class FakeProbe:
    """`StatusProbe` のフェイク。結果リストを順に返す。"""

    def __init__(self, results: list[PingResult] | None = None) -> None:
        self.results = list(results or [PingResult(online=False, error="offline")])
        self.calls: list[tuple[str, int, float]] = []

    async def ping(self, host: str, port: int, timeout: float) -> PingResult:
        self.calls.append((host, port, timeout))
        if len(self.results) > 1:
            return self.results.pop(0)
        return self.results[0]


def make_detected(
    root: Path,
    name: str = "Aserver",
    *,
    compose: bool = False,
    content: str = "services: {}\n",
) -> DetectedServer:
    path = root / name
    path.mkdir(parents=True, exist_ok=True)
    compose_file = None
    if compose:
        compose_file = path / "docker-compose.yml"
        compose_file.write_text(content, encoding="utf-8")
    return DetectedServer(
        name=name,
        path=path.resolve(),
        compose_file=compose_file,
        has_server_files=False,
        valid_name=True,
    )
