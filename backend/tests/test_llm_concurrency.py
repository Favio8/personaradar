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
    for key in client.scan_iter(f"{_TEST_KEY}:holder:*"):
        client.delete(key)


def _test_semaphore(limit: int, acquire_timeout: float = 0.5) -> RedisSemaphore:
    return RedisSemaphore(
        redis_url=_TEST_REDIS_URL,
        key=_TEST_KEY,
        limit=limit,
        acquire_timeout=acquire_timeout,
        holder_ttl=60,
    )


@pytest.mark.integration
def test_real_redis_recovers_fully_leaked_counter() -> None:
    sem = _test_semaphore(limit=2)
    _cleanup(sem._client)
    sem._client.set(_TEST_KEY, "2")  # leaked to the limit, zero live holders

    token = sem.acquire()  # the recount must heal before acquiring

    assert sem._client.get(_TEST_KEY) == "1"
    sem.release(token)
    assert sem._client.get(_TEST_KEY) == "0"
    _cleanup(sem._client)


@pytest.mark.integration
def test_real_redis_reclaims_expired_holder() -> None:
    sem = _test_semaphore(limit=1)
    _cleanup(sem._client)
    first = sem.acquire()
    sem._client.delete(f"{_TEST_KEY}:holder:{first}")  # simulate TTL expiry

    second = sem.acquire()  # the pre-fix code raised SemaphoreAcquireTimeout here

    assert sem._client.get(_TEST_KEY) == "1"
    assert second != first
    sem.release(second)
    _cleanup(sem._client)


@pytest.mark.integration
def test_real_redis_still_enforces_live_limit() -> None:
    sem = _test_semaphore(limit=1, acquire_timeout=0.3)
    _cleanup(sem._client)
    token = sem.acquire()

    with pytest.raises(SemaphoreAcquireTimeout):
        sem.acquire()  # holder is alive; the recount must not over-admit

    sem.release(token)
    _cleanup(sem._client)
