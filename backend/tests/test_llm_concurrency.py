import os
import threading
import time

import pytest
import redis

from app.services.llm_concurrency import (
    RedisSemaphore,
    SemaphoreAcquireTimeout,
)


class _InMemoryBackend:
    """Stand-in for the Redis Lua scripts, used to test semaphore logic without
    a live Redis. Models the same semantics: a counter with a hard limit and
    per-token holders."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.count = 0
        self.holders: set[str] = set()

    def try_acquire(self, token: str) -> bool:
        if self.count >= self.limit:
            # Mirror the Lua acquire script: reclaim slots whose holder
            # TTL expired (worker died without releasing).
            live = len(self.holders)
            if live < self.count:
                self.count = live
        if self.count < self.limit:
            self.count += 1
            self.holders.add(token)
            return True
        return False

    def expire_holder(self, token: str) -> None:
        """Simulate Redis TTL expiry: the holder key disappears, but the
        counter only moves on an explicit release."""
        self.holders.discard(token)

    def release(self, token: str) -> bool:
        if token in self.holders:
            self.holders.discard(token)
            self.count -= 1
            return True
        return False


def _make_semaphore(
    limit: int, acquire_timeout: float = 0.3
) -> tuple[RedisSemaphore, _InMemoryBackend]:
    sem = RedisSemaphore(
        redis_url="redis://localhost:0",
        limit=limit,
        acquire_timeout=acquire_timeout,
        holder_ttl=120,
    )
    backend = _InMemoryBackend(limit)
    sem._try_acquire = backend.try_acquire  # type: ignore[method-assign]
    sem._release_token = backend.release  # type: ignore[method-assign]
    return sem, backend


def test_acquire_then_release_decrements_counter() -> None:
    sem, backend = _make_semaphore(limit=2)
    token = sem.acquire()
    assert backend.count == 1
    assert token in backend.holders
    sem.release(token)
    assert backend.count == 0
    assert backend.holders == set()


def test_acquire_blocks_until_slot_freed() -> None:
    sem, backend = _make_semaphore(limit=1, acquire_timeout=1.0)
    first = sem.acquire()
    assert backend.count == 1

    def releaser() -> None:
        # Free the only slot shortly after the main thread starts waiting.
        time.sleep(0.15)
        sem.release(first)

    threading.Thread(target=releaser).start()
    # This acquire should block until the releaser frees the slot.
    second = sem.acquire()
    assert backend.count == 1
    assert second in backend.holders
    sem.release(second)
    assert backend.count == 0


def test_acquire_timeout_raises_when_full() -> None:
    sem, backend = _make_semaphore(limit=1, acquire_timeout=0.2)
    sem.acquire()
    assert backend.count == 1
    with pytest.raises(SemaphoreAcquireTimeout):
        sem.acquire()


def test_slot_releases_on_normal_exit() -> None:
    sem, backend = _make_semaphore(limit=1)
    with sem.slot():
        assert backend.count == 1
    assert backend.count == 0


def test_slot_releases_on_exception() -> None:
    sem, backend = _make_semaphore(limit=1)
    with pytest.raises(ValueError, match="boom"), sem.slot():
        assert backend.count == 1
        raise ValueError("boom")
    assert backend.count == 0


def test_release_unknown_token_is_swallowed() -> None:
    # release() must never raise, even for a token we do not own.
    sem, _ = _make_semaphore(limit=1)
    sem.release("never-acquired")  # should not raise


def test_expired_holder_slot_is_reclaimed() -> None:
    sem, backend = _make_semaphore(limit=1, acquire_timeout=0.3)
    first = sem.acquire()
    backend.expire_holder(first)  # worker died; Redis dropped the holder key
    assert backend.count == 1  # counter leaked high

    second = sem.acquire()  # recount reclaims the dead slot

    assert backend.count == 1
    assert second in backend.holders
    assert first not in backend.holders


def test_fully_leaked_counter_recovers() -> None:
    sem, backend = _make_semaphore(limit=2, acquire_timeout=0.3)
    backend.count = 2  # leaked to the limit with no live holders

    token = sem.acquire()

    assert token in backend.holders
    assert backend.count == 1


def test_limit_allows_concurrent_acquires_up_to_capacity() -> None:
    sem, backend = _make_semaphore(limit=3)
    tokens = [sem.acquire() for _ in range(3)]
    assert backend.count == 3
    for token in tokens:
        sem.release(token)
    assert backend.count == 0


_TEST_REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://127.0.0.1:16379/0")
_TEST_KEY = "llm:test:semaphore"


def _cleanup(client: redis.Redis) -> None:
    client.delete(_TEST_KEY)


def _test_semaphore(limit: int, acquire_timeout: float = 0.5) -> RedisSemaphore:
    return RedisSemaphore(
        redis_url=_TEST_REDIS_URL,
        key=_TEST_KEY,
        limit=limit,
        acquire_timeout=acquire_timeout,
        holder_ttl=60,
    )


def test_redis_semaphore_reuses_shared_client_and_allows_injection(monkeypatch) -> None:
    from app.core.config import Settings
    from app.services import llm_concurrency

    shared_client = object()
    get_redis_calls: list[bool] = []

    def fake_get_redis(*, decode_responses: bool = False) -> object:
        get_redis_calls.append(decode_responses)
        return shared_client

    monkeypatch.setattr(llm_concurrency, "get_redis", fake_get_redis)
    monkeypatch.setattr(
        llm_concurrency,
        "get_settings",
        lambda: Settings(_env_file=None, redis_url="redis://shared-host:6379/0"),
    )

    sem1 = RedisSemaphore(
        redis_url="redis://shared-host:6379/0",
        limit=2,
        acquire_timeout=1.0,
        holder_ttl=60,
    )
    sem2 = RedisSemaphore(
        redis_url="redis://shared-host:6379/0",
        limit=2,
        acquire_timeout=1.0,
        holder_ttl=60,
    )
    assert sem1._client is shared_client
    assert sem2._client is shared_client
    assert get_redis_calls == [True, True]

    custom_client = object()
    sem_injected = RedisSemaphore(
        redis_client=custom_client,  # type: ignore[arg-type]
        limit=1,
        acquire_timeout=1.0,
        holder_ttl=60,
    )
    assert sem_injected._client is custom_client


def test_zset_acquire_script_avoids_keys_and_release_uses_zrem() -> None:
    from app.services.llm_concurrency import _ACQUIRE_SCRIPT

    assert "KEYS'" not in _ACQUIRE_SCRIPT and "'KEYS'" not in _ACQUIRE_SCRIPT
    assert "ZREMRANGEBYSCORE" in _ACQUIRE_SCRIPT
    assert "ZCARD" in _ACQUIRE_SCRIPT
    assert "ZADD" in _ACQUIRE_SCRIPT

    recorded: list[tuple[str, tuple[object, ...]]] = []

    class FakeRedis:
        def eval(self, script: str, numkeys: int, *args: object) -> int:
            recorded.append(("eval", (numkeys, *args)))
            return 1

        def zrem(self, key: str, member: str) -> int:
            recorded.append(("zrem", (key, member)))
            return 1

    sem = RedisSemaphore(
        redis_client=FakeRedis(),  # type: ignore[arg-type]
        key="llm:zset:test",
        limit=2,
        acquire_timeout=0.5,
        holder_ttl=90,
    )
    token = sem.acquire()
    sem.release(token)
    assert recorded[0][0] == "eval"
    assert recorded[0][1][0] == 1
    assert recorded[0][1][1] == "llm:zset:test"
    assert recorded[0][1][2] == 2
    assert recorded[0][1][3] == token
    assert recorded[0][1][5] == 90
    assert recorded[1] == ("zrem", ("llm:zset:test", token))


def test_effective_holder_ttl_covers_fallback_timeout() -> None:
    from app.core.config import Settings
    from app.services.llm_concurrency import effective_holder_ttl

    settings = Settings(
        _env_file=None,
        llm_provider="openai",
        openai_timeout_seconds=60.0,
        fallback_llm_timeout_seconds=240.0,
        llm_semaphore_holder_ttl=120,
    )
    assert effective_holder_ttl(settings) >= 270


def test_acquire_exits_promptly_when_cancel_event_set() -> None:
    sem, _ = _make_semaphore(limit=1, acquire_timeout=5.0)
    sem.acquire()
    cancel = threading.Event()
    threading.Timer(0.05, cancel.set).start()
    started = time.monotonic()
    with pytest.raises(SemaphoreAcquireTimeout):
        sem.acquire(cancel_event=cancel)
    assert time.monotonic() - started < 1.0


@pytest.mark.integration
def test_real_redis_recovers_legacy_string_and_expired_zset_entries() -> None:
    sem = _test_semaphore(limit=2)
    _cleanup(sem._client)
    sem._client.set(_TEST_KEY, "2")  # legacy string counter key

    token = sem.acquire()  # script clears non-zset key before acquiring

    assert sem._client.zcard(_TEST_KEY) == 1
    sem.release(token)
    assert sem._client.zcard(_TEST_KEY) == 0
    _cleanup(sem._client)


@pytest.mark.integration
def test_real_redis_reclaims_expired_holder() -> None:
    sem = _test_semaphore(limit=1)
    _cleanup(sem._client)
    first = sem.acquire()
    # Backdate holder expiry score in ZSET to simulate TTL expiry.
    sem._client.zadd(_TEST_KEY, {first: time.time() - 10})

    second = sem.acquire()

    assert sem._client.zcard(_TEST_KEY) == 1
    assert second != first
    sem.release(second)
    _cleanup(sem._client)


@pytest.mark.integration
def test_real_redis_still_enforces_live_limit() -> None:
    sem = _test_semaphore(limit=1, acquire_timeout=0.3)
    _cleanup(sem._client)
    token = sem.acquire()

    with pytest.raises(SemaphoreAcquireTimeout):
        sem.acquire()  # holder is alive; must not over-admit

    sem.release(token)
    _cleanup(sem._client)
