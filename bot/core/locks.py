"""サーバー単位の非同期ロック（二重起動・同時操作の防止）。"""

from __future__ import annotations

import asyncio


class LockRegistry:
    """キーごとに asyncio.Lock を払い出す。"""

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}

    def get(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def is_locked(self, key: str) -> bool:
        lock = self._locks.get(key)
        return bool(lock and lock.locked())
