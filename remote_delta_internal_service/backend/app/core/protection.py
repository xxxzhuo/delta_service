"""Lightweight API protection helpers for the single-node deployment."""

from __future__ import annotations

from dataclasses import dataclass
import time


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    retry_after_seconds: int
    remaining: int


class FixedWindowRateLimiter:
    """In-memory fixed-window limiter keyed by client identity."""

    def __init__(self) -> None:
        self._buckets: dict[str, tuple[float, int]] = {}

    def check(self, key: str, *, limit: int, window_seconds: int, now: float | None = None) -> RateLimitResult:
        if limit <= 0 or window_seconds <= 0:
            return RateLimitResult(allowed=True, retry_after_seconds=0, remaining=max(0, limit))
        current = time.monotonic() if now is None else now
        window_start, count = self._buckets.get(key, (current, 0))
        if current - window_start >= window_seconds:
            window_start, count = current, 0
        if count >= limit:
            retry_after = max(1, int(window_seconds - (current - window_start)))
            self._buckets[key] = (window_start, count)
            return RateLimitResult(allowed=False, retry_after_seconds=retry_after, remaining=0)
        count += 1
        self._buckets[key] = (window_start, count)
        return RateLimitResult(allowed=True, retry_after_seconds=0, remaining=max(0, limit - count))

    def reset(self) -> None:
        self._buckets.clear()


rate_limiter = FixedWindowRateLimiter()
