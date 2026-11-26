from __future__ import annotations

import threading
import time


class IdGenerator:
    """Thread-safe 64-bit Snowflake-style ID generator compatible with PG & SQLite BIGINT."""

    _EPOCH_MS = 1735689600000  # 2025-01-01T00:00:00Z

    def __init__(self, worker_id: int = 1) -> None:
        self._worker_id = worker_id & 0x3FF
        self._lock = threading.Lock()
        self._last_ts = -1
        self._seq = 0

    def next_id(self) -> int:
        with self._lock:
            now = int(time.time() * 1000)
            if now < self._last_ts:
                now = self._last_ts
            if now == self._last_ts:
                self._seq = (self._seq + 1) & 0xFFF
                if self._seq == 0:
                    while now <= self._last_ts:
                        now = int(time.time() * 1000)
            else:
                self._seq = 0
            self._last_ts = now
            return ((now - self._EPOCH_MS) << 22) | (self._worker_id << 12) | self._seq


_generator = IdGenerator()


def next_id() -> int:
    return _generator.next_id()
