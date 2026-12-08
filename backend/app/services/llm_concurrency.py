"""Distributed semaphore that caps concurrent LLM endpoint requests.

The LLM analysis pipeline fans out across Celery worker processes, each of
which runs an in-process thread pool. With ``4`` workers and an in-process
concurrency of ``8`` the local Qwen endpoint can receive up to ``32``
simultaneous requests and start rejecting connections. A per-process
:class:`threading.Semaphore` cannot help here because the processes are
unaware of each other, so we gate the *actual* HTTP call with a Redis-backed
semaphore shared by every worker.

Each acquired slot is tagged with a per-token holder key carrying a TTL. A
worker that crashes mid-request cannot run its release, so when the counter
reads full the acquire script recounts the live holder keys and reclaims
slots whose TTL already expired. Without this recount the counter would
only ever move on explicit release and drifted permanently upward on every
abnormal worker exit (hard cancel, OOM kill, container recreation).
"""

import logging
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import redis

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)


class SemaphoreAcquireTimeout(RuntimeError):
    """Raised when the LLM endpoint semaphore cannot be acquired in time."""


# Atomic acquire. KEYS[1]=counter, KEYS[2]=holder (per token).
# ARGV[1]=limit, ARGV[2]=token, ARGV[3]=holder_ttl seconds,
# ARGV[4]=holder key pattern for the recount below.
# Returns 1 on success, 0 when the limit is reached.
#
# When the counter reads full we recount the live holder keys: expired
# holders (worker died mid-request, TTL passed) can never release, so their
# slots must be reclaimed here. The recount may transiently under-count if
# another worker acquires between KEYS and SET — bounded by one slot and
# self-correcting, which is strictly better than a permanent leak.
_ACQUIRE_SCRIPT = """
local counter = KEYS[1]
local holder = KEYS[2]
local limit = tonumber(ARGV[1])
local ttl = tonumber(ARGV[3])
local holder_pattern = ARGV[4]
local current = tonumber(redis.call('GET', counter) or '0')
if current >= limit then
    local live = #redis.call('KEYS', holder_pattern)
    if live < current then
        redis.call('SET', counter, tostring(live))
        current = live
    end
end
if current < limit then
    redis.call('INCR', counter)
    redis.call('SETEX', holder, ttl, '1')
    return 1
else
    return 0
end
"""

# Atomic release. Only decrements if the caller still owns the slot; guards the
# counter against going negative when a holder TTL expired before release.
_RELEASE_SCRIPT = """
local counter = KEYS[1]
local holder = KEYS[2]
if redis.call('GET', holder) then
    redis.call('DEL', holder)
    local after = redis.call('DECR', counter)
    if after < 0 then
        redis.call('SET', counter, '0')
    end
    return 1
else
    return 0
end
"""


class RedisSemaphore:
    """Distributed semaphore backed by Redis Lua scripts."""

    def __init__(
        self,
        redis_url: str,
        *,
        key: str = "llm:endpoint:semaphore",
        limit: int,
        acquire_timeout: float,
        holder_ttl: int,
    ) -> None:
        self._client = redis.Redis.from_url(redis_url, decode_responses=True)
        self._key = key
        self._limit = limit
        self._acquire_timeout = acquire_timeout
        self._holder_ttl = holder_ttl

    def _holder_key(self, token: str) -> str:
        return f"{self._key}:holder:{token}"

    def _try_acquire(self, token: str) -> bool:
        """Attempt a single non-blocking acquire. Returns True on success."""
        result = self._client.eval(
            _ACQUIRE_SCRIPT,
            2,
            self._key,
            self._holder_key(token),
            self._limit,
            token,
            self._holder_ttl,
            f"{self._key}:holder:*",
        )
        return bool(result)

    def _release_token(self, token: str) -> bool:
        """Release a held slot. Returns True if this caller still owned it."""
        result = self._client.eval(
            _RELEASE_SCRIPT,
            2,
            self._key,
            self._holder_key(token),
            token,
        )
        return bool(result)

    def acquire(self, *, timeout: float | None = None) -> str:
        """Block until a slot is acquired or ``acquire_timeout`` elapses.

        Returns a token that must be passed to :meth:`release`.
        """
        effective_timeout = (
            self._acquire_timeout if timeout is None else min(self._acquire_timeout, timeout)
        )
        deadline = time.monotonic() + max(0.0, effective_timeout)
        interval = 0.05
        while True:
            token = uuid.uuid4().hex
            if self._try_acquire(token):
                return token
            if time.monotonic() >= deadline:
                raise SemaphoreAcquireTimeout(
                    f"LLM endpoint semaphore full (limit={self._limit}); "
                    f"could not acquire within {effective_timeout:.1f}s"
                )
            time.sleep(min(interval, max(0.0, deadline - time.monotonic())))
            interval = min(interval * 1.5, 0.5)

    def release(self, token: str) -> None:
        # Release must never raise into the caller's finally block.
        try:
            self._release_token(token)
        except Exception:  # noqa: BLE001
            logger.warning("LLM semaphore release failed for token %s", token, exc_info=True)

    @contextmanager
    def slot(self, *, timeout: float | None = None) -> Iterator[None]:
        token = self.acquire(timeout=timeout)
        try:
            yield
        finally:
            self.release(token)


def effective_holder_ttl(settings: Settings) -> int:
    """Holder TTL must outlive the active HTTP timeout so a hung call cannot leak a slot."""
    active_timeout = (
        settings.ollama_timeout_seconds
        if settings.llm_provider == "ollama"
        else settings.openai_timeout_seconds
    )
    needed = int(active_timeout) + 30
    return min(1860, max(settings.llm_semaphore_holder_ttl, needed))


def build_llm_semaphore(settings: Settings | None = None) -> RedisSemaphore:
    """Build a semaphore configured from application settings."""
    s = settings or get_settings()
    return RedisSemaphore(
        redis_url=s.redis_url,
        limit=s.llm_endpoint_max_concurrency,
        acquire_timeout=s.llm_semaphore_acquire_timeout,
        holder_ttl=effective_holder_ttl(s),
    )
