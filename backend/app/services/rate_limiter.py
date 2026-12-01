"""Redis sliding-window rate limiter for chat-level push throttling."""

from __future__ import annotations

import logging
import time

from redis import Redis

logger = logging.getLogger(__name__)


class SlidingWindowLimiter:
    """Allow at most ``max_req`` events per ``window`` seconds for a key."""

    def __init__(self, redis: Redis, window: int = 300, max_req: int = 1) -> None:
        self.redis = redis
        self.window = max(int(window), 1)
        self.max = max(int(max_req), 1)

    def allow(self, key: str, window: int | None = None) -> tuple[bool, int]:
        """Return (allowed, wait_seconds_if_denied)."""
        win = window if window is not None else self.window
        now = time.time()
        win_start = now - win
        rk = f"rate_limit:{key}"

        pipe = self.redis.pipeline()
        pipe.zremrangebyscore(rk, 0, win_start)
        pipe.zcard(rk)
        pipe.zrange(rk, 0, 0, withscores=True)
        _, count, oldest = pipe.execute()

        if int(count) >= self.max:
            wait = 1
            if oldest:
                oldest_score = float(oldest[0][1])
                wait = max(int(win - (now - oldest_score)), 1)
            return False, wait

        member = f"{now}:{time.time_ns()}"
        pipe = self.redis.pipeline()
        pipe.zadd(rk, {member: now})
        pipe.expire(rk, int(self.window * 2))
        pipe.execute()
        return True, 0
