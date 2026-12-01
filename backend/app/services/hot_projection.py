"""Database projections of visible RSS evidence; reads never call a model or HTTP."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import (
    ContentFact,
    HotDelivery,
    HotEventHourly,
    HotFeedCheckpoint,
    HotObservation,
    HotPublisherFirstSeen,
    HotRankingSnapshot,
    NewsFeed,
    NewsItem,
    SourceNotice,
)
from app.services.aihot import _parse_dt, content_hash, is_aihot_feed_url, normalize_category
from app.services.content_events import (
    ContentRecord,
    canonical_content_url,
    group_with_llm,
    persist_fact_groups,
)
from app.services.hot_rankings import (
    RULE_VERSION,
    Observation,
    _aware,
    compute_event_heat,
    heat_index,
    latest_publishers,
    rank_events,
    resolve_publisher,
    rule_fingerprint,
    scope_hash,
)
from app.services.news_feeds import effective_feed_ids_for_open_id, load_official_feeds
from app.services.safe_http import safe_article_url
from app.services.source_notices import evidence_status


def visible_hot_scope(session: Session, open_id: str | None = None) -> list[int]:
    if open_id is None:
        return [f.id for f in load_official_feeds(session, enabled_only=True)]
    allowed = effective_feed_ids_for_open_id(session, open_id)
    return sorted(
        session.scalars(
            select(NewsFeed.id).where(
                NewsFeed.id.in_(allowed or [-1]),
                NewsFeed.enabled.is_(True),
            )
        )
    )


def input_version(session: Session, feeds: list[int], settings: Settings) -> str:
    # Includes unprocessed corrections so a stale observation cannot serve old content.
    rows = session.execute(
        select(
            NewsItem.id,
            NewsItem.content_hash,
            NewsItem.event_fact_id,
            NewsItem.hot_processed_hash,
            NewsItem.original_url,
            NewsItem.published_at,
        )
        .where(NewsItem.feed_id.in_(feeds or [-1]))
        .order_by(NewsItem.id)
    ).all()
    states = session.execute(
        select(
            NewsFeed.id,
            NewsFeed.enabled,
            NewsFeed.url,
            NewsFeed.last_success_at,
            NewsFeed.fetch_failures,
        )
        .where(NewsFeed.id.in_(feeds or [-1]))
        .order_by(NewsFeed.id)
    ).all()
    notices = session.execute(
        select(SourceNotice.id, SourceNotice.updated_at).order_by(SourceNotice.id)
    ).all()
    payload = [
        list(map(tuple, rows)),
        list(map(tuple, states)),
        list(map(tuple, notices)),
        rule_fingerprint(settings.hot_publisher_aliases),
    ]
    return hashlib.sha256(json.dumps(payload, default=str).encode()).hexdigest()


def load_observations(
    session: Session,
    feeds: list[int],
    now: datetime,
    category: str = "all",
    *,
    item_ids: list[int] | None = None,
    event_id: str | None = None,
    event_ids: list[str] | None = None,
    settings: Settings | None = None,
) -> list[Observation]:
    settings = settings or get_settings()
    query = (
        select(HotObservation, ContentFact.event_id, NewsItem)
        .join(ContentFact, ContentFact.id == HotObservation.fact_id)
        .join(NewsItem, NewsItem.id == HotObservation.news_item_id)
        .join(NewsFeed, NewsFeed.id == HotObservation.feed_id)
        .where(
            HotObservation.feed_id.in_(feeds or [-1]),
            NewsFeed.enabled.is_(True),
            HotObservation.eligible.is_(True),
            HotObservation.source_at > now - timedelta(days=7),
            HotObservation.source_at <= now,
        )
    )
    if category != "all":
        query = query.where(HotObservation.category == category)
    if item_ids is not None:
        query = query.where(HotObservation.news_item_id.in_(item_ids or [-1]))
    if event_id is not None:
        query = query.where(ContentFact.event_id == event_id)
    if event_ids is not None:
        query = query.where(ContentFact.event_id.in_(event_ids or [""]))
    rows = session.execute(query).all()
    external_ids = {str((item.raw or {}).get("provider_item_id") or "") for _, _, item in rows}
    notices = {
        (n.provider, n.external_id): n
        for n in session.scalars(
            select(SourceNotice).where(
                SourceNotice.external_kind == "item",
                SourceNotice.external_id.in_(external_ids or [""]),
            )
        )
    }
    result = []
    from app.services.aihot import _parse_dt

    for observation, event, item in rows:
        raw = item.raw or {}
        provider = str(raw.get("provider") or "")
        notice = notices.get((provider, str(raw.get("provider_item_id") or "")))
        if (
            raw.get("withdrawn")
            or raw.get("correction_pending")
            or evidence_status(
                notice,
                content_hash=item.content_hash,
                fetched_at=_parse_dt(str(raw.get("fetched_at") or "")),
            )
            != "valid"
            or observation.content_hash != item.content_hash
        ):
            continue
        url = safe_article_url(item.url)
        if not url or observation.source_at is None:
            continue
        result.append(
            Observation(
                event_id=event,
                publisher_key=resolve_publisher(
                    item.original_url or item.url, settings.hot_publisher_aliases
                ),
                source_at=observation.source_at,
                canonical_key=observation.canonical_key,
                title=item.title,
                summary=item.summary_zh or item.summary,
                category=observation.category,
                item_id=item.id,
                fact_id=observation.fact_id or "",
                feed_id=item.feed_id,
                url=url,
                original_url=safe_article_url(item.original_url or ""),
                source_name=observation.source_name,
                provider=provider,
            )
        )
    return result


def group_observations(rows: list[Observation], query: str = "") -> dict[str, list[Observation]]:
    grouped: dict[str, list[Observation]] = {}
    for row in rows:
        grouped.setdefault(row.event_id, []).append(row)
    if query:
        needle = query.strip().casefold()
        grouped = {
            key: values
            for key, values in grouped.items()
            if any(needle in f"{r.title}\n{r.summary}".casefold() for r in values)
        }
    return grouped


def record_checkpoints(session: Session, settings: Settings, now: datetime) -> int:
    slot = now.replace(minute=now.minute // 15 * 15, second=0, microsecond=0)
    fingerprint = rule_fingerprint(settings.hot_publisher_aliases)
    feeds = list(session.scalars(select(NewsFeed).where(NewsFeed.enabled.is_(True))))
    pending = {
        int(feed_id): int(count)
        for feed_id, count in session.execute(
            select(NewsItem.feed_id, func.count())
            .where(
                or_(
                    NewsItem.hot_processed_hash.is_(None),
                    NewsItem.hot_processed_hash != NewsItem.content_hash,
                ),
                NewsItem.published_at > now - timedelta(days=7),
            )
            .group_by(NewsItem.feed_id)
        ).all()
    }
    for feed in feeds:
        interval = max(
            settings.ingest_interval_minutes,
            settings.aihot_rss_min_interval_minutes if is_aihot_feed_url(feed.url) else 0,
        )
        healthy = bool(
            feed.last_success_at
            and _aware(feed.last_success_at) <= now
            and now - _aware(feed.last_success_at) <= timedelta(minutes=max(3 * interval, 90))
        )
        session.execute(
            insert(HotFeedCheckpoint)
            .values(
                feed_id=feed.id,
                slot_at=slot,
                last_success_at=feed.last_success_at,
                effective_interval_minutes=interval,
                healthy=healthy,
                pending_items=pending.get(feed.id, 0),
                reason=None if healthy else "collection_lag",
                rule_fingerprint=fingerprint,
            )
            .on_conflict_do_nothing(constraint="uq_hot_feed_checkpoint")
        )
    return len(feeds)


def checkpoint_map(
    session: Session, feeds: list[int], settings: Settings, now: datetime
) -> dict[tuple[int, datetime], bool]:
    rows = session.scalars(
        select(HotFeedCheckpoint).where(
            HotFeedCheckpoint.feed_id.in_(feeds or [-1]),
            HotFeedCheckpoint.slot_at >= now - timedelta(hours=31),
            HotFeedCheckpoint.slot_at <= now,
            HotFeedCheckpoint.rule_fingerprint == rule_fingerprint(settings.hot_publisher_aliases),
        )
    )
    return {(r.feed_id, _aware(r.slot_at)): r.healthy and r.pending_items == 0 for r in rows}


def coverage_complete(
    checkpoints: dict[tuple[int, datetime], bool],
    feeds: list[int],
    moment: datetime,
    hours: int = 6,
) -> bool:
    if not feeds:
        return False
    end = moment.replace(minute=moment.minute // 15 * 15, second=0, microsecond=0)
    return all(
        checkpoints.get((feed, end - timedelta(minutes=15 * step)), False)
        for feed in feeds
        for step in range(hours * 4 + 1)
    )


def collection_error_code(error: str | None) -> str | None:
    """Public diagnostics never include upstream URLs, DNS addresses or credentials."""
    if not error:
        return None
    value = error.lower()
    for token, code in (
        ("429", "rate_limited"),
        ("403", "upstream_denied"),
        ("404", "feed_unavailable"),
        ("timeout", "timeout"),
        ("timed out", "timeout"),
        ("dns", "network"),
        ("resolve", "network"),
        ("ssrf", "address_rejected"),
        ("non-public", "address_rejected"),
        ("ssl", "tls"),
        ("certificate", "tls"),
    ):
        if token in value:
            return code
    return "collection_failed"


def empty_ranking_reason(coverage: dict[str, Any], filtered: bool) -> tuple[str, str]:
    if coverage.get("pending_items", 0):
        return "processing", "内容正在整理，完成后将重新计算热点"
    if coverage.get("lagging", 0):
        return "collection_incomplete", "采集覆盖不足，尚不能据此判断没有热点；请查看来源采集状态"
    if filtered:
        return "filter_empty", "当前筛选没有匹配的热点，可清除分类或关键词查看"
    if not coverage.get("diagnostics", {}).get("recent_reports", 0):
        return "no_recent_reports", "近期未采集到 48 小时内的报道，暂无可计算的热点"
    return "insufficient_publishers", "当前已采集事件均不足两家独立来源，暂未形成合格热点"


def coverage_data(
    session: Session, feeds: list[int], settings: Settings, now: datetime
) -> dict[str, Any]:
    rows = list(session.scalars(select(NewsFeed).where(NewsFeed.id.in_(feeds or [-1]))))
    details = []
    for feed in rows:
        interval = max(
            settings.ingest_interval_minutes,
            settings.aihot_rss_min_interval_minutes if is_aihot_feed_url(feed.url) else 0,
        )
        healthy = bool(
            feed.last_success_at
            and now - _aware(feed.last_success_at) <= timedelta(minutes=max(3 * interval, 90))
        )
        details.append(
            {
                "feed_id": feed.id,
                "name": feed.name,
                "healthy": healthy,
                "status": "failed"
                if feed.last_error
                else (
                    "healthy" if healthy else "stale" if feed.last_success_at else "never_collected"
                ),
                "error_code": collection_error_code(feed.last_error),
                "last_checked_at": feed.last_fetched_at.isoformat()
                if feed.last_fetched_at
                else None,
                "last_success_at": feed.last_success_at.isoformat()
                if feed.last_success_at
                else None,
            }
        )
    pending = (
        session.scalar(
            select(func.count())
            .select_from(NewsItem)
            .where(
                NewsItem.feed_id.in_(feeds or [-1]),
                NewsItem.published_at > now - timedelta(days=7),
                or_(
                    NewsItem.hot_processed_hash.is_(None),
                    NewsItem.hot_processed_hash != NewsItem.content_hash,
                ),
            )
        )
        or 0
    )
    healthy_count = sum(bool(d["healthy"]) for d in details)
    return {
        "feeds": len(rows),
        "healthy": healthy_count,
        "lagging": len(rows) - healthy_count,
        "pending_items": pending,
        "details": details,
        "note": "基于本系统已收集且你可见的资讯计算；来源返回有限条目，历史覆盖可能不完整",
    }


def build_hot_ranking(
    session: Session,
    feeds: list[int],
    settings: Settings,
    *,
    category: str = "all",
    query: str = "",
    now: datetime | None = None,
) -> HotRankingSnapshot:
    now = now or datetime.now(UTC)
    fingerprint = rule_fingerprint(settings.hot_publisher_aliases)
    version = input_version(session, feeds, settings)
    scope = scope_hash(feeds, category, query)
    all_rows = load_observations(session, feeds, now, settings=settings)
    grouped = group_observations(
        [r for r in all_rows if category == "all" or r.category == category], query
    )
    checkpoints = checkpoint_map(session, feeds, settings, now)
    coverage = coverage_data(session, feeds, settings, now)
    recent_groups = group_observations(
        [r for r in all_rows if now - timedelta(hours=48) < r.source_at <= now]
    )
    coverage["diagnostics"] = {
        "recent_reports": session.scalar(
            select(func.count())
            .select_from(NewsItem)
            .where(
                NewsItem.feed_id.in_(feeds or [-1]),
                NewsItem.published_at > now - timedelta(hours=48),
                NewsItem.published_at <= now,
            )
        )
        or 0,
        "events": len(recent_groups),
        "qualified_events": sum(
            len(latest_publishers(rows, now)) >= 2 for rows in recent_groups.values()
        ),
    }
    comparable = (
        coverage_complete(checkpoints, feeds, now)
        and not coverage["lagging"]
        and not coverage["pending_items"]
    )
    previous = {
        key: compute_event_heat(rows, now - timedelta(hours=6)) for key, rows in grouped.items()
    }
    prior = session.scalar(
        select(HotRankingSnapshot)
        .where(
            HotRankingSnapshot.scope_hash == scope,
            HotRankingSnapshot.rule_fingerprint == fingerprint,
            HotRankingSnapshot.computed_at <= now - timedelta(hours=6),
            HotRankingSnapshot.computed_at > now - timedelta(hours=6, minutes=16),
        )
        .order_by(HotRankingSnapshot.computed_at.desc())
        .limit(1)
    )
    prior_ranks = (
        {str(e["event_id"]): int(str(e["rank"])) for e in prior.entries} if prior else None
    )
    first_seen = list(
        session.scalars(
            select(HotPublisherFirstSeen).where(
                HotPublisherFirstSeen.feed_id.in_(feeds or [-1]),
                HotPublisherFirstSeen.event_id.in_(list(grouped) or [""]),
            )
        )
    )
    first_by_publisher: dict[tuple[str, str], tuple[datetime, bool]] = {}
    for row in first_seen:
        key = (row.event_id, row.publisher_key)
        stamp = _aware(row.first_observed_at)
        old = first_by_publisher.get(key)
        first_by_publisher[key] = (
            min(stamp, old[0]) if old else stamp,
            row.bootstrap or bool(old and old[1]),
        )
    active_publishers = {event: latest_publishers(rows, now) for event, rows in grouped.items()}
    new_counts = {
        event: sum(
            e == event
            and publisher in active_publishers[event]
            and not bootstrap
            and now - timedelta(hours=6) < stamp <= now
            for (e, publisher), (stamp, bootstrap) in first_by_publisher.items()
        )
        for event in grouped
    }
    entries = rank_events(
        grouped,
        now,
        previous=previous,
        previous_ranks=prior_ranks,
        comparable=comparable,
        new_publisher_counts=new_counts,
    )
    # Snapshots contain identities and numerical values only, never title/summary copies.
    numerical = [
        {k: v for k, v in row.items() if k not in {"title", "summary", "category"}}
        for row in entries
    ]
    slot = now.replace(minute=now.minute // 15 * 15, second=0, microsecond=0)
    session.execute(
        insert(HotRankingSnapshot)
        .values(
            scope_hash=scope,
            feed_ids=feeds,
            filter={"category": category, "q": query},
            slot_at=slot,
            computed_at=now,
            rule_fingerprint=fingerprint,
            input_version=version,
            entries=numerical,
            coverage=coverage,
            status="complete"
            if not coverage["lagging"] and not coverage["pending_items"]
            else "partial",
        )
        .on_conflict_do_update(
            constraint="uq_hot_ranking_snapshot",
            set_={
                "computed_at": now,
                "entries": numerical,
                "coverage": coverage,
                "status": "complete"
                if not coverage["lagging"] and not coverage["pending_items"]
                else "partial",
            },
        )
    )
    snapshot_hourly(
        session,
        feeds,
        settings,
        now=now,
        category=category,
        query=query,
        grouped=grouped,
        checkpoints=checkpoints,
        version=version,
    )
    session.flush()
    snapshot = session.scalar(
        select(HotRankingSnapshot)
        .where(
            HotRankingSnapshot.scope_hash == scope,
            HotRankingSnapshot.slot_at == slot,
            HotRankingSnapshot.rule_fingerprint == fingerprint,
            HotRankingSnapshot.input_version == version,
        )
        .execution_options(populate_existing=True)
    )
    assert snapshot is not None
    return snapshot


def snapshot_hourly(
    session: Session,
    feeds: list[int],
    settings: Settings,
    *,
    now: datetime,
    category: str = "all",
    query: str = "",
    grouped: dict[str, list[Observation]] | None = None,
    checkpoints: dict[tuple[int, datetime], bool] | None = None,
    version: str | None = None,
) -> int:
    grouped = (
        grouped
        if grouped is not None
        else group_observations(
            load_observations(session, feeds, now, category, settings=settings), query
        )
    )
    checkpoints = (
        checkpoints if checkpoints is not None else checkpoint_map(session, feeds, settings, now)
    )
    version = version or input_version(session, feeds, settings)
    fingerprint = rule_fingerprint(settings.hot_publisher_aliases)
    scope = scope_hash(feeds, category, query)
    end = now.replace(minute=0, second=0, microsecond=0)
    values = []
    for event, rows in grouped.items():
        for offset in range(24, -1, -1):
            hour = end - timedelta(hours=offset)
            complete = coverage_complete(checkpoints, feeds, hour)
            raw = compute_event_heat(rows, hour)
            values.append(
                {
                    "scope_hash": scope,
                    "event_id": event,
                    "hour_at": hour,
                    "rule_fingerprint": fingerprint,
                    "input_version": version,
                    "heat_raw": float(raw) if complete else None,
                    "heat_index": float(heat_index(raw)) if complete else None,
                    "source_count": len(latest_publishers(rows, hour)),
                    "complete": complete,
                    "reason": None if complete else "history_incomplete",
                }
            )
    for offset in range(0, len(values), 500):
        session.execute(
            insert(HotEventHourly)
            .values(values[offset : offset + 500])
            .on_conflict_do_nothing(constraint="uq_hot_event_hourly")
        )
    return len(values)


def serialize_report(row: Observation) -> dict[str, Any]:
    return {
        "news_item_id": row.item_id,
        "fact_id": row.fact_id,
        "title": row.title,
        "summary": row.summary,
        "url": row.url,
        "original_url": row.original_url,
        "source_name": row.source_name,
        "publisher_key": row.publisher_key,
        "source_at": row.source_at.isoformat(),
        "provider": row.provider,
        "category": row.category,
    }


def hydrate_snapshot(
    session: Session, snapshot: HotRankingSnapshot, settings: Settings, now: datetime
) -> dict[str, Any]:
    category = str(snapshot.filter.get("category") or "all")
    grouped = group_observations(
        load_observations(
            session,
            snapshot.feed_ids,
            now,
            category,
            event_ids=[str(e["event_id"]) for e in snapshot.entries],
            settings=settings,
        ),
        str(snapshot.filter.get("q") or ""),
    )
    points = hourly_points(
        session, snapshot.scope_hash, snapshot.input_version, snapshot.rule_fingerprint, now
    )
    entries = []
    for entry in snapshot.entries:
        event = str(entry["event_id"])
        rows = grouped.get(event, [])
        if not rows:
            continue
        representative = next(
            (r for r in rows if r.item_id == entry["representative_item_id"]), None
        )
        if representative is None:
            continue
        entries.append(
            {
                **entry,
                "title": representative.title,
                "summary": representative.summary[:180],
                "category": representative.category,
                "representative": serialize_report(representative),
                "links": [serialize_report(r) for r in rows],
                "spark": [p["heat_index"] for p in points.get(event, [])],
            }
        )
    stale = now - _aware(snapshot.computed_at) > timedelta(
        minutes=settings.hot_ranking_stale_minutes
    )
    empty_code, empty_reason = empty_ranking_reason(
        snapshot.coverage,
        bool(snapshot.filter.get("q") or snapshot.filter.get("category", "all") != "all"),
    )
    return {
        "snapshot_id": snapshot.id,
        "computed_at": snapshot.computed_at.isoformat(),
        "rule_version": RULE_VERSION,
        "coverage": snapshot.coverage,
        "stale": stale,
        "partial": snapshot.status != "complete",
        "entries": entries,
        "empty_code": "" if entries else empty_code,
        "empty_reason": "" if entries else empty_reason,
    }


def hourly_points(
    session: Session,
    scope: str,
    version: str,
    fingerprint: str,
    now: datetime,
    event_id: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    end = now.replace(minute=0, second=0, microsecond=0)
    query = (
        select(HotEventHourly)
        .where(
            HotEventHourly.scope_hash == scope,
            HotEventHourly.input_version == version,
            HotEventHourly.rule_fingerprint == fingerprint,
            HotEventHourly.hour_at >= end - timedelta(hours=24),
            HotEventHourly.hour_at <= end,
        )
        .order_by(HotEventHourly.hour_at)
    )
    if event_id:
        query = query.where(HotEventHourly.event_id == event_id)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in session.scalars(query):
        grouped.setdefault(row.event_id, []).append(
            {
                "hour_at": row.hour_at.isoformat(),
                "heat_index": float(row.heat_index)
                if row.complete and row.heat_index is not None
                else None,
                "complete": row.complete,
                "reason": row.reason,
            }
        )
    return grouped


def load_hot_event(
    session: Session,
    event_id: str,
    feeds: list[int],
    settings: Settings,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    now = now or datetime.now(UTC)
    rows = load_observations(session, feeds, now, event_id=event_id, settings=settings)
    if not rows:
        return None
    rows.sort(key=lambda r: r.source_at, reverse=True)
    facts: dict[str, list[Observation]] = {}
    for row in rows:
        facts.setdefault(row.fact_id, []).append(row)
    version = input_version(session, feeds, settings)
    scope = scope_hash(feeds, "all", "")
    fingerprint = rule_fingerprint(settings.hot_publisher_aliases)
    points = hourly_points(session, scope, version, fingerprint, now, event_id).get(event_id, [])
    if not points:
        end = now.replace(minute=0, second=0, microsecond=0)
        points = [
            {
                "hour_at": (end - timedelta(hours=h)).isoformat(),
                "heat_index": None,
                "complete": False,
                "reason": "history_incomplete",
            }
            for h in range(24, -1, -1)
        ]
    publishers = latest_publishers(rows, now)
    latest_snapshot = session.scalar(
        select(HotRankingSnapshot)
        .where(
            HotRankingSnapshot.scope_hash == scope,
            HotRankingSnapshot.input_version == version,
            HotRankingSnapshot.rule_fingerprint == fingerprint,
        )
        .order_by(HotRankingSnapshot.computed_at.desc())
        .limit(1)
    )
    current = latest_snapshot.entries if latest_snapshot is not None else []
    return {
        "event_id": event_id,
        "title": rows[0].title,
        "rule_version": RULE_VERSION,
        "summary": "\n".join(values[0].summary[:180] for values in list(facts.values())[:3]),
        "first_report_at": min(r.source_at for r in rows).isoformat(),
        "latest_at": rows[0].source_at.isoformat(),
        "currently_ranked": any(row["event_id"] == event_id for row in current[:10]),
        "heat_index": str(heat_index(compute_event_heat(rows, now))),
        "facts": [
            {
                "fact_id": key,
                "summary": values[0].summary,
                "reports": [serialize_report(r) for r in values],
            }
            for key, values in facts.items()
        ],
        "reports": [serialize_report(r) for r in rows],
        "hourly_points": points,
        "contributions": [
            {
                "publisher_key": p,
                "source_at": stamp.isoformat(),
                "contribution": str(
                    heat_index(Decimal(2) ** Decimal(str(-(now - stamp).total_seconds() / 86400)))
                ),
            }
            for p, stamp in publishers.items()
        ],
        "coverage": coverage_data(session, feeds, settings, now),
    }


def invalidate_hot_scopes(session: Session, feed_ids: list[int] | None = None) -> None:
    # Input fingerprints enforce correctness even if no cached scope currently exists.
    query = select(HotRankingSnapshot)
    for snapshot in session.scalars(query):
        if feed_ids is None or set(snapshot.feed_ids) & set(feed_ids):
            snapshot.status = "invalidated"


def cleanup_history(session: Session, now: datetime) -> int:
    total = 0
    for model, column in (
        (HotFeedCheckpoint, HotFeedCheckpoint.slot_at),
        (HotEventHourly, HotEventHourly.hour_at),
        (HotRankingSnapshot, HotRankingSnapshot.computed_at),
        (HotObservation, HotObservation.source_at),
    ):
        result = session.execute(delete(model).where(column < now - timedelta(days=30)))
        total += int(getattr(result, "rowcount", 0) or 0)
    deliveries = session.scalars(
        select(HotDelivery)
        .where(
            HotDelivery.status.in_(["sent", "failed", "cancelled", "unknown"]),
            HotDelivery.created_at < now - timedelta(days=7),
        )
        .with_for_update(skip_locked=True)
    )
    for delivery in deliveries:
        delivery.card_snapshot = {}
        if _aware(delivery.created_at) < now - timedelta(days=90) and delivery.status != "unknown":
            session.delete(delivery)
    return total


def prepare_observations(
    session: Session,
    settings: Settings,
    now: datetime | None = None,
    *,
    llm: Any = None,
    cache: Any = None,
) -> int:
    now = now or datetime.now(UTC)
    rows = list(
        session.execute(
            select(NewsItem, NewsFeed)
            .join(NewsFeed, NewsFeed.id == NewsItem.feed_id)
            .where(
                NewsFeed.enabled.is_(True),
                NewsItem.published_at > now - timedelta(days=7),
                or_(
                    NewsItem.hot_processed_hash.is_(None),
                    NewsItem.hot_processed_hash != NewsItem.content_hash,
                ),
            )
            .order_by(NewsItem.id)
            .limit(settings.hot_ranking_batch_size)
        )
    )
    if not rows:
        return 0
    # Include recent already-grouped representatives so later publishers join the existing event.
    context = list(
        session.execute(
            select(NewsItem, NewsFeed)
            .join(NewsFeed, NewsFeed.id == NewsItem.feed_id)
            .where(
                NewsFeed.enabled.is_(True),
                NewsItem.event_fact_id.is_not(None),
                NewsItem.published_at > now - timedelta(days=7),
            )
            .order_by(NewsItem.published_at.desc())
            .limit(200)
        )
    )
    pairs = {item.id: (item, feed) for item, feed in [*context, *rows]}
    records = [
        ContentRecord(
            key=str(item.id),
            title=item.title,
            summary=item.summary,
            url=item.url,
            original_url=item.original_url,
            published_at=item.published_at,
            content_updated_at=_parse_dt(str((item.raw or {}).get("fetched_at") or ""))
            or item.created_at,
            provider_item_id=str(item.raw.get("provider_item_id") or "") or None,
            story_id=str(item.raw.get("provider_story_id") or "") or None,
        )
        for item, _ in pairs.values()
    ]
    if llm is None:
        from app.services.llm_service import LlmService

        try:
            llm = LlmService(settings)
        except Exception:
            # group_with_llm records semantic_error and retains deterministic identities.
            llm = object()
    session.commit()  # Never retain a database lock across model calls.
    groups = group_with_llm(records, llm, settings, cache=cache, now=now)
    assigned = persist_fact_groups(session, records, groups)
    by_record = {r.key: r for r in records}
    for item, feed in rows:
        session.refresh(item)
        original = by_record[str(item.id)]
        if item.title != original.title or item.summary != original.summary:
            continue  # A concurrent correction needs a fresh classification.
        digest = item.content_hash or content_hash(
            item.title, item.summary, item.url, item.original_url
        )
        item.content_hash = digest
        item.event_fact_id = assigned[str(item.id)]
        raw = item.raw or {}
        publisher = resolve_publisher(item.original_url or item.url, settings.hot_publisher_aliases)
        prior_observation = session.scalar(
            select(HotObservation).where(HotObservation.news_item_id == item.id)
        )
        prior_publisher = prior_observation.publisher_key if prior_observation else None
        prior_fact = (
            session.get(ContentFact, prior_observation.fact_id) if prior_observation else None
        )
        prior_event = prior_fact.event_id if prior_fact else None
        labels = raw.get("category_labels") or []
        label = str(labels[0]) if isinstance(labels, list) and labels else ""
        category = normalize_category(label, str(raw.get("category_slug") or ""))
        reason = (
            "withdrawn"
            if raw.get("withdrawn")
            else "correction_pending"
            if raw.get("correction_pending")
            else "short_summary"
            if len(item.summary.strip()) < 20
            else "unsafe_url"
            if not safe_article_url(item.url)
            else None
        )
        canonical = canonical_content_url(item.original_url or item.url)
        values = dict(
            news_item_id=item.id,
            feed_id=feed.id,
            fact_id=item.event_fact_id,
            canonical_key=hashlib.sha256(canonical.encode()).hexdigest(),
            publisher_key=publisher,
            source_name=str(raw.get("original_source_name") or feed.name),
            category=category,
            source_at=item.published_at,
            time_basis="rss_pub_date" if raw.get("provider") == "aihot" else "published_at",
            content_hash=digest,
            eligible=reason is None,
            exclusion_reason=reason
            or ("publisher_unknown" if not publisher else original.diagnostic or None),
        )
        session.execute(
            insert(HotObservation)
            .values(**values)
            .on_conflict_do_update(
                index_elements=["news_item_id"],
                set_={k: v for k, v in values.items() if k not in {"news_item_id", "source_at"}},
            )
        )
        if publisher and reason is None:
            fact = session.get(ContentFact, item.event_fact_id)
            assert fact is not None
            checkpoint = session.scalar(
                select(HotFeedCheckpoint.id).where(HotFeedCheckpoint.feed_id == feed.id).limit(1)
            )
            previous_publisher = (
                session.scalar(
                    select(HotPublisherFirstSeen)
                    .where(
                        HotPublisherFirstSeen.event_id.in_([fact.event_id, prior_event or ""]),
                        HotPublisherFirstSeen.feed_id == feed.id,
                        HotPublisherFirstSeen.publisher_key == prior_publisher,
                    )
                    .order_by(HotPublisherFirstSeen.first_observed_at)
                    .limit(1)
                )
                if prior_publisher
                and (prior_publisher != publisher or prior_event != fact.event_id)
                else None
            )
            if previous_publisher:
                canonical_history = session.scalar(
                    select(HotPublisherFirstSeen).where(
                        HotPublisherFirstSeen.event_id == fact.event_id,
                        HotPublisherFirstSeen.feed_id == feed.id,
                        HotPublisherFirstSeen.publisher_key == publisher,
                    )
                )
                if canonical_history:
                    canonical_history.first_observed_at = min(
                        canonical_history.first_observed_at, previous_publisher.first_observed_at
                    )
                    source_times = [
                        t
                        for t in (
                            canonical_history.first_source_at,
                            previous_publisher.first_source_at,
                        )
                        if t is not None
                    ]
                    canonical_history.first_source_at = min(source_times) if source_times else None
                    canonical_history.bootstrap |= previous_publisher.bootstrap
            session.execute(
                insert(HotPublisherFirstSeen)
                .values(
                    event_id=fact.event_id,
                    feed_id=feed.id,
                    publisher_key=publisher,
                    first_observed_at=previous_publisher.first_observed_at
                    if previous_publisher
                    else now,
                    first_source_at=previous_publisher.first_source_at
                    if previous_publisher
                    else item.published_at,
                    bootstrap=previous_publisher.bootstrap
                    if previous_publisher
                    else (
                        checkpoint is None or _aware(item.published_at) < now - timedelta(hours=6)
                    ),
                )
                .on_conflict_do_nothing(constraint="uq_hot_publisher_first_seen")
            )
        item.hot_processed_hash = digest
    session.flush()
    return len(rows)
