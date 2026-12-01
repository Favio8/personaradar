"""Shared, fail-closed search admission and public evidence cache."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from redis import Redis
from redis.exceptions import RedisError

from app.core.config import get_settings

PREFIX = "topic-search:v2:"
ADMIT = """
local t=redis.call('TIME'); local now=t[1]+t[2]/1000000
redis.call('ZREMRANGEBYSCORE',KEYS[1],'-inf',now)
if redis.call('EXISTS',KEYS[3])==1 then return -1 end
if redis.call('EXISTS',KEYS[4])==1 then return 0 end
if tonumber(redis.call('GET',KEYS[2]) or '0')>now then return 0 end
if redis.call('ZCARD',KEYS[1])>=tonumber(ARGV[1]) then return 0 end
redis.call('ZADD',KEYS[1],now+300,ARGV[2]); redis.call('EXPIRE',KEYS[1],360)
redis.call('SET',KEYS[2],now+tonumber(ARGV[3]),'EX',math.ceil(tonumber(ARGV[3]))+60)
redis.call('SET',KEYS[4],ARGV[2],'EX',300)
return 1
"""
RELEASE = """
redis.call('ZREM',KEYS[1],ARGV[1])
if redis.call('GET',KEYS[2])==ARGV[1] then redis.call('DEL',KEYS[2]) end
"""
UNLOCK = """
if redis.call('GET',KEYS[1])==ARGV[1] then return redis.call('DEL',KEYS[1]) end
return 0
"""
COOL = """
local n=redis.call('INCR',KEYS[1]); redis.call('EXPIRE',KEYS[1],86400)
local periods={300,900,3600}; local delay=periods[math.min(n,3)]
if tonumber(ARGV[1])>0 then delay=tonumber(ARGV[1]) end
delay=math.max(delay,redis.call('TTL',KEYS[2]))
redis.call('SET',KEYS[2],'1','EX',delay)
return delay
"""


class SourceFailure(Exception):
    def __init__(self, reason: str, *, cooldown: bool = False, retry_after: int = 0):
        super().__init__(reason)
        self.cooldown = cooldown
        self.retry_after = retry_after


def retry_after_seconds(value: str | None) -> int:
    try:
        if value and value.strip().isdigit():
            return max(1, int(value))
        if value:
            return max(1, int((parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        pass
    return 0


class SearchRuntime:
    def __init__(self, client: Redis | None = None):
        self.settings = get_settings()
        self.redis = (
            client
            if client is not None
            else Redis.from_url(
                self.settings.redis_url,
                decode_responses=True,
                socket_timeout=2,
                socket_connect_timeout=2,
            )
        )
        self.deadline = time.monotonic() + self.settings.topic_search_budget_seconds
        self.requests = 0
        self.diagnostics: list[dict[str, Any]] = []

    def remaining(self) -> float:
        return max(0, self.deadline - time.monotonic())

    @contextmanager
    def source_slot(self, provider: str) -> Iterator[None]:
        """Shared admission without caching or automatic retry of paid requests."""
        token = uuid.uuid4().hex
        try:
            self._admit(provider, token)
            self.requests += 1
            yield
        finally:
            with suppress(RedisError):
                self.redis.eval(
                    RELEASE, 2, PREFIX + "active", PREFIX + self._group(provider) + ":active", token
                )

    def search(
        self,
        provider: str,
        query: str,
        kind: str,
        language: str,
        fetch: Callable[[], tuple[list[dict[str, Any]], str | None]],
        cache_variant: str = "",
    ) -> list[dict[str, Any]]:
        identity_parts = [provider, query.strip(), kind, language]
        if cache_variant:
            identity_parts.append(cache_variant)
        identity = json.dumps(identity_parts, ensure_ascii=False)
        key = PREFIX + "query:" + hashlib.sha256(identity.encode()).hexdigest()
        token = uuid.uuid4().hex
        stale: dict[str, Any] | None = None
        locked = False
        try:
            while self.remaining() > 0:
                raw = self.redis.get(key)
                stale = json.loads(raw) if raw else None
                if stale and time.time() < stale["fresh_until"]:
                    return self._cached(stale, provider, "hit")
                locked = bool(self.redis.set(key + ":lock", token, nx=True, ex=300))
                if locked:
                    break
                time.sleep(min(0.2, self.remaining()))
            if not locked:
                raise SourceFailure("检索时间预算已用完")
            # Recheck after winning a lock previously held by another process.
            raw = self.redis.get(key)
            stale = json.loads(raw) if raw else stale
            if stale and time.time() < stale["fresh_until"]:
                return self._cached(stale, provider, "hit")
            for attempt in range(2):
                self._admit(provider, token)
                try:
                    self.requests += 1
                    rows, warning = fetch()
                    if warning:
                        self.diagnostics.append({"provider": provider, "reason": warning})
                    self.redis.delete(PREFIX + provider + ":failures")
                    now = time.time()
                    for row in rows:
                        row.update(
                            provider=provider,
                            fetched_at=datetime.now(UTC).isoformat(),
                            cache_status="miss",
                        )
                    if not warning:
                        ttl = (1800 if kind == "news" else 86400) if rows else 300
                        self.redis.set(
                            key,
                            json.dumps({"rows": rows, "fresh_until": now + ttl}),
                            ex=604800 if rows else 300,
                        )
                    self.diagnostics.append(
                        {"provider": provider, "cache": "miss", "count": len(rows)}
                    )
                    return rows
                except httpx.HTTPStatusError as exc:
                    code = exc.response.status_code
                    raise SourceFailure(
                        f"来源返回 HTTP {code}",
                        cooldown=code in {403, 429},
                        retry_after=(
                            3600
                            if code == 403
                            else retry_after_seconds(exc.response.headers.get("Retry-After"))
                        ),
                    ) from exc
                except httpx.TransportError as exc:
                    if attempt == 1:
                        raise SourceFailure("来源网络连接失败") from exc
                    self.redis.eval(
                        RELEASE,
                        2,
                        PREFIX + "active",
                        PREFIX + self._group(provider) + ":active",
                        token,
                    )
            return []
        except SourceFailure as exc:
            if exc.cooldown:
                self.redis.eval(
                    COOL,
                    2,
                    PREFIX + provider + ":failures",
                    PREFIX + self._group(provider) + ":cool",
                    exc.retry_after,
                )
            self.diagnostics.append({"provider": provider, "reason": str(exc)})
            return self._cached(stale, provider, "stale") if stale and stale["rows"] else []
        except RedisError:
            self.diagnostics.append({"provider": provider, "reason": "共享调度不可用，已暂停检索"})
            return []
        except (ValueError, TypeError, KeyError):
            self.diagnostics.append({"provider": provider, "reason": "来源响应解析失败"})
            return self._cached(stale, provider, "stale") if stale and stale.get("rows") else []
        finally:
            with suppress(RedisError):
                self.redis.eval(
                    RELEASE, 2, PREFIX + "active", PREFIX + self._group(provider) + ":active", token
                )
            if locked:
                with suppress(RedisError):
                    self.redis.eval(UNLOCK, 1, key + ":lock", token)

    @staticmethod
    def _group(provider: str) -> str:
        return "duckduckgo" if provider.startswith("duckduckgo") else provider

    def _cached(self, entry: dict[str, Any], provider: str, state: str) -> list[dict[str, Any]]:
        self.diagnostics.append({"provider": provider, "cache": state, "count": len(entry["rows"])})
        return [{**r, "cache_status": state} for r in entry["rows"]]

    def _admit(self, provider: str, token: str) -> None:
        group = self._group(provider)
        intervals = {
            "tencent": self.settings.topic_tencent_interval,
            "duckduckgo": self.settings.topic_ddg_interval,
            "brave": self.settings.topic_brave_interval,
            "crossref": self.settings.topic_crossref_interval,
            "google-news-rss": self.settings.topic_news_interval,
        }
        while self.remaining() > 0:
            if self.requests >= self.settings.topic_search_max_requests:
                raise SourceFailure("来源请求预算已用完")
            result = self.redis.eval(
                ADMIT,
                4,
                PREFIX + "active",
                PREFIX + group + ":next",
                PREFIX + group + ":cool",
                PREFIX + group + ":active",
                self.settings.topic_search_concurrency,
                token,
                intervals.get(group, 10),
            )
            if result == 1:
                return
            if result == -1:
                raise SourceFailure("来源正在冷却，稍后自动探测恢复")
            time.sleep(min(0.2, self.remaining()))
        raise SourceFailure("检索时间预算已用完")
