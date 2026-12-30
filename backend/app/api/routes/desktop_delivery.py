from contextlib import closing
from datetime import UTC, datetime, timedelta
from datetime import date as date_cls
from datetime import time as dt_time
from itertools import islice
from typing import Annotated, Any, Literal, cast
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from kombu.exceptions import OperationalError  # type: ignore[import-untyped]
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.api.security import MemberPrincipal, require_member
from app.core.config import get_settings
from app.core.workspace_settings import write_workspace_preferences
from app.db.models import (
    DesktopNewsTopic,
    DesktopNotice,
    DesktopReadingState,
    JobRun,
    JobStatus,
    MemberProfile,
    MemberRecommendation,
    NewsFeed,
    NewsItem,
    Paper,
)
from app.db.session import get_db
from app.services.daily_scan import read_preferences
from app.services.desktop_delivery import (
    DAILY_FEED,
    PRESET_FEEDS,
    SECTION,
    DeliveryInput,
    DeliveryPreferences,
    acknowledge_notices,
    claim_notices,
    notice_payload,
    read_delivery,
    record_notice,
)
from app.services.desktop_reading import (
    fetch_news_introduction,
    get_news_topics,
    matched_followed_topics,
    news_identity,
    news_payload,
    save_reading_states_bulk,
    subscribed_news,
    summary_key,
    topic_key,
    topic_labels,
    visible_news,
)
from app.services.desktop_reading import save_reading_state as _default_save_reading_state
from app.services.feishu_service import is_feishu_worker_online
from app.services.jobs import create_job, mark_job_failed
from app.services.member_chats import profile_for_open_id
from app.services.news_feeds import (
    NewsFeedPrefError,
    effective_feed_ids_for_open_id,
    list_member_feed_options,
    normalize_feed_url,
)
from app.services.news_rss import NewsRssError, NewsRssService
from app.services.radar_scan import lock_workspace_scans
from app.services.recommendation_filters import (
    CollectionFilter,
    FilterError,
    TierFilter,
    collection_condition,
    delivery_date_expr,
    recommendation_conditions,
    resolve_recent_window,
    tier_condition,
)
from app.services.research_directions import direction_contexts_for_open_id
from app.services.single_user import LOCAL_CHAT, LOCAL_SCHOLAR
from app.services.zotero_client import ZoteroClientError
from app.services.zotero_export import get_collections_payload

router = APIRouter(prefix="/api/member/radar/delivery", tags=["desktop-delivery"])
Db = Annotated[Session, Depends(get_db)]
save_reading_state = _default_save_reading_state
_NEWS_HISTORY_LOOKBACK_DAYS = 365


def _bulk_mark_read(session: Session, kind: str, identities: list[str], now: datetime) -> None:
    if not identities:
        return
    if save_reading_state is not _default_save_reading_state:
        for identity in identities:
            save_reading_state(session, kind, identity, read_at=now)
        return
    save_reading_states_bulk(session, kind, identities, read_at=now)


def local_member(principal: Annotated[MemberPrincipal, Depends(require_member)]) -> MemberPrincipal:
    if not get_settings().single_user_mode or principal.open_id != LOCAL_SCHOLAR:
        raise HTTPException(404, "仅个人工作台支持推送设置")
    return principal


Local = Annotated[MemberPrincipal, Depends(local_member)]


class FeedPreview(BaseModel):
    url: str = Field(min_length=1, max_length=1000)


@router.get("")
def get_delivery(principal: Local, session: Db) -> dict[str, object]:
    from app.services.desktop_news import news_schedule

    settings = get_settings()
    feeds = list_member_feed_options(session, principal.open_id)
    sources = cast(list[dict[str, Any]], feeds["items"])
    ids = [item["id"] for item in sources]
    latest: dict[int, datetime | None] = {
        feed_id: published_at
        for feed_id, published_at in session.execute(
            select(NewsItem.feed_id, func.max(NewsItem.published_at))
            .where(NewsItem.feed_id.in_(ids))
            .group_by(NewsItem.feed_id)
        ).all()
    }
    records = {
        feed.id: feed for feed in session.scalars(select(NewsFeed).where(NewsFeed.id.in_(ids)))
    }
    for item in sources:
        feed = records[item["id"]]
        item.update(
            preset=feed.url in PRESET_FEEDS,
            daily_issue=feed.url == DAILY_FEED,
            last_success_at=feed.last_success_at,
            next_fetch_at=feed.next_fetch_at,
            latest_item_at=latest.get(feed.id),
            failed=bool(feed.last_error),
        )
    prefs = read_delivery(settings)
    return {
        "preferences": prefs.model_dump(mode="json"),
        "sources": sources,
        "directions": direction_contexts_for_open_id(session, principal.open_id),
        "timezone": settings.schedule_timezone,
        "news_schedule": news_schedule(
            session, settings, prefs, datetime.now(ZoneInfo(settings.schedule_timezone))
        ),
        "paper_enabled": read_preferences(settings).enabled,
        "feishu_connected": settings.feishu_notification_mode != "off",
        "feishu_mode": settings.feishu_notification_mode,
        "feishu_worker_online": (
            is_feishu_worker_online() if settings.feishu_notification_mode == "app" else False
        ),
    }


@router.put("")
def update_delivery(values: DeliveryInput, principal: Local, session: Db) -> dict[str, object]:
    settings = get_settings()
    # Validate Zotero collections over outbound HTTP BEFORE acquiring the global scan advisory lock.
    preflight_previous = read_delivery(settings)
    rule = values.archive_rule
    if rule and rule != preflight_previous.archive_rule:
        preflight_valid = {
            row["direction_id"]
            for row in direction_contexts_for_open_id(session, principal.open_id)
        }
        if rule.direction_id not in preflight_valid:
            raise HTTPException(422, "请选择已确认的归档方向")
        profile = profile_for_open_id(session, principal.open_id)
        if profile is None:
            raise HTTPException(422, "科研画像尚未就绪")
        try:
            library = get_collections_payload(session, settings, profile.id, page_size=10000)
        except ZoteroClientError as exc:
            raise HTTPException(422, exc.message) from exc
        if (
            library["mode"] != rule.mode
            or library["library_id"] != rule.library_id
            or not any(
                item.get("key") == rule.collection_key and item.get("can_write")
                for item in library.get("items", [])
            )
        ):
            raise HTTPException(422, "请选择当前 Zotero 库中的可写分类")

    lock_workspace_scans(session)
    previous = read_delivery(settings)
    valid = {
        row["direction_id"] for row in direction_contexts_for_open_id(session, principal.open_id)
    }
    if not set(values.paper_directions) <= valid:
        raise HTTPException(422, "请选择已确认的科研方向")
    if rule and rule.direction_id not in valid:
        raise HTTPException(422, "请选择已确认的归档方向")
    now = datetime.now(UTC)
    news_since = previous.news_enabled_since
    if values.news_enabled and (
        not previous.news_enabled or values.news_time != previous.news_time
    ):
        news_since = now
    realtime_since = previous.realtime_since
    if values.realtime and not previous.realtime:
        realtime_since = now
    feishu_news_since = previous.feishu_news_since
    if values.news_feishu and not previous.news_feishu:
        feishu_news_since = now
    feishu_realtime_since = previous.feishu_realtime_since
    if values.realtime_feishu and not previous.realtime_feishu:
        feishu_realtime_since = now
    prefs = DeliveryPreferences(
        **values.model_dump(),
        news_enabled_since=news_since,
        realtime_since=realtime_since,
        feishu_news_since=feishu_news_since,
        feishu_realtime_since=feishu_realtime_since,
    )
    suppress = []
    if not prefs.paper_desktop:
        suppress.append("papers")
    if not prefs.news_desktop or not prefs.news_enabled:
        suppress.append("news")
    if not prefs.news_desktop or not prefs.realtime:
        suppress.append("realtime")
    if suppress:
        session.execute(
            update(DesktopNotice)
            .where(
                DesktopNotice.kind.in_(suppress),
                DesktopNotice.desktop_claimed_at.is_(None),
            )
            .values(desktop_claimed_at=now)
        )
    write_workspace_preferences(settings, SECTION, prefs.model_dump(mode="json"))
    session.commit()
    return get_delivery(principal, session)


@router.post("/preview")
def preview_feed(payload: FeedPreview, _: Local) -> dict[str, object]:
    try:
        url = normalize_feed_url(payload.url)
        entries = NewsRssService(get_settings().news_user_agent, timeout=12).fetch_feed(url)
    except (NewsFeedPrefError, NewsRssError) as exc:
        raise HTTPException(422, "无法预览该 RSS 或 Atom 来源") from exc
    return {
        "items": [{"title": item.title, "published_at": item.published_at} for item in entries[:4]]
    }


@router.post("/refresh", status_code=202)
def refresh_news(_: Local) -> dict[str, str]:
    from app.workers.radar_tasks import run_desktop_news

    if not get_settings().desktop_managed:
        raise HTTPException(409, "请在 Windows 桌面版运行资讯后台")
    try:
        run_desktop_news.apply_async(kwargs={"force": True}, expires=180, retry=False)
    except (OSError, OperationalError) as exc:
        raise HTTPException(503, "资讯任务无法排队，请稍后重试") from exc
    return {"status": "queued"}


@router.get("/notices")
def notices(_: Local, session: Db) -> dict[str, object]:
    rows = session.scalars(select(DesktopNotice).order_by(DesktopNotice.id.desc()).limit(50))
    return {
        "items": [notice_payload(row) for row in rows],
        "unread": session.scalar(
            select(func.count(DesktopNotice.id)).where(DesktopNotice.read_at.is_(None))
        )
        or 0,
    }


@router.post("/notices/claim")
def pending_notices(_: Local, session: Db) -> list[dict[str, object]]:
    return claim_notices(session, read_delivery(get_settings()))


class NoticeAcknowledgement(BaseModel):
    lease_token: str = Field(pattern=r"^[0-9a-f]{32}$")
    ids: list[int] = Field(min_length=1, max_length=100)


@router.post("/notices/acknowledge")
def confirm_notices(payload: NoticeAcknowledgement, _: Local, session: Db) -> dict[str, str]:
    acknowledge_notices(session, payload.lease_token, payload.ids)
    return {"status": "acknowledged"}


@router.post("/notices/test", status_code=201)
def test_notice(_: Local, session: Db) -> dict[str, str]:
    record_notice(
        session,
        f"test:{uuid4().hex}",
        "test",
        "测试提醒",
        "这是桌面提醒测试，可以在工作台查看。",
        [],
        desktop=True,
    )
    session.commit()
    return {"status": "recorded"}


@router.post("/notices/read")
def read_notices(_: Local, session: Db, notice_id: int | None = None) -> dict[str, str]:
    update_stmt = update(DesktopNotice).where(DesktopNotice.read_at.is_(None))
    if notice_id is not None:
        update_stmt = update_stmt.where(DesktopNotice.id == notice_id)
    session.execute(update_stmt.values(read_at=datetime.now(UTC)))
    session.commit()
    return {"status": "read"}


class ReadingUpdate(BaseModel):
    read: bool | None = None
    feedback: Literal["interested", "hidden", "clear"] | None = None


class TopicUpdate(BaseModel):
    item_id: int | None = Field(default=None, gt=0)
    label: str = Field(min_length=1, max_length=120)
    preference: Literal["followed", "blocked", "clear"]


NewsView = Literal["latest", "unread", "history", "interested"]
InterestScope = Literal["all", "starred", "topics"]


def _parse_local_date_bounds(
    date_str: str | None, timezone_name: str
) -> tuple[datetime | None, datetime | None]:
    if not date_str:
        return None, None
    try:
        day = date_cls.fromisoformat(date_str)
    except ValueError as exc:
        raise HTTPException(422, "日期格式无效，请使用 YYYY-MM-DD") from exc
    zone = ZoneInfo(timezone_name)
    start = datetime.combine(day, dt_time.min, zone).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), dt_time.min, zone).astimezone(UTC)
    return start, end


def _matches_news_filter(
    item: NewsItem,
    feed: NewsFeed,
    state: Any,
    topics: list[DesktopNewsTopic],
    *,
    view: NewsView,
    query: str,
    item_id: int | None = None,
    interest_scope: InterestScope = "all",
    active_feed_ids: set[int] | None = None,
) -> bool:
    if query and query not in f"{item.title}\n{item.summary}\n{feed.name}".casefold():
        return False
    if item_id is not None or view == "history":
        return True
    if view == "interested":
        if state and state.feedback == "hidden":
            return False
        is_starred = bool(state and state.feedback == "interested")
        in_active_feed = active_feed_ids is None or (
            bool(getattr(feed, "enabled", True)) and getattr(feed, "id", None) in active_feed_ids
        )
        has_followed_topic = (
            in_active_feed
            and visible_news(item, state, topics)
            and bool(matched_followed_topics(item, topics))
        )
        if interest_scope == "starred":
            return is_starred
        if interest_scope == "topics":
            return has_followed_topic
        return is_starred or has_followed_topic
    if not visible_news(item, state, topics):
        return False
    return not (view == "unread" and state and state.read_at is not None)


@router.get("/news/history-dates")
def list_news_history_dates(
    _: Local,
    session: Db,
    q: Annotated[str, Query(max_length=150)] = "",
    page: Annotated[int, Query(ge=1, le=200)] = 1,
    page_size: Annotated[int, Query(ge=1, le=90)] = 30,
) -> dict[str, object]:
    """Group historical news into local calendar-day archive buckets."""
    now = datetime.now(UTC)
    tz_name = get_settings().schedule_timezone
    zone = ZoneInfo(tz_name)
    topics = get_news_topics(session)
    active_feed_ids = set(effective_feed_ids_for_open_id(session, LOCAL_SCHOLAR))
    query = q.strip().casefold()
    buckets: dict[str, dict[str, Any]] = {}
    total_items = 0
    published_since = now - timedelta(days=_NEWS_HISTORY_LOOKBACK_DAYS)
    with closing(
        subscribed_news(session, now=now, history=True, published_since=published_since)
    ) as rows:
        for item, feed, state in rows:
            if not _matches_news_filter(
                item, feed, state, topics, view="history", query=query
            ):
                continue
            total_items += 1
            day_key = item.published_at.astimezone(zone).date().isoformat()
            bucket = buckets.get(day_key)
            if bucket is None:
                bucket = {
                    "date": day_key,
                    "total": 0,
                    "unread": 0,
                    "interested": 0,
                    "hidden": 0,
                    "sources": [],
                    "_source_set": set(),
                    "preview_titles": [],
                }
                buckets[day_key] = bucket
            bucket["total"] += 1
            if not state or state.read_at is None:
                bucket["unread"] += 1
            if state and state.feedback == "hidden":
                bucket["hidden"] += 1
            elif (state and state.feedback == "interested") or (
                bool(getattr(feed, "enabled", True))
                and getattr(feed, "id", None) in active_feed_ids
                and visible_news(item, state, topics)
                and matched_followed_topics(item, topics)
            ):
                bucket["interested"] += 1
            if feed.name not in bucket["_source_set"]:
                bucket["_source_set"].add(feed.name)
                if len(bucket["sources"]) < 8:
                    bucket["sources"].append(feed.name)
            if len(bucket["preview_titles"]) < 3:
                bucket["preview_titles"].append(item.title)

    ordered = [
        {k: v for k, v in bucket.items() if k != "_source_set"}
        for _, bucket in sorted(buckets.items(), key=lambda pair: pair[0], reverse=True)
    ]
    start = (page - 1) * page_size
    end = start + page_size
    return {
        "timezone": tz_name,
        "total_days": len(ordered),
        "total_items": total_items,
        "has_more": end < len(ordered),
        "dates": ordered[start:end],
        "topics": [{"label": topic.label, "preference": topic.preference} for topic in topics],
    }


@router.get("/news")
def list_subscription_news(
    _: Local,
    session: Db,
    view: NewsView = "latest",
    page: Annotated[int, Query(ge=1, le=1000)] = 1,
    item_id: Annotated[int | None, Query(ge=1)] = None,
    q: Annotated[str, Query(max_length=150)] = "",
    date: Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}-\d{2}$")] = None,
    interest_scope: InterestScope = "all",
) -> dict[str, object]:
    now = datetime.now(UTC)
    tz_name = get_settings().schedule_timezone
    topics = get_news_topics(session)
    query = q.strip().casefold()
    published_since: datetime | None = None
    published_before: datetime | None = None
    if item_id is None and date is not None:
        published_since, published_before = _parse_local_date_bounds(date, tz_name)
    elif view in ("latest", "unread") and item_id is None:
        published_since = now - timedelta(days=30)
    active_feed_ids = (
        set(effective_feed_ids_for_open_id(session, LOCAL_SCHOLAR))
        if view == "interested" and item_id is None
        else None
    )
    sub_kwargs: dict[str, Any] = {
        "now": now,
        "history": view in ("history", "interested") or item_id is not None,
        "published_since": published_since,
        "item_id": item_id,
    }
    if published_before is not None:
        sub_kwargs["published_before"] = published_before
    with closing(subscribed_news(session, **sub_kwargs)) as rows:
        candidates = (
            news_payload(item, feed, state, topics)
            for item, feed, state in rows
            if _matches_news_filter(
                item,
                feed,
                state,
                topics,
                view=view,
                query=query,
                item_id=item_id,
                interest_scope=interest_scope,
                active_feed_ids=active_feed_ids,
            )
        )
        batch = list(islice(candidates, (page - 1) * 30, page * 30 + 1))
    return {
        "items": batch[:30],
        "has_more": len(batch) > 30,
        "timezone": tz_name,
        "topics": [{"label": topic.label, "preference": topic.preference} for topic in topics],
    }


@router.get("/startup-preview")
def startup_preview(principal: Local, session: Db) -> dict[str, object]:
    from app.api.routes.member_portal import list_recommendations

    settings = get_settings()
    if not settings.desktop_managed:
        raise HTTPException(404)
    items = cast(list[dict[str, Any]], list_recommendations(
        principal, session, q=None, status="pushed", recommendation_id=None,
        recent_days=1, fallback_latest=True,
        direction_id=None, page=1, page_size=6,
    )["items"])
    news = cast(list[dict[str, Any]], list_subscription_news(principal, session)["items"])

    def preview(title: str, summary: str, source: str, date: object) -> dict[str, object]:
        return {
            "title": title[:400],
            "excerpt": summary[:600],
            "source": source[:100],
            "date": date,
        }

    papers = []
    for item in items:
        paper = item["paper"]
        papers.append(preview(
            paper["title"], paper["summary_zh"] or paper["abstract"] or "",
            paper["source"], item["pushed_at"] or item["recommended_at"],
        ))
    return {
        "saved_at": datetime.now(UTC),
        "papers": papers,
        "news": [
            preview(item["title"], item["summary"] or "", item["source"], item["published_at"])
            for item in news[:6]
        ],
    }


def _news_row(
    session: Session, item_id: int
) -> tuple[NewsItem, NewsFeed, DesktopReadingState | None]:
    with closing(
        subscribed_news(session, now=datetime.now(UTC), history=True, item_id=item_id)
    ) as rows:
        row = next(rows, None)
    if row is None:
        raise HTTPException(404, "资讯不存在")
    return row


@router.put("/news/{item_id}/reading")
def set_news_reading(item_id: int, values: ReadingUpdate, _: Local, session: Db) -> dict[str, str]:
    item, _feed, _state = _news_row(session, item_id)
    changes: dict[str, object] = {}
    if values.read is not None:
        changes["read_at"] = datetime.now(UTC) if values.read else None
    if values.feedback is not None:
        changes["feedback"] = None if values.feedback == "clear" else values.feedback
    save_reading_state(session, "news", news_identity(item), **changes)
    session.commit()
    return {"status": "saved"}


@router.put("/news-topics")
def set_news_topic(values: TopicUpdate, _: Local, session: Db) -> dict[str, str]:
    key = topic_key(values.label)
    if values.preference == "clear":
        session.execute(delete(DesktopNewsTopic).where(DesktopNewsTopic.key == key))
    else:
        if values.item_id is None:
            raise HTTPException(422, "请选择包含这个主题的资讯")
        item, _feed, _state = _news_row(session, values.item_id)
        label = topic_labels(item).get(key)
        if not label:
            raise HTTPException(422, "请选择这条资讯的来源主题")
        data = {"label": label, "preference": values.preference}
        session.execute(
            insert(DesktopNewsTopic)
            .values(key=key, **data)
            .on_conflict_do_update(index_elements=["key"], set_=data)
        )
    session.commit()
    return {"status": "saved"}


@router.get("/news/{item_id}/summary")
@router.post("/news/{item_id}/summary")
def news_summary(
    item_id: int,
    request: Request,
    _: Local,
    session: Db,
    force: bool = False,
) -> dict[str, object]:
    item, _feed, _state = _news_row(session, item_id)
    raw = item.raw or {}
    summary = raw.get("desktop_summary")
    scope = raw.get("desktop_summary_scope")
    stale = bool(summary and raw.get("desktop_summary_version") != 2)
    key = summary_key(item)
    article_url = item.original_url or item.url
    now = datetime.now(UTC)

    # Check active job BEFORE returning a cached summary so force=true regeneration
    # keeps polling until the new attempt completes instead of immediately returning stale text.
    if request.method == "GET":
        job = session.scalar(select(JobRun).where(JobRun.dedupe_key == key))
        pending = bool(
            job
            and job.status in (JobStatus.PENDING, JobStatus.RUNNING)
            and now - job.created_at < timedelta(minutes=3)
        )
        if pending and job is not None:
            result_meta = job.result if isinstance(job.result, dict) else {}
            return {
                "status": "pending",
                "stage": result_meta.get("stage") or "queued",
                "scope": result_meta.get("scope"),
            }
        if summary:
            if (
                job is not None
                and job.status == JobStatus.FAILED
                and isinstance(job.parameters, dict)
                and job.parameters.get("force")
            ):
                return {
                    "status": "failed",
                    "error": job.error or "重新生成 AI 全文速览失败，已保留旧版速览。",
                    "summary": summary,
                    "scope": scope,
                    "stale": stale,
                }
            return {"status": "completed", "summary": summary, "scope": scope, "stale": stale}
        if job is not None:
            if job.status == JobStatus.CANCELLED:
                return {"status": "idle"}
            err = (
                job.error
                if job.status == JobStatus.FAILED and job.error
                else "AI 全文速览超时未完成，请重试或直接阅读来源摘录。"
                if job.status in (JobStatus.PENDING, JobStatus.RUNNING)
                else "AI 全文速览暂未完成，仍可阅读来源摘录。"
            )
            return {"status": "failed", "error": err}
        return {"status": "idle"}

    if summary and not force:
        return {"status": "completed", "summary": summary, "scope": scope, "stale": stale}

    settings = get_settings()
    if not settings.desktop_managed:
        raise HTTPException(422, "当前模式未启用桌面端 AI 资讯速览。")
    if not (item.summary.strip() or article_url):
        raise HTTPException(422, "这条资讯没有可用于 AI 摘要的原文内容")

    # Fast pre-flight model check BEFORE taking the advisory lock (no HTTP inside DB lock).
    from app.services.llm_service import (
        LlmConfigurationError,
        LlmUnavailableError,
        check_llm_config,
        probe_ollama_readiness,
    )

    try:
        if settings.llm_provider == "ollama":
            probe_ollama_readiness(settings)
        else:
            check_llm_config(settings)
    except (LlmConfigurationError, LlmUnavailableError) as exc:
        raise HTTPException(503, f"模型尚未就绪：{exc}") from exc

    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
    job = session.scalar(select(JobRun).where(JobRun.dedupe_key == key))
    pending = bool(
        job
        and job.status in (JobStatus.PENDING, JobStatus.RUNNING)
        and now - job.created_at < timedelta(minutes=3)
    )
    if pending and job is not None:
        result_meta = job.result if isinstance(job.result, dict) else {}
        return {"status": "pending", "stage": result_meta.get("stage") or "queued"}

    from app.workers.radar_tasks import run_subscription_news_summary

    if job is None:
        job = create_job(session, "desktop_news_summary", LOCAL_CHAT, dedupe_key=key)
    job.status = JobStatus.PENDING
    job.created_at = now
    job.started_at = None
    job.finished_at = None
    job.progress = 0
    job.error = None
    job.result = {"stage": "queued"}
    job.parameters = {"item_id": item.id, "attempt": uuid4().hex, "force": bool(force)}
    session.commit()
    try:
        run_subscription_news_summary.apply_async(
            args=[job.id, job.parameters["attempt"]], expires=180, retry=False
        )
    except (OperationalError, OSError) as exc:
        mark_job_failed(job, "资讯摘要任务未能排队")
        session.commit()
        raise HTTPException(503, "资讯摘要任务未能排队") from exc
    return {"status": "pending", "stage": "queued"}


@router.delete("/news/{item_id}/summary")
def cancel_news_summary(item_id: int, _: Local, session: Db) -> dict[str, str]:
    item, _feed, _state = _news_row(session, item_id)
    key = summary_key(item)
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
    job = session.scalar(select(JobRun).where(JobRun.dedupe_key == key).with_for_update())
    if job is not None and job.status in (JobStatus.PENDING, JobStatus.RUNNING):
        from app.services.jobs import mark_job_cancelled
        from app.workers.radar_tasks import signal_news_summary_cancel

        attempt = (job.parameters or {}).get("attempt")
        mark_job_cancelled(job)
        session.commit()
        if isinstance(attempt, str) and attempt:
            signal_news_summary_cancel(job.id, attempt)
    return {"status": "cancelled"}


@router.post("/news/read-all")
def mark_all_news_read(
    _: Local,
    session: Db,
    view: NewsView = "unread",
    q: Annotated[str, Query(max_length=150)] = "",
    date: Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}-\d{2}$")] = None,
    interest_scope: InterestScope = "all",
) -> dict[str, int]:
    """Mark every unread news item that matches the current view, date and search filter."""
    now = datetime.now(UTC)
    tz_name = get_settings().schedule_timezone
    topics = get_news_topics(session)
    query = q.strip().casefold()
    published_since: datetime | None = None
    published_before: datetime | None = None
    if date is not None:
        published_since, published_before = _parse_local_date_bounds(date, tz_name)
    elif view in ("latest", "unread"):
        published_since = now - timedelta(days=30)
    active_feed_ids = (
        set(effective_feed_ids_for_open_id(session, LOCAL_SCHOLAR))
        if view == "interested"
        else None
    )
    sub_kwargs: dict[str, Any] = {
        "now": now,
        "history": view in ("history", "interested"),
        "published_since": published_since,
    }
    if published_before is not None:
        sub_kwargs["published_before"] = published_before
    identities: list[str] = []
    with closing(subscribed_news(session, **sub_kwargs)) as rows:
        for item, feed, state in rows:
            if not _matches_news_filter(
                item,
                feed,
                state,
                topics,
                view=view,
                query=query,
                interest_scope=interest_scope,
                active_feed_ids=active_feed_ids,
            ):
                continue
            if state and state.read_at is not None:
                continue
            identities.append(news_identity(item))
    _bulk_mark_read(session, "news", identities, now)
    session.commit()
    return {"marked": len(identities)}


@router.post("/news/{item_id}/introduction")
def news_introduction(item_id: int, _: Local, session: Db) -> dict[str, str | None]:
    item, _feed, _state = _news_row(session, item_id)
    url = item.original_url or item.url
    if item.summary.strip() or not url:
        return {"introduction": None}
    try:
        introduction = fetch_news_introduction(url, get_settings().news_user_agent)
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        raise HTTPException(502, "暂时无法读取原文简介，可以打开原文查看。") from exc
    return {"introduction": introduction}


def _sync_paper_notices_read(session: Session, newly_read_ids: set[int], now: datetime) -> None:
    """Mark unread paper delivery notices read once all their linked recommendations are read."""
    if not newly_read_ids:
        return
    try:
        unread_notices = list(
            session.scalars(
                select(DesktopNotice).where(
                    DesktopNotice.kind == "papers",
                    DesktopNotice.read_at.is_(None),
                )
            )
        )
    except Exception:  # noqa: BLE001 - partial-schema SQLite test fixtures may omit desktop_notices
        return
    if not unread_notices:
        return
    referenced_keys: set[str] = set()
    notice_item_ids: list[tuple[DesktopNotice, list[int]]] = []
    for notice in unread_notices:
        ids: list[int] = []
        for entry in notice.items or []:
            if isinstance(entry, dict):
                raw_id = entry.get("id")
                if isinstance(raw_id, int) and not isinstance(raw_id, bool):
                    ids.append(raw_id)
        if not ids:
            continue
        notice_item_ids.append((notice, ids))
        for rec_id in ids:
            if rec_id not in newly_read_ids:
                referenced_keys.add(str(rec_id))
    already_read: set[str] = set()
    if referenced_keys:
        already_read = set(
            session.scalars(
                select(DesktopReadingState.identity).where(
                    DesktopReadingState.kind == "papers",
                    DesktopReadingState.identity.in_(referenced_keys),
                    DesktopReadingState.read_at.is_not(None),
                )
            )
        )
    for notice, ids in notice_item_ids:
        if all((rec_id in newly_read_ids or str(rec_id) in already_read) for rec_id in ids):
            notice.read_at = now


@router.post("/papers/read-all")
def mark_all_papers_read(
    principal: Local,
    session: Db,
    recent_days: Annotated[int | None, Query(ge=1, le=30)] = None,
    exclude_recent_days: Annotated[int | None, Query(ge=1, le=30)] = None,
    fallback_latest: bool = False,
    q: Annotated[str | None, Query(max_length=200)] = None,
    direction_id: Annotated[int | None, Query(ge=1)] = None,
    tier: TierFilter = "all",
    collection: CollectionFilter = "all",
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> dict[str, int]:
    """Mark every unread pushed paper that matches the visible list filters."""
    now = datetime.now(UTC)
    profile = profile_for_open_id(session, principal.open_id)
    if profile is None:
        return {"marked": 0}
    scope_conditions = [
        MemberRecommendation.status == "pushed",
        MemberRecommendation.member_profile_id == profile.id,
    ]
    conditions = list(scope_conditions)
    effective_recent_days = recent_days
    if recent_days is not None and fallback_latest:
        delivery_date = delivery_date_expr(True)
        window_start, window_end, _, _ = resolve_recent_window(
            session,
            desktop=True,
            timezone=get_settings().schedule_timezone,
            recent_days=recent_days,
            fallback_latest=True,
            scope_conditions=scope_conditions,
        )
        if window_start is not None:
            conditions.append(delivery_date >= window_start)
        if window_end is not None:
            conditions.append(delivery_date < window_end)
        effective_recent_days = None
    try:
        conditions.extend(
            recommendation_conditions(
                desktop=True,
                timezone=get_settings().schedule_timezone,
                q=q,
                recent_days=effective_recent_days,
                exclude_recent_days=exclude_recent_days,
                read_state="unread",
                direction_id=direction_id,
                date_from=date_from,
                date_to=date_to,
            )
        )
    except FilterError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    selected_tier = tier_condition(tier)
    if selected_tier is not None:
        conditions.append(selected_tier)
    selected_collection = collection_condition(collection)
    if selected_collection is not None:
        conditions.append(selected_collection)
    rec_ids = list(
        session.scalars(
            select(MemberRecommendation.id)
            .join(Paper, Paper.id == MemberRecommendation.paper_id)
            .where(*conditions)
        )
    )
    _bulk_mark_read(session, "papers", [str(rec_id) for rec_id in rec_ids], now)
    _sync_paper_notices_read(session, set(rec_ids), now)
    session.commit()
    return {"marked": len(rec_ids)}


@router.put("/papers/{recommendation_id}/reading")
def set_paper_reading(
    recommendation_id: int, values: ReadingUpdate, principal: Local, session: Db
) -> dict[str, str]:
    rec = session.scalar(
        select(MemberRecommendation.id)
        .join(MemberProfile)
        .where(
            MemberRecommendation.id == recommendation_id,
            MemberRecommendation.status == "pushed",
            MemberProfile.open_id == principal.open_id,
        )
    )
    if not rec:
        raise HTTPException(404, "论文推荐不存在")
    if values.read is not None:
        now = datetime.now(UTC)
        save_reading_state(
            session, "papers", str(rec), read_at=now if values.read else None
        )
        if values.read:
            _sync_paper_notices_read(session, {int(rec)}, now)
        session.commit()
    return {"status": "saved"}
