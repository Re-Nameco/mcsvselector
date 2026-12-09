"""status.py のテスト（ネットワークは使わない）。"""

from __future__ import annotations

import asyncio

from bot.core.status import PingResult, wait_until_online
from tests.fakes import FakeProbe


def test_wait_until_online_stops_at_first_success() -> None:
    probe = FakeProbe(
        [
            PingResult(online=False, error="connection refused"),
            PingResult(online=False, error="connection refused"),
            PingResult(online=True, version="1.21.4", players_online=1, players_max=20),
        ]
    )

    result = asyncio.run(
        wait_until_online(probe, "127.0.0.1", 25565, timeout=5.0, interval=0.0, probe_timeout=0.1)
    )

    assert result.online is True
    assert result.version == "1.21.4"
    assert len(probe.calls) == 3
    assert probe.calls[0] == ("127.0.0.1", 25565, 0.1)


def test_wait_until_online_returns_last_result_on_timeout() -> None:
    probe = FakeProbe([PingResult(online=False, error="timeout")])

    result = asyncio.run(
        wait_until_online(probe, "127.0.0.1", 25565, timeout=0.0, interval=0.0, probe_timeout=0.1)
    )

    assert result.online is False
    assert result.error == "timeout"
    assert len(probe.calls) == 1


def test_wait_until_online_immediate_success() -> None:
    probe = FakeProbe([PingResult(online=True)])
    result = asyncio.run(
        wait_until_online(probe, "localhost", 25565, timeout=5.0, interval=0.1, probe_timeout=0.1)
    )
    assert result.online is True
    assert len(probe.calls) == 1
