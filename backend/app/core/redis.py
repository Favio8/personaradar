from functools import cache

from redis import ConnectionPool, Redis

from app.core.config import get_settings

# Bound each process to a single shared pool per decode mode. Creating a fresh
# ``Redis.from_url`` per request opens an independent pool every time, which is
# what inflates ``connected_clients`` on the broker. ``max_connections`` caps a
# burst of concurrent callers so we fail fast instead of leaking connections.
_MAX_CONNECTIONS = 50


@cache
def _pool(redis_url: str, decode_responses: bool) -> ConnectionPool:
    return ConnectionPool.from_url(
        redis_url,
        max_connections=_MAX_CONNECTIONS,
        decode_responses=decode_responses,
    )


def get_redis(decode_responses: bool = False, *, redis_url: str | None = None) -> Redis:
    """Return a Redis client backed by the shared, bounded connection pool."""
    url = redis_url or get_settings().redis_url
    return Redis(connection_pool=_pool(url, decode_responses))
