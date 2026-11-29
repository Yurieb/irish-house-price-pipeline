"""Tests for the rate limiter that protects the AI bill. Times are passed in, so no waiting."""

from threading import Thread

from rate_limit import RateLimiter


def test_allows_up_to_the_limit_then_refuses():
    limiter = RateLimiter(limit=3, window_seconds=60)

    assert [limiter.allow(now=t) for t in (0, 1, 2)] == [True, True, True]
    assert limiter.allow(now=3) is False


def test_allows_again_once_old_requests_leave_the_window():
    limiter = RateLimiter(limit=2, window_seconds=60)
    limiter.allow(now=0)
    limiter.allow(now=30)

    assert limiter.allow(now=59) is False  # both still inside the last 60 seconds
    assert limiter.allow(now=60) is True  # the one at 0 has dropped out
    assert limiter.allow(now=61) is False


def test_refused_requests_dont_use_up_the_limit():
    limiter = RateLimiter(limit=1, window_seconds=60)
    limiter.allow(now=0)
    for t in range(1, 50):
        limiter.allow(now=t)  # all refused

    # only the first request counted, so there's room again at 60
    assert limiter.allow(now=60) is True


def test_remaining():
    limiter = RateLimiter(limit=10, window_seconds=3600)
    assert limiter.remaining(now=0) == 10
    limiter.allow(now=0)
    limiter.allow(now=1)
    assert limiter.remaining(now=2) == 8
    assert limiter.remaining(now=3600) == 9  # the first one has expired


def test_never_lets_more_through_than_the_limit_with_many_threads():
    # the app-wide limiter is shared by every visitor at once
    limiter = RateLimiter(limit=50, window_seconds=3600)
    allowed = []

    def visitor():
        for _ in range(20):
            if limiter.allow():
                allowed.append(1)

    threads = [Thread(target=visitor) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(allowed) == 50
