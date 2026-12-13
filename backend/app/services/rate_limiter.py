"""Redis sliding-window rate limiter for chat-level push throttling."""

from __future__ import annotations

import logging
import time

from redis import Redis

logger = logging.getLogger(__name__)


_ALLOW_SCRIPT = """
local rk = KEYS[1]
local now = tonumber(ARGV[1])
local win = tonumber(ARGV[2])
local max_req = tonumber(ARGV[3])
local member = ARGV[4]
local ttl = tonumber(ARGV[5])
local win_start = now - win

redis.call('ZREMRANGEBYSCORE', rk, '-inf', win_start)
local count = redis.call('ZCARD', rk)
if count >= max_req then
    local oldest = redis.call('ZRANGE', rk, 0, 0, 'WITHSCORES')
    local wait = 1
    if oldest and #oldest >= 2 then
        local oldest_score = tonumber(oldest[2])
        wait = math.max(math.floor(win - (now - oldest_score)), 1)
    end
    return {0, wait}
end

redis.call('ZADD', rk, now, member)
redis.call('EXPIRE', rk, ttl)
return {1, 0}
"""


class SlidingWindowLimiter:
    """Allow at most ``max_req`` events per ``window`` seconds for a key."""

    def __init__(self, redis: Redis, window: int = 300, max_req: int = 1) -> None:
        self.redis = redis
        self.window = max(int(window), 1)
        self.max = max(int(max_req), 1)

    def allow(self, key: str, window: int | None = None) -> tuple[bool, int]:
        """Return (allowed, wait_seconds_if_denied)."""
        win = max(int(window), 1) if window is not None else self.window
        now = time.time()
        rk = f"rate_limit:{key}"
        member = f"{now}:{time.time_ns()}"
        ttl = max(int(win * 2), 60)

        eval_fn = getattr(self.redis, "eval", None)
        if callable(eval_fn):
            raw = eval_fn(_ALLOW_SCRIPT, 1, rk, now, win, self.max, member, ttl)
            if isinstance(raw, (list, tuple)) and len(raw) == 2:
                return bool(int(raw[0])), int(raw[1])

        win_start = now - win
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

        pipe = self.redis.pipeline()
        pipe.zadd(rk, {member: now})
        pipe.expire(rk, ttl)
        pipe.execute()
        return True, 0
