"""Durable request admission and leased, provider-isolated query caching."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models_paper_insights import PaperDailyUsage, PaperQueryCache


class PaperWorkPaused(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def fingerprint(value: Any) -> str:
    body = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def reserve_request(
    session: Session, purpose: str, limit: int, *, utc: bool = False, commit: bool = True
) -> None:
    day = datetime.now(UTC if utc else ZoneInfo("Asia/Shanghai")).date()
    count = session.scalar(
        insert(PaperDailyUsage)
        .values(purpose=purpose, usage_date=day, count=1)
        .on_conflict_do_update(
            constraint="uq_paper_usage_day",
            set_={"count": PaperDailyUsage.count + 1},
            where=PaperDailyUsage.count < limit if limit > 0 else None,
        )
        .returning(PaperDailyUsage.count)
    )
    if commit:
        session.commit()
    if count is None:
        raise PaperWorkPaused("budget_paused", "今日调用预算已用完，等待下一预算窗口")


def cached_query(
    session: Session,
    key_parts: dict[str, Any],
    fetch: Callable[[], dict[str, Any]],
    *,
    hours: int = 24,
) -> dict[str, Any]:
    key = fingerprint(key_parts)
    now = datetime.now(UTC)
    row = session.get(PaperQueryCache, key, populate_existing=True)
    if row is not None and row.status == "ready" and row.expires_at > now:
        return {**row.payload, "cache_reused": True}
    owner = str(uuid4())
    claimed = session.scalar(
        insert(PaperQueryCache)
        .values(
            key=key,
            owner=owner,
            status="fetching",
            payload={},
            expires_at=now + timedelta(minutes=10),
        )
        .on_conflict_do_update(
            index_elements=[PaperQueryCache.key],
            set_={"owner": owner, "status": "fetching", "expires_at": now + timedelta(minutes=10)},
            where=PaperQueryCache.expires_at <= now,
        )
        .returning(PaperQueryCache.owner)
    )
    session.commit()
    if claimed != owner:
        raise PaperWorkPaused("query_in_flight", "同一查询正在执行或处于来源冷却窗口")
    try:
        payload = fetch()
    except Exception as exc:
        session.rollback()
        unknown = getattr(exc, "reason", None) == "unknown"
        session.execute(
            update(PaperQueryCache)
            .where(PaperQueryCache.key == key, PaperQueryCache.owner == owner)
            .values(
                status="unknown" if unknown else "failed",
                # Leave room for PostgreSQL clients in positive UTC offsets.
                expires_at=datetime(9999, 1, 1, tzinfo=UTC)
                if unknown
                else datetime.now(UTC) + timedelta(minutes=1),
            )
        )
        session.commit()
        raise
    session.execute(
        update(PaperQueryCache)
        .where(PaperQueryCache.key == key, PaperQueryCache.owner == owner)
        .values(status="ready", payload=payload, expires_at=now + timedelta(hours=hours))
    )
    session.commit()
    return {**payload, "cache_reused": False}
