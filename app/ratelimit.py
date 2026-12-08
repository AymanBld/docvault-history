"""Limitation de debit en memoire (fenetre glissante) contre la force brute."""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from fastapi import Request

from .envelope import AgentError


class SlidingWindowLimiter:
    def __init__(self, max_events: int, window_seconds: int):
        self.max_events = max_events
        self.window = window_seconds
        self._events: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> deque:
        events = self._events[key]
        while events and now - events[0] > self.window:
            events.popleft()
        return events

    def blocked(self, key: str) -> int:
        """Secondes restantes avant de pouvoir reessayer (0 = autorise)."""
        now = time.monotonic()
        with self._lock:
            events = self._prune(key, now)
            if len(events) < self.max_events:
                return 0
            return int(self.window - (now - events[0])) + 1

    def hit(self, key: str) -> None:
        with self._lock:
            self._prune(key, time.monotonic()).append(time.monotonic())

    def reset(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)

    def check(self, key: str) -> None:
        wait = self.blocked(key)
        if wait:
            raise AgentError(f"Trop de tentatives. Reessayez dans {wait} s.", 429, {"retry_after": wait})


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "inconnu"


_limiters: dict[str, SlidingWindowLimiter] = {}


def limiter(name: str, max_events: int, window_seconds: int) -> SlidingWindowLimiter:
    if name not in _limiters:
        _limiters[name] = SlidingWindowLimiter(max_events, window_seconds)
    return _limiters[name]


def reset_all() -> None:
    _limiters.clear()
