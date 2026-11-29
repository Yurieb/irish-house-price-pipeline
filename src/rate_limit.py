"""A simple sliding window rate limiter, to stop Ask the data running up the AI bill.

Keeps the times of recent requests and refuses new ones once there are `limit` of them
inside the last `window_seconds`. It lives in memory, which is fine for one app process.
It resets when the app restarts, and a multi-server app would need something shared like Redis.
"""

import time
from collections import deque
from threading import Lock


class RateLimiter:
    def __init__(self, limit: int, window_seconds: float):
        self.limit = limit
        self.window = window_seconds
        self.times: deque[float] = deque()
        self.lock = Lock()  # the app-wide limiter is shared between visitors' threads

    def _forget_old(self, now: float) -> None:
        while self.times and self.times[0] <= now - self.window:
            self.times.popleft()

    def allow(self, now: float | None = None) -> bool:
        """Count one request if there's room for it. Returns False if the limit is reached."""
        now = time.monotonic() if now is None else now
        with self.lock:
            self._forget_old(now)
            if len(self.times) >= self.limit:
                return False
            self.times.append(now)
            return True

    def remaining(self, now: float | None = None) -> int:
        now = time.monotonic() if now is None else now
        with self.lock:
            self._forget_old(now)
            return self.limit - len(self.times)
