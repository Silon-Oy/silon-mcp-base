"""Per-user request limit of tool calls.

A sliding window of one minute per user, kept in memory. The limit protects the services
behind the tools (and their quotas) from a model that loops; it is not a security boundary,
and a restart resets it.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

WINDOW_SECONDS = 60.0


class RateLimiter:
    def __init__(self, per_minute: int, *, clock: Callable[[], float] = time.monotonic) -> None:
        if per_minute < 1:
            raise ValueError("per_minute must be at least 1")
        self._limit = per_minute
        self._clock = clock
        self._calls: dict[str, deque[float]] = {}

    def allow(self, key: str) -> bool:
        """Record a call by ``key`` and return False when it goes over the limit.

        A refused call is not recorded, so a user who waits gets through again.
        """
        now = self._clock()
        calls = self._calls.setdefault(key, deque())
        while calls and now - calls[0] >= WINDOW_SECONDS:
            calls.popleft()
        if len(calls) >= self._limit:
            return False
        calls.append(now)
        return True
