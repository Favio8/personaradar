"""Distributed semaphore that caps concurrent LLM endpoint requests.

The LLM analysis pipeline fans out across Celery worker processes, each of
which runs an in-process thread pool. With ``4`` workers and an in-process
concurrency of ``8`` the local endpoint can receive up to ``32``
simultaneous requests and start rejecting connections. A per-process
:class:`threading.Semaphore` cannot help here because the processes are
unaware of each other, so we gate the *actual* HTTP call with a Redis-backed
semaphore shared by every worker.

Active holders are stored in a single Redis ZSET keyed by ``self._key`` with
each member's score set to its expiry timestamp (``now + holder_ttl``). Every
acquire atomically prunes expired holders via ``ZREMRANGEBYSCORE`` (O(log N)
with no blocking ``KEYS`` scan), checks ``ZCARD < limit``, and adds the new
token. Release simply removes the token with ``ZREM``.
"""

import logging
import math
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import redis

from app.core.config import Settings, get_settings
from app.core.redis import get_redis

logger = logging.getLogger(__name__)

_CUSTOM_POOLS: dict[str, redis.ConnectionPool] = {}
_CUSTOM_POOLS_LOCK = threading.Lock()
_CUSTOM_POOL_MAX_CONNECTIONS = 50


def _client_for_url(redis_url: str | None) -> redis.Redis:
    """Return the shared bounded Redis client for the default URL, or a cached pool per URL."""
    default_url = get_settings().redis_url
    if redis_url is None or redis_url == default_url:
        return get_redis(decode_responses=True)
    with _CUSTOM_POOLS_LOCK:
        pool = _CUSTOM_POOLS.get(redis_url)
        if pool is None:
            pool = redis.ConnectionPool.from_url(
                redis_url,
                max_connections=_CUSTOM_POOL_MAX_CONNECTIONS,
                decode_responses=True,
            )
            _CUSTOM_POOLS[redis_url] = pool
    return redis.Redis(connection_pool=pool)


class SemaphoreAcquireTimeout(RuntimeError):
    """Raised when the LLM endpoint semaphore cannot be acquired in time."""


# Atomic ZSET acquire. KEYS[1]=semaphore zset key.
# ARGV[1]=limit, ARGV[2]=token, ARGV[3]=now (epoch seconds), ARGV[4]=holder_ttl seconds.
# Returns 1 on success, 0 when the limit is reached.
#
# Expired holders (worker died mid-request, TTL passed) are pruned inline with
# ZREMRANGEBYSCORE without ever scanning the keyspace with KEYS.
_ACQUIRE_SCRIPT = """
local key = KEYS[1]
local limit = tonumber(ARGV[1])
local token = ARGV[2]
local now = tonumber(ARGV[3])
local ttl = tonumber(ARGV[4])
local key_type = redis.call('TYPE', key)['ok']
if key_type ~= 'none' and key_type ~= 'zset' then
    redis.call('DEL', key)
end
redis.call('ZREMRANGEBYSCORE', key, '-inf', now)
local current = redis.call('ZCARD', key)
if current < limit then
    redis.call('ZADD', key, now + ttl, token)
    redis.call('EXPIRE', key, math.max(1, math.ceil(ttl) + 60))
    return 1
else
    return 0
end
"""


class RedisSemaphore:
    """Distributed semaphore backed by a single Redis ZSET and Lua acquire script."""

    def __init__(
        self,
        redis_url: str | None = None,
        *,
        redis_client: redis.Redis | None = None,
        key: str = "llm:endpoint:semaphore",
        limit: int,
        acquire_timeout: float,
        holder_ttl: int,
    ) -> None:
        self._client = redis_client if redis_client is not None else _client_for_url(redis_url)
        self._key = key
        self._limit = limit
        self._acquire_timeout = acquire_timeout
        self._holder_ttl = holder_ttl

    def _try_acquire(self, token: str) -> bool:
        """Attempt a single non-blocking acquire. Returns True on success."""
        result = self._client.eval(
            _ACQUIRE_SCRIPT,
            1,
            self._key,
            self._limit,
            token,
            time.time(),
            self._holder_ttl,
        )
        return bool(result)

    def _release_token(self, token: str) -> bool:
        """Release a held slot. Returns True if this caller still owned it."""
        result = self._client.zrem(self._key, token)
        return bool(result)

    def acquire(
        self,
        *,
        timeout: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> str:
        """Block until a slot is acquired or ``acquire_timeout`` elapses.

        Returns a token that must be passed to :meth:`release`.
        """
        effective_timeout = (
            self._acquire_timeout if timeout is None else min(self._acquire_timeout, timeout)
        )
        deadline = time.monotonic() + max(0.0, effective_timeout)
        interval = 0.05
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise SemaphoreAcquireTimeout("LLM endpoint semaphore acquire cancelled")
            token = uuid.uuid4().hex
            if self._try_acquire(token):
                return token
            if time.monotonic() >= deadline:
                raise SemaphoreAcquireTimeout(
                    f"LLM endpoint semaphore full (limit={self._limit}); "
                    f"could not acquire within {effective_timeout:.1f}s"
                )
            wait = min(interval, max(0.0, deadline - time.monotonic()))
            if cancel_event is not None:
                if cancel_event.wait(wait):
                    raise SemaphoreAcquireTimeout("LLM endpoint semaphore acquire cancelled")
            else:
                time.sleep(wait)
            interval = min(interval * 1.5, 0.5)

    def release(self, token: str) -> None:
        # Release must never raise into the caller's finally block.
        try:
            self._release_token(token)
        except Exception:  # noqa: BLE001
            logger.warning("LLM semaphore release failed for token %s", token, exc_info=True)

    @contextmanager
    def slot(
        self,
        *,
        timeout: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> Iterator[None]:
        token = self.acquire(timeout=timeout, cancel_event=cancel_event)
        try:
            yield
        finally:
            self.release(token)


def effective_holder_ttl(settings: Settings) -> int:
    """Holder TTL must outlive active primary and fallback HTTP timeouts."""
    primary_timeout = (
        settings.ollama_timeout_seconds
        if settings.llm_provider == "ollama"
        else settings.openai_timeout_seconds
    )
    active_timeout = max(primary_timeout, settings.fallback_llm_timeout_seconds)
    needed = math.ceil(active_timeout) + 30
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
