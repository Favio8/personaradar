from app.services.rate_limiter import SlidingWindowLimiter


class FakeRedis:
    def __init__(self) -> None:
        self._zsets: dict[str, dict[str, float]] = {}
        self.expired: list[tuple[str, int]] = []

    def pipeline(self) -> "FakePipeline":
        return FakePipeline(self)

    def zremrangebyscore(self, key: str, min_score: float, max_score: float) -> int:
        zset = self._zsets.setdefault(key, {})
        remove = [m for m, s in zset.items() if min_score <= s <= max_score]
        for member in remove:
            del zset[member]
        return len(remove)

    def zcard(self, key: str) -> int:
        return len(self._zsets.get(key, {}))

    def zrange(self, key: str, start: int, end: int, withscores: bool = False):
        items = sorted(self._zsets.get(key, {}).items(), key=lambda item: item[1])
        sliced = items[start:] if end == -1 else items[start : end + 1]
        if withscores:
            return sliced
        return [member for member, _ in sliced]

    def zadd(self, key: str, mapping: dict[str, float]) -> int:
        zset = self._zsets.setdefault(key, {})
        zset.update(mapping)
        return len(mapping)

    def expire(self, key: str, seconds: int) -> bool:
        self.expired.append((key, seconds))
        return True


class FakePipeline:
    def __init__(self, redis: FakeRedis) -> None:
        self.redis = redis
        self._ops: list[tuple] = []

    def zremrangebyscore(self, key: str, min_score: float, max_score: float) -> "FakePipeline":
        self._ops.append(("zremrangebyscore", key, min_score, max_score))
        return self

    def zcard(self, key: str) -> "FakePipeline":
        self._ops.append(("zcard", key))
        return self

    def zrange(self, key: str, start: int, end: int, withscores: bool = False) -> "FakePipeline":
        self._ops.append(("zrange", key, start, end, withscores))
        return self

    def zadd(self, key: str, mapping: dict[str, float]) -> "FakePipeline":
        self._ops.append(("zadd", key, mapping))
        return self

    def expire(self, key: str, seconds: int) -> "FakePipeline":
        self._ops.append(("expire", key, seconds))
        return self

    def execute(self) -> list[object]:
        results: list[object] = []
        for op in self._ops:
            name = op[0]
            if name == "zremrangebyscore":
                results.append(self.redis.zremrangebyscore(op[1], op[2], op[3]))
            elif name == "zcard":
                results.append(self.redis.zcard(op[1]))
            elif name == "zrange":
                results.append(self.redis.zrange(op[1], op[2], op[3], withscores=op[4]))
            elif name == "zadd":
                results.append(self.redis.zadd(op[1], op[2]))
            elif name == "expire":
                results.append(self.redis.expire(op[1], op[2]))
        self._ops.clear()
        return results


def test_limiter_allows_first_then_blocks() -> None:
    limiter = SlidingWindowLimiter(FakeRedis(), window=300, max_req=1)  # type: ignore[arg-type]
    ok, wait = limiter.allow("chat:a")
    assert ok is True
    assert wait == 0
    ok2, wait2 = limiter.allow("chat:a")
    assert ok2 is False
    assert wait2 >= 1


def test_limiter_separate_keys_independent() -> None:
    redis = FakeRedis()
    limiter = SlidingWindowLimiter(redis, window=60, max_req=1)  # type: ignore[arg-type]
    assert limiter.allow("chat:a")[0] is True
    assert limiter.allow("chat:b")[0] is True


def test_limiter_fallback_uses_caller_window_for_ttl() -> None:
    redis = FakeRedis()
    limiter = SlidingWindowLimiter(redis, window=300, max_req=1)  # type: ignore[arg-type]
    assert limiter.allow("chat:custom", window=900) == (True, 0)
    assert redis.expired[-1] == ("rate_limit:chat:custom", 1800)

    # Minimum TTL floor of 60s even for tiny windows.
    assert limiter.allow("chat:short", window=5) == (True, 0)
    assert redis.expired[-1] == ("rate_limit:chat:short", 60)


def test_limiter_uses_atomic_lua_eval_with_caller_window_and_ttl() -> None:
    calls: list[tuple[object, ...]] = []

    class EvalRedis:
        def __init__(self) -> None:
            self._entries: dict[str, list[float]] = {}

        def eval(
            self,
            script: str,
            numkeys: int,
            rk: str,
            now: float,
            win: int,
            max_req: int,
            member: str,
            ttl: int,
        ) -> list[int]:
            calls.append((script, numkeys, rk, now, win, max_req, member, ttl))
            bucket = [s for s in self._entries.get(rk, []) if s > now - win]
            if len(bucket) >= max_req:
                wait = max(int(win - (now - min(bucket))), 1)
                self._entries[rk] = bucket
                return [0, wait]
            bucket.append(now)
            self._entries[rk] = bucket
            return [1, 0]

    redis = EvalRedis()
    limiter = SlidingWindowLimiter(redis, window=300, max_req=1)  # type: ignore[arg-type]
    assert limiter.allow("chat:lua", window=1200) == (True, 0)
    assert len(calls) == 1
    assert calls[0][1] == 1
    assert calls[0][2] == "rate_limit:chat:lua"
    assert calls[0][4] == 1200
    assert calls[0][5] == 1
    assert calls[0][7] == 2400

    allowed, wait = limiter.allow("chat:lua", window=1200)
    assert allowed is False
    assert wait >= 1190
