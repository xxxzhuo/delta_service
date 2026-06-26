from __future__ import annotations

from app.core.protection import FixedWindowRateLimiter


def test_fixed_window_rate_limiter_blocks_after_limit_and_resets() -> None:
    limiter = FixedWindowRateLimiter()

    first = limiter.check('client-a', limit=2, window_seconds=60, now=100.0)
    second = limiter.check('client-a', limit=2, window_seconds=60, now=101.0)
    third = limiter.check('client-a', limit=2, window_seconds=60, now=102.0)
    after_window = limiter.check('client-a', limit=2, window_seconds=60, now=161.0)

    assert first.allowed is True
    assert first.remaining == 1
    assert second.allowed is True
    assert second.remaining == 0
    assert third.allowed is False
    assert third.retry_after_seconds > 0
    assert after_window.allowed is True
    assert after_window.remaining == 1


def test_fixed_window_rate_limiter_can_be_disabled_with_nonpositive_limit() -> None:
    limiter = FixedWindowRateLimiter()

    result = limiter.check('client-a', limit=0, window_seconds=60, now=100.0)

    assert result.allowed is True
