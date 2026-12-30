from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.encoders import jsonable_encoder
from redis.exceptions import RedisError
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.security import AdminPrincipal, extract_client_ip, require_admin
from app.core.redis import get_redis
from app.db.models import (
    AdminAuditLog,
    CommandLog,
    DigestMetrics,
    FeishuChat,
    JobPaper,
    JobRun,
    JobStatus,
    MemberChatSubscription,
    MemberDigestRun,
    MemberFeedback,
    MemberProfile,
    MemberRecommendation,
    NewsFeed,
    NewsItem,
    NewsPushLog,
    Paper,
    PaperComment,
    PaperMatch,
    PaperSummary,
    ProfileEvent,
    PushLog,
)
from app.db.session import engine, get_db
from app.schemas.admin import (
    ApplyDirectionTemplateRequest,
    BulkCleanupRequest,
    CancelJobRequest,
    ChatCreate,
    ChatUpdate,
    DeleteConfirmation,
    MemberCreate,
    MemberUpdate,
    NewsFeedCreate,
    NewsFeedUpdate,
    PaperCreate,
    PaperUpdate,
    SourceNoticeCreate,
)
from app.services import direction_admin_view
from app.services.admin_audit import model_snapshot, record_audit
from app.services.direction_templates import (
    apply_template,
    list_templates,
    normalize_direction_config,
)
from app.services.feishu_service import FeishuApiError, FeishuService
from app.services.follow_groups import (
    follow_stats,
    list_group_bindings,
    list_submissions,
    remove_group_binding,
    review_submission,
)
from app.services.follow_service import extract_venue_key, normalize_authors
from app.services.jobs import mark_job_cancel_requested, mark_job_cancelled
from app.services.member_chats import ensure_subscription, profile_for_open_id
from app.services.member_names import resolve_member_names
from app.services.profile_learning import record_admin_update
from app.services.profiles import ensure_profile
from app.services.safe_http import UnsafeUrlError, assert_public_http_url
from app.workers.celery_app import celery_app
from app.workers.tasks import (
    cancellation_key,
    enqueue_digest,
    enqueue_member_digest,
    enqueue_news_digest,
    enqueue_paper_analysis,
    enqueue_repush,
    personalized_lock_key,
)

router = APIRouter(
    prefix="/api/admin",
    tags=["admin-management"],
    dependencies=[Depends(require_admin)],
)


def _ip(request: Request) -> str | None:
    return extract_client_ip(request)


def _encoded(value: object) -> dict[str, object]:
    return cast(dict[str, object], jsonable_encoder(value))


def _page(items: Sequence[object], total: int, page: int, page_size: int) -> dict[str, object]:
    return {
        "items": jsonable_encoder(items),
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def _offset(page: int, page_size: int) -> int:
    return (page - 1) * page_size


def _clean_topics(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value.strip() for value in values if value.strip()))


def _validate_timezone(value: str) -> None:
    try:
        ZoneInfo(value)
    except ZoneInfoNotFoundError as exc:
        raise HTTPException(status_code=422, detail="Unknown timezone") from exc


def _commit_or_conflict(session: Session, detail: str) -> None:
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=detail) from exc


def _validate_public_feed_url(url: str) -> None:
    try:
        assert_public_http_url(url, resolve=False)
    except UnsafeUrlError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/dashboard")
def dashboard(session: Annotated[Session, Depends(get_db)]) -> dict[str, object]:
    now = datetime.now(UTC)
    today = now - timedelta(hours=24)
    counts = {
        "chats": session.scalar(select(func.count(FeishuChat.id))) or 0,
        "members": session.scalar(select(func.count(MemberProfile.id))) or 0,
        "papers": session.scalar(select(func.count(Paper.id))) or 0,
        "matches": session.scalar(select(func.count(PaperMatch.id))) or 0,
        "recommendations": session.scalar(select(func.count(MemberRecommendation.id))) or 0,
    }
    today_counts = {
        "jobs": session.scalar(select(func.count(JobRun.id)).where(JobRun.created_at >= today))
        or 0,
        "commands": session.scalar(
            select(func.count(CommandLog.id)).where(CommandLog.created_at >= today)
        )
        or 0,
        "pushes": session.scalar(select(func.count(PushLog.id)).where(PushLog.created_at >= today))
        or 0,
    }
    statuses = {
        str(name): int(count)
        for name, count in session.execute(
            select(JobRun.status, func.count(JobRun.id)).group_by(JobRun.status)
        )
    }
    push_statuses = {
        str(name): int(count)
        for name, count in session.execute(
            select(PushLog.status, func.count(PushLog.id)).group_by(PushLog.status)
        )
    }
    member_coverage = {
        "eligible": session.scalar(
            select(func.count(MemberDigestRun.id))
            .join(JobRun, JobRun.id == MemberDigestRun.job_id)
            .where(MemberDigestRun.created_at >= today, JobRun.kind == "daily_digest")
        )
        or 0,
        "covered": session.scalar(
            select(func.count(MemberDigestRun.id))
            .join(JobRun, JobRun.id == MemberDigestRun.job_id)
            .where(
                MemberDigestRun.created_at >= today,
                JobRun.kind == "daily_digest",
                MemberDigestRun.status.in_(["ready", "pushed"]),
            )
        )
        or 0,
        "no_match": session.scalar(
            select(func.count(MemberDigestRun.id))
            .join(JobRun, JobRun.id == MemberDigestRun.job_id)
            .where(
                MemberDigestRun.created_at >= today,
                JobRun.kind == "daily_digest",
                MemberDigestRun.status == "no_match",
            )
        )
        or 0,
        "failed": session.scalar(
            select(func.count(MemberDigestRun.id))
            .join(JobRun, JobRun.id == MemberDigestRun.job_id)
            .where(
                MemberDigestRun.created_at >= today,
                JobRun.kind == "daily_digest",
                MemberDigestRun.status == "failed",
            )
        )
        or 0,
    }
    member_coverage["rate"] = (
        round(100 * member_coverage["covered"] / member_coverage["eligible"])
        if member_coverage["eligible"]
        else 0
    )
    recent_jobs = list(session.scalars(select(JobRun).order_by(JobRun.created_at.desc()).limit(8)))
    recent_commands = list(
        session.scalars(select(CommandLog).order_by(CommandLog.created_at.desc()).limit(8))
    )
    trend_start = now - timedelta(days=6)
    trends = [
        {"date": str(day), "count": int(count)}
        for day, count in session.execute(
            select(func.date(JobRun.created_at), func.count(JobRun.id))
            .where(JobRun.created_at >= trend_start)
            .group_by(func.date(JobRun.created_at))
            .order_by(func.date(JobRun.created_at))
        )
    ]
    return _encoded(
        {
            "counts": counts,
            "today": today_counts,
            "job_statuses": statuses,
            "push_statuses": push_statuses,
            "member_coverage": member_coverage,
            "job_trend": trends,
            "recent_jobs": recent_jobs,
            "recent_commands": recent_commands,
        }
    )


@router.get("/metrics")
def digest_metrics(
    session: Annotated[Session, Depends(get_db)],
    chat_id: str | None = Query(None),
    days: int = Query(14, ge=1, le=90),
) -> dict[str, object]:
    cutoff = datetime.now(UTC) - timedelta(days=days)
    q = select(DigestMetrics).where(DigestMetrics.digest_date >= cutoff.date())
    if chat_id:
        q = q.where(DigestMetrics.chat_id == chat_id)
    q = q.order_by(DigestMetrics.digest_date.desc())
    rows = list(session.scalars(q))

    # Compute explore_clicks per job from feedback data
    job_ids = [r.job_id for r in rows]
    explore_clicks: dict[str, int] = {}
    if job_ids:
        results = session.execute(
            select(MemberRecommendation.job_id, func.count(MemberFeedback.id))
            .join(
                MemberFeedback,
                MemberFeedback.member_profile_id == MemberRecommendation.member_profile_id,
            )
            .join(
                PaperMatch,
                PaperMatch.member_profile_id == MemberRecommendation.member_profile_id,
            )
            .where(
                MemberRecommendation.job_id.in_(job_ids),
                MemberRecommendation.paper_id == MemberFeedback.paper_id,
                MemberRecommendation.paper_id == PaperMatch.paper_id,
                PaperMatch.match_type.in_(["explore", "group_popular"]),
            )
            .group_by(MemberRecommendation.job_id)
        )
        for job_id, count in results:
            explore_clicks[str(job_id)] = int(count)

    series = []
    for r in rows:
        ec = explore_clicks.get(r.job_id, 0)
        er = round(100 * ec / r.explore_impressions, 1) if r.explore_impressions else 0.0
        series.append(
            {
                "digest_date": str(r.digest_date),
                "job_id": r.job_id,
                "eligible_members": r.eligible_members,
                "covered_members": r.covered_members,
                "coverage_rate": round(100 * r.covered_members / r.eligible_members, 1)
                if r.eligible_members
                else 0.0,
                "explore_impressions": r.explore_impressions,
                "explore_clicks": ec,
                "explore_interaction_rate": er,
                "llm_total": r.llm_total,
                "llm_failures": r.llm_failures,
                "llm_failure_rate": round(100 * r.llm_failures / r.llm_total, 1)
                if r.llm_total
                else 0.0,
            }
        )
    return {"series": series}


@router.get("/chats")
def list_chats(
    session: Annotated[Session, Depends(get_db)],
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str | None = None,
    enabled: bool | None = None,
) -> dict[str, object]:
    filters: list[Any] = []
    if search:
        filters.append(
            or_(FeishuChat.chat_id.ilike(f"%{search}%"), FeishuChat.chat_name.ilike(f"%{search}%"))
        )
    if enabled is not None:
        filters.append(FeishuChat.enabled.is_(enabled))
    total = session.scalar(select(func.count(FeishuChat.id)).where(*filters)) or 0
    items = list(
        session.scalars(
            select(FeishuChat)
            .where(*filters)
            .order_by(FeishuChat.updated_at.desc())
            .offset(_offset(page, page_size))
            .limit(page_size)
        )
    )
    return _page(items, total, page, page_size)


@router.get("/recommendations")
def list_recommendations(
    session: Annotated[Session, Depends(get_db)],
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    chat_id: str | None = None,
    member_id: int | None = None,
    status_filter: str | None = Query(default=None, alias="status"),
) -> dict[str, object]:
    filters: list[Any] = []
    if chat_id:
        filters.append(MemberRecommendation.chat_id == chat_id)
    if member_id is not None:
        filters.append(MemberRecommendation.member_profile_id == member_id)
    if status_filter:
        filters.append(MemberRecommendation.status == status_filter)
    total = session.scalar(select(func.count(MemberRecommendation.id)).where(*filters)) or 0
    rows = session.execute(
        select(MemberRecommendation, MemberProfile, Paper.title)
        .join(MemberProfile, MemberProfile.id == MemberRecommendation.member_profile_id)
        .join(Paper, Paper.id == MemberRecommendation.paper_id)
        .where(*filters)
        .order_by(MemberRecommendation.recommended_at.desc())
        .offset(_offset(page, page_size))
        .limit(page_size)
    )
    items = [
        {
            **model_snapshot(recommendation),
            "member_name": member.name,
            "member_open_id": member.open_id,
            "paper_title": paper_title,
        }
        for recommendation, member, paper_title in rows
    ]
    return _page(items, total, page, page_size)


@router.get("/direction-templates")
def get_direction_templates(
    _: Annotated[AdminPrincipal, Depends(require_admin)],
) -> dict[str, object]:
    return {"items": list_templates()}


@router.post("/chats", status_code=status.HTTP_201_CREATED)
def create_chat(
    payload: ChatCreate,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    _validate_timezone(payload.timezone)
    data = payload.model_dump()
    data["direction_config"] = normalize_direction_config(data.get("direction_config"))
    chat = FeishuChat(**data)
    session.add(chat)
    session.flush()
    record_audit(
        session,
        principal,
        "create",
        "chat",
        chat.id,
        after=model_snapshot(chat),
        ip_address=_ip(request),
    )
    _commit_or_conflict(session, "Chat ID already exists")
    return _encoded(chat)


@router.patch("/chats/{chat_id}")
def update_chat(
    chat_id: int,
    payload: ChatUpdate,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    chat = session.get(FeishuChat, chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    values = payload.model_dump(exclude_unset=True)
    if values.get("timezone"):
        _validate_timezone(str(values["timezone"]))
    if "direction_config" in values:
        values["direction_config"] = normalize_direction_config(values["direction_config"])
    before = model_snapshot(chat)
    for key, value in values.items():
        setattr(chat, key, value)
    session.flush()
    record_audit(
        session,
        principal,
        "update",
        "chat",
        chat.id,
        before=before,
        after=model_snapshot(chat),
        ip_address=_ip(request),
    )
    session.commit()
    return _encoded(chat)


@router.post("/chats/{chat_id}/apply-template")
def apply_chat_direction_template(
    chat_id: int,
    payload: ApplyDirectionTemplateRequest,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    chat = session.get(FeishuChat, chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    try:
        config = apply_template(payload.template_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    before = model_snapshot(chat)
    chat.direction_config = config
    session.flush()
    record_audit(
        session,
        principal,
        "update",
        "chat",
        chat.id,
        before=before,
        after=model_snapshot(chat),
        ip_address=_ip(request),
    )
    session.commit()
    return _encoded(chat)


@router.delete("/chats/{chat_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_chat(
    chat_id: int,
    payload: DeleteConfirmation,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> None:
    chat = session.get(FeishuChat, chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    if payload.confirmation not in {chat.chat_id, chat.chat_name}:
        raise HTTPException(status_code=400, detail="Confirmation does not match chat name or ID")
    before = model_snapshot(chat)
    session.execute(delete(CommandLog).where(CommandLog.chat_id == chat.chat_id))
    session.execute(delete(PushLog).where(PushLog.chat_id == chat.chat_id))
    session.execute(delete(NewsPushLog).where(NewsPushLog.chat_id == chat.chat_id))
    session.execute(delete(JobRun).where(JobRun.chat_id == chat.chat_id))
    session.delete(chat)
    record_audit(
        session, principal, "delete", "chat", chat.id, before=before, ip_address=_ip(request)
    )
    session.commit()


@router.post("/chats/{chat_id}/digest", status_code=status.HTTP_202_ACCEPTED)
def trigger_chat_digest(
    chat_id: int,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, str]:
    chat = session.get(FeishuChat, chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    job_id, task_id = enqueue_digest("manual_digest", chat.chat_id, session=session)
    record_audit(
        session,
        principal,
        "trigger_digest",
        "chat",
        chat.id,
        after={"job_id": job_id},
        ip_address=_ip(request),
    )
    session.commit()
    return {"job_id": job_id, "task_id": task_id}


@router.post("/chats/{chat_id}/news-digest", status_code=status.HTTP_202_ACCEPTED)
def trigger_chat_news_digest(
    chat_id: int,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, str]:
    chat = session.get(FeishuChat, chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    job_id, task_id = enqueue_news_digest(chat.chat_id, session=session)
    record_audit(
        session,
        principal,
        "trigger_news_digest",
        "chat",
        chat.id,
        after={"job_id": job_id},
        ip_address=_ip(request),
    )
    session.commit()
    return {"job_id": job_id, "task_id": task_id}


@router.get("/news-feeds")
def list_news_feeds(
    session: Annotated[Session, Depends(get_db)],
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    search: str | None = None,
    source_kind: str | None = Query(default="official_rss"),
) -> dict[str, object]:
    query = select(NewsFeed)
    count_query = select(func.count(NewsFeed.id))
    if source_kind and source_kind != "all":
        query = query.where(NewsFeed.source_kind == source_kind)
        count_query = count_query.where(NewsFeed.source_kind == source_kind)
    if search:
        like = f"%{search}%"
        filter_clause = or_(NewsFeed.name.ilike(like), NewsFeed.url.ilike(like))
        query = query.where(filter_clause)
        count_query = count_query.where(filter_clause)
    total = session.scalar(count_query) or 0
    items = list(
        session.scalars(
            query.order_by(NewsFeed.id.asc()).offset(_offset(page, page_size)).limit(page_size)
        )
    )
    grouped = (
        select(NewsItem.event_fact_id)
        .where(
            NewsItem.event_fact_id.is_not(None),
            NewsItem.published_at > datetime.now(UTC) - timedelta(days=7),
        )
        .group_by(NewsItem.event_fact_id)
        .having(func.count() > 1)
    )
    counts = {
        feed_id: count
        for feed_id, count in session.execute(
            select(NewsItem.feed_id, func.count())
            .where(
                NewsItem.feed_id.in_([feed.id for feed in items]),
                NewsItem.event_fact_id.in_(grouped),
                NewsItem.published_at > datetime.now(UTC) - timedelta(days=7),
            )
            .group_by(NewsItem.feed_id)
        ).all()
    }
    return _page(
        [{**_encoded(feed), "recent_grouped_items": counts.get(feed.id, 0)} for feed in items],
        total,
        page,
        page_size,
    )


@router.post("/news-feeds", status_code=status.HTTP_201_CREATED)
def create_news_feed(
    payload: NewsFeedCreate,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    _validate_public_feed_url(payload.url)
    feed = NewsFeed(**payload.model_dump())
    session.add(feed)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="News feed URL already exists") from exc
    record_audit(
        session,
        principal,
        "create",
        "news_feed",
        feed.id,
        after=model_snapshot(feed),
        ip_address=_ip(request),
    )
    _commit_or_conflict(session, "News feed URL already exists")
    return _encoded(feed)


@router.patch("/news-feeds/{feed_id}")
def update_news_feed(
    feed_id: int,
    payload: NewsFeedUpdate,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    feed = session.get(NewsFeed, feed_id)
    if feed is None:
        raise HTTPException(status_code=404, detail="News feed not found")
    values = payload.model_dump(exclude_unset=True)
    if isinstance(values.get("url"), str):
        _validate_public_feed_url(values["url"])
        if values["url"] != feed.url:
            feed.etag = None
            feed.last_success_at = None
            feed.next_fetch_at = None
            feed.fetch_failures = 0
    before = model_snapshot(feed)
    for key, value in values.items():
        setattr(feed, key, value)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail="News feed URL already exists") from exc
    record_audit(
        session,
        principal,
        "update",
        "news_feed",
        feed.id,
        before=before,
        after=model_snapshot(feed),
        ip_address=_ip(request),
    )
    _commit_or_conflict(session, "News feed URL already exists")
    return _encoded(feed)


@router.delete("/news-feeds/{feed_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_news_feed(
    feed_id: int,
    payload: DeleteConfirmation,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> None:
    feed = session.get(NewsFeed, feed_id)
    if feed is None:
        raise HTTPException(status_code=404, detail="News feed not found")
    if payload.confirmation not in {feed.name, feed.url}:
        raise HTTPException(status_code=400, detail="Confirmation does not match feed name or URL")
    before = model_snapshot(feed)
    session.delete(feed)
    record_audit(
        session, principal, "delete", "news_feed", feed.id, before=before, ip_address=_ip(request)
    )
    session.commit()


@router.post("/news-source-notices", status_code=status.HTTP_201_CREATED)
def create_news_source_notice(
    payload: SourceNoticeCreate,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    if payload.confirmation != payload.external_id:
        raise HTTPException(status_code=400, detail="Confirmation does not match the source id")
    from app.services.source_notices import record_source_notice

    notice = record_source_notice(
        session,
        provider=payload.provider,
        external_kind=payload.external_kind,
        external_id=payload.external_id,
        action=payload.action,
        reason=payload.reason,
        reference_url=payload.reference_url,
        actor_key=principal.username,
    )
    record_audit(
        session,
        principal,
        "source_notice",
        "news_source",
        notice.id,
        after={
            "provider": notice.provider,
            "external_id": notice.external_id,
            "action": notice.action,
        },
        ip_address=_ip(request),
    )
    session.commit()
    return {
        "id": notice.id,
        "action": notice.action,
        "external_id": notice.external_id,
        "historical_cards": "已发出的飞书卡片无法自动召回",
    }


@router.post("/chats/{chat_id}/sync-members")
def sync_chat_members(
    chat_id: int,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, int]:
    chat = session.get(FeishuChat, chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Chat not found")
    try:
        fetched = FeishuService().list_chat_members(chat.chat_id)
    except FeishuApiError as exc:
        raise HTTPException(status_code=502, detail=f"Feishu API error: {exc}") from exc
    existing_ids = set(
        session.scalars(
            select(MemberProfile.open_id)
            .join(
                MemberChatSubscription,
                MemberChatSubscription.member_profile_id == MemberProfile.id,
            )
            .where(MemberChatSubscription.chat_id == chat.chat_id)
        )
    )
    created = 0
    updated = 0
    for entry in fetched:
        open_id = entry.get("open_id")
        if not open_id:
            continue
        ensure_profile(session, chat.chat_id, open_id, name=entry.get("name"))
        if open_id in existing_ids:
            updated += 1
        else:
            created += 1
    record_audit(
        session,
        principal,
        "sync_members",
        "chat",
        chat.id,
        after={"total": len(fetched), "created": created, "updated": updated},
        ip_address=_ip(request),
    )
    session.commit()
    return {"total": len(fetched), "created": created, "updated": updated}


@router.get("/members")
def list_members(
    session: Annotated[Session, Depends(get_db)],
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str | None = None,
    chat_id: str | None = None,
    enabled: bool | None = None,
) -> dict[str, object]:
    recent_since = datetime.now(UTC) - timedelta(hours=24)
    filters: list[Any] = []
    if search:
        filters.append(
            or_(
                MemberProfile.name.ilike(f"%{search}%"),
                MemberProfile.open_id.ilike(f"%{search}%"),
                MemberProfile.research_direction.ilike(f"%{search}%"),
            )
        )
    if chat_id:
        filters.append(
            MemberProfile.id.in_(
                select(MemberChatSubscription.member_profile_id).where(
                    MemberChatSubscription.chat_id == chat_id
                )
            )
        )
    if enabled is not None:
        filters.append(MemberProfile.enabled.is_(enabled))
    total = session.scalar(select(func.count(MemberProfile.id)).where(*filters)) or 0
    members = list(
        session.scalars(
            select(MemberProfile)
            .where(*filters)
            .order_by(MemberProfile.updated_at.desc())
            .offset(_offset(page, page_size))
            .limit(page_size)
        )
    )
    items: list[dict[str, object]] = []
    if members:
        member_ids = [member.id for member in members]

        # Batch: all chat memberships for the 所属群 column
        chat_rows = session.execute(
            select(
                MemberChatSubscription.member_profile_id,
                FeishuChat.chat_id,
                FeishuChat.chat_name,
            )
            .join(FeishuChat, FeishuChat.chat_id == MemberChatSubscription.chat_id)
            .where(MemberChatSubscription.member_profile_id.in_(member_ids))
            .order_by(MemberChatSubscription.id)
        ).all()
        chats_by_member: dict[int, list[dict[str, object]]] = {}
        for member_profile_id, member_chat_id, member_chat_name in chat_rows:
            chats_by_member.setdefault(int(member_profile_id), []).append(
                {"chat_id": member_chat_id, "chat_name": member_chat_name}
            )

        # Batch: latest recommendation per member via DISTINCT ON
        latest_rows = session.execute(
            select(MemberRecommendation.member_profile_id, MemberRecommendation.recommended_at)
            .distinct(MemberRecommendation.member_profile_id)
            .where(MemberRecommendation.member_profile_id.in_(member_ids))
            .order_by(
                MemberRecommendation.member_profile_id,
                MemberRecommendation.recommended_at.desc(),
            )
        ).all()
        latest_by_member = {row[0]: row[1] for row in latest_rows}

        # Batch: recent recommendation counts per member
        recent_rows = session.execute(
            select(
                MemberRecommendation.member_profile_id,
                func.count(MemberRecommendation.id),
            )
            .where(
                MemberRecommendation.member_profile_id.in_(member_ids),
                MemberRecommendation.recommended_at >= recent_since,
            )
            .group_by(MemberRecommendation.member_profile_id)
        ).all()
        recent_by_member = {row[0]: row[1] for row in recent_rows}

        academic_status = direction_admin_view.status_by_open_id(
            session, {member.open_id for member in members}
        )
        for member in members:
            member_chats = chats_by_member.get(member.id, [])
            primary_chat_id = member.primary_chat_id or (
                member_chats[0]["chat_id"] if member_chats else None
            )
            primary_chat_name = next(
                (
                    str(item["chat_name"])
                    for item in member_chats
                    if item["chat_id"] == primary_chat_id and item["chat_name"]
                ),
                None,
            )
            items.append(
                {
                    **model_snapshot(member),
                    "chat_name": primary_chat_name,
                    "chats": member_chats,
                    "last_recommended_at": latest_by_member.get(member.id),
                    "recent_recommendation_count": recent_by_member.get(member.id, 0),
                    "academic_profile": academic_status.get(member.open_id, {"state": "unbound"}),
                }
            )
    return _page(items, total, page, page_size)


@router.get("/members/{member_id}/academic-profile")
def get_member_academic_profile(
    member_id: int,
    session: Annotated[Session, Depends(get_db)],
    _: Annotated[AdminPrincipal, Depends(require_admin)],
) -> dict[str, object]:
    member = session.get(MemberProfile, member_id)
    if member is None:
        raise HTTPException(status_code=404, detail="Member not found")
    return direction_admin_view.profile_view(session, member)


@router.post("/members", status_code=status.HTTP_201_CREATED)
def create_member(
    payload: MemberCreate,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    if session.scalar(select(FeishuChat.id).where(FeishuChat.chat_id == payload.chat_id)) is None:
        raise HTTPException(status_code=422, detail="Chat ID does not exist")
    member = profile_for_open_id(session, payload.open_id)
    if member is None:
        values = payload.model_dump()
        values.pop("chat_id", None)
        values["keywords"] = _clean_topics(payload.keywords)
        values["negative_keywords"] = _clean_topics(payload.negative_keywords)
        values["primary_chat_id"] = payload.chat_id
        member = MemberProfile(**values)
        session.add(member)
        session.flush()
    else:
        if payload.name:
            member.name = payload.name
        if payload.user_id:
            member.user_id = payload.user_id
        if not member.research_direction and payload.research_direction:
            member.research_direction = payload.research_direction
        if not member.keywords and payload.keywords:
            member.keywords = _clean_topics(payload.keywords)
        if not member.negative_keywords and payload.negative_keywords:
            member.negative_keywords = _clean_topics(payload.negative_keywords)
    ensure_subscription(session, payload.chat_id, member.id, source="admin")
    record_admin_update(member, source="admin_console")
    session.flush()
    record_audit(
        session,
        principal,
        "create",
        "member",
        member.id,
        after=model_snapshot(member),
        ip_address=_ip(request),
    )
    _commit_or_conflict(session, "This member already exists in the selected chat")
    return _encoded(member)


@router.patch("/members/{member_id}")
def update_member(
    member_id: int,
    payload: MemberUpdate,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    member = session.get(MemberProfile, member_id)
    if member is None:
        raise HTTPException(status_code=404, detail="Member not found")
    before = model_snapshot(member)
    values = payload.model_dump(exclude_unset=True)
    if values.get("research_direction") is not None:
        from app.services.research_directions import legacy_write_blocked

        if legacy_write_blocked(session, member.open_id):
            raise HTTPException(
                status_code=409,
                detail="该成员已有本人确认的研究方向；请让成员到门户更新，管理端不能覆盖确认版本",
            )
    for key in ("keywords", "negative_keywords"):
        if values.get(key) is not None:
            values[key] = _clean_topics(values[key])
    for key, value in values.items():
        setattr(member, key, value)
    session.flush()
    record_admin_update(member, source="admin_console")
    session.flush()
    record_audit(
        session,
        principal,
        "update",
        "member",
        member.id,
        before=before,
        after=model_snapshot(member),
        ip_address=_ip(request),
    )
    session.commit()
    return _encoded(member)


@router.get("/members/{member_id}/profile-events")
def list_member_profile_events(
    member_id: int,
    session: Annotated[Session, Depends(get_db)],
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, object]:
    member = session.get(MemberProfile, member_id)
    if member is None:
        raise HTTPException(status_code=404, detail="Member not found")
    total = (
        session.scalar(
            select(func.count(ProfileEvent.id)).where(ProfileEvent.member_profile_id == member_id)
        )
        or 0
    )
    events = list(
        session.scalars(
            select(ProfileEvent)
            .where(ProfileEvent.member_profile_id == member_id)
            .order_by(ProfileEvent.created_at.desc())
            .limit(limit)
        )
    )
    return {
        "items": [model_snapshot(event) for event in events],
        "total": total,
    }


@router.delete("/members/{member_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_member(
    member_id: int,
    payload: DeleteConfirmation,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
    chat_id: str | None = Query(default=None),
) -> None:
    member = session.get(MemberProfile, member_id)
    if member is None:
        raise HTTPException(status_code=404, detail="Member not found")
    if payload.confirmation not in {str(member.id), member.open_id, member.name}:
        raise HTTPException(status_code=400, detail="Confirmation does not match member name or ID")
    if chat_id:
        subscription = session.scalar(
            select(MemberChatSubscription).where(
                MemberChatSubscription.member_profile_id == member.id,
                MemberChatSubscription.chat_id == chat_id,
            )
        )
        if subscription is None:
            raise HTTPException(status_code=404, detail="Member is not in this chat")
        session.delete(subscription)
        record_audit(
            session,
            principal,
            "leave_chat",
            "member",
            member.id,
            before={"chat_id": chat_id},
            ip_address=_ip(request),
        )
        session.commit()
        return
    before = model_snapshot(member)
    session.delete(member)
    record_audit(
        session, principal, "delete", "member", member.id, before=before, ip_address=_ip(request)
    )
    session.commit()


@router.get("/follow-stats")
def admin_follow_stats(
    session: Annotated[Session, Depends(get_db)],
    _: Annotated[AdminPrincipal, Depends(require_admin)],
    days: int = Query(default=30, ge=1, le=365),
) -> dict[str, object]:
    return follow_stats(session, days=days)


@router.get("/follow-submissions")
def admin_list_follow_submissions(
    session: Annotated[Session, Depends(get_db)],
    _: Annotated[AdminPrincipal, Depends(require_admin)],
    status: str | None = Query(default=None),
    chat_id: str | None = Query(default=None),
) -> dict[str, object]:
    return {
        "items": list_submissions(session, status=status, chat_id=chat_id)
    }


@router.get("/follow-bindings")
def admin_list_follow_bindings(
    session: Annotated[Session, Depends(get_db)],
    _: Annotated[AdminPrincipal, Depends(require_admin)],
    chat_id: str | None = Query(default=None),
) -> dict[str, object]:
    return {"items": list_group_bindings(session, chat_id=chat_id)}


@router.delete("/follow-bindings/{binding_id}")
def admin_remove_follow_binding(
    binding_id: int,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    if not remove_group_binding(session, binding_id):
        raise HTTPException(status_code=404, detail="群级关注不存在")
    record_audit(
        session,
        principal,
        "delete",
        "follow_binding",
        binding_id,
        ip_address=_ip(request),
    )
    session.commit()
    return {"status": "removed"}


@router.post("/follow-submissions/{submission_id}/approve")
def admin_approve_follow_submission(
    submission_id: int,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
    note: str | None = Query(default=None),
) -> dict[str, object]:
    try:
        result = review_submission(
            session,
            submission_id=submission_id,
            approve=True,
            note=note,
            reviewer_admin_id=principal.user_id,
        )
        record_audit(
            session,
            principal,
            "approve",
            "follow_submission",
            submission_id,
            after=result,
            ip_address=_ip(request),
        )
        session.commit()
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result


@router.post("/follow-submissions/{submission_id}/reject")
def admin_reject_follow_submission(
    submission_id: int,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
    note: str | None = Query(default=None),
) -> dict[str, object]:
    try:
        result = review_submission(
            session,
            submission_id=submission_id,
            approve=False,
            note=note,
            reviewer_admin_id=principal.user_id,
        )
        record_audit(
            session,
            principal,
            "reject",
            "follow_submission",
            submission_id,
            after=result,
            ip_address=_ip(request),
        )
        session.commit()
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result


@router.post("/members/{member_id}/digest", status_code=status.HTTP_202_ACCEPTED)
def trigger_member_digest(
    member_id: int,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, str]:
    member = session.get(MemberProfile, member_id)
    if member is None:
        raise HTTPException(status_code=404, detail="Member not found")
    if not member.enabled:
        raise HTTPException(status_code=409, detail="Member profile is disabled")
    if not member.research_direction and not member.keywords:
        raise HTTPException(status_code=409, detail="Member has no research direction or keywords")
    chat_id_value = member.primary_chat_id or session.scalar(
        select(MemberChatSubscription.chat_id)
        .where(MemberChatSubscription.member_profile_id == member.id)
        .order_by(MemberChatSubscription.id)
        .limit(1)
    )
    if chat_id_value is None:
        raise HTTPException(status_code=409, detail="Member has no chat subscription")
    chat = session.scalar(select(FeishuChat).where(FeishuChat.chat_id == chat_id_value))
    if chat is None or not chat.enabled:
        raise HTTPException(status_code=409, detail="Member's Feishu chat is disabled or missing")
    job_id, task_id = enqueue_member_digest(member.id, chat_id_value, session=session)
    record_audit(
        session,
        principal,
        "trigger_digest",
        "member",
        member.id,
        after={"job_id": job_id},
        ip_address=_ip(request),
    )
    session.commit()
    return {"job_id": job_id, "task_id": task_id}


@router.get("/papers")
def list_papers(
    session: Annotated[Session, Depends(get_db)],
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str | None = None,
    source: str | None = None,
) -> dict[str, object]:
    filters: list[Any] = []
    if search:
        filters.append(
            or_(Paper.title.ilike(f"%{search}%"), Paper.external_id.ilike(f"%{search}%"))
        )
    if source:
        filters.append(Paper.source == source)
    total = session.scalar(select(func.count(Paper.id)).where(*filters)) or 0
    rows = session.execute(
        select(Paper, PaperSummary.summary_zh)
        .outerjoin(PaperSummary, PaperSummary.paper_id == Paper.id)
        .where(*filters)
        .order_by(Paper.published_at.desc())
        .offset(_offset(page, page_size))
        .limit(page_size)
    )
    items = [{**model_snapshot(paper), "summary_zh": summary} for paper, summary in rows]
    return _page(items, total, page, page_size)


@router.get("/papers/{paper_id}")
def paper_detail(paper_id: int, session: Annotated[Session, Depends(get_db)]) -> dict[str, object]:
    paper = session.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=404, detail="Paper not found")
    summary = session.scalar(select(PaperSummary).where(PaperSummary.paper_id == paper_id))
    matches = [
        {**model_snapshot(match), "member_name": member.name, "member_open_id": member.open_id}
        for match, member in session.execute(
            select(PaperMatch, MemberProfile)
            .join(MemberProfile, MemberProfile.id == PaperMatch.member_profile_id)
            .where(PaperMatch.paper_id == paper_id)
            .order_by(PaperMatch.score.desc())
        )
    ]
    pushes = list(
        session.scalars(
            select(PushLog).where(PushLog.paper_id == paper_id).order_by(PushLog.created_at.desc())
        )
    )
    return _encoded(
        {
            **model_snapshot(paper),
            "summary": model_snapshot(summary) if summary else None,
            "matches": matches,
            "pushes": pushes,
        }
    )


@router.post("/papers", status_code=status.HTTP_201_CREATED)
def create_paper(
    payload: PaperCreate,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    paper = Paper(
        **payload.model_dump(),
        authors_norm=normalize_authors(payload.authors),
        venue_key=extract_venue_key({"origin": "admin"}),
        raw={"origin": "admin"},
    )
    session.add(paper)
    session.flush()
    record_audit(
        session,
        principal,
        "create",
        "paper",
        paper.id,
        after=model_snapshot(paper),
        ip_address=_ip(request),
    )
    _commit_or_conflict(session, "A paper with this source and external ID already exists")
    return _encoded(paper)


@router.patch("/papers/{paper_id}")
def update_paper(
    paper_id: int,
    payload: PaperUpdate,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    paper = session.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=404, detail="Paper not found")
    before = model_snapshot(paper)
    values = payload.model_dump(exclude_unset=True)
    for key, value in values.items():
        setattr(paper, key, value)
    if "authors" in values:
        paper.authors_norm = normalize_authors(paper.authors)
    from app.services.paper_reviews import invalidate_changed_review

    invalidate_changed_review(session, paper)
    session.flush()
    record_audit(
        session,
        principal,
        "update",
        "paper",
        paper.id,
        before=before,
        after=model_snapshot(paper),
        ip_address=_ip(request),
    )
    session.commit()
    return _encoded(paper)


@router.delete("/papers/{paper_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_paper(
    paper_id: int,
    payload: DeleteConfirmation,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> None:
    paper = session.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=404, detail="Paper not found")
    if payload.confirmation not in {str(paper.id), paper.external_id}:
        raise HTTPException(status_code=400, detail="Confirmation does not match paper ID")
    before = model_snapshot(paper)
    session.delete(paper)
    record_audit(
        session, principal, "delete", "paper", paper.id, before=before, ip_address=_ip(request)
    )
    session.commit()


@router.post("/papers/{paper_id}/reanalyze", status_code=status.HTTP_202_ACCEPTED)
def reanalyze_paper(
    paper_id: int,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
    chat_id: str | None = None,
) -> dict[str, str]:
    if session.get(Paper, paper_id) is None:
        raise HTTPException(status_code=404, detail="Paper not found")
    job_id, task_id = enqueue_paper_analysis(paper_id, chat_id, session=session)
    record_audit(
        session,
        principal,
        "reanalyze",
        "paper",
        paper_id,
        after={"job_id": job_id},
        ip_address=_ip(request),
    )
    session.commit()
    return {"job_id": job_id, "task_id": task_id}


@router.get("/matches")
def list_matches(
    session: Annotated[Session, Depends(get_db)],
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str | None = None,
    min_score: int | None = Query(default=None, ge=0, le=100),
    match_type: str | None = Query(default=None),
) -> dict[str, object]:
    filters: list[Any] = []
    if search:
        filters.append(
            or_(Paper.title.ilike(f"%{search}%"), MemberProfile.name.ilike(f"%{search}%"))
        )
    if min_score is not None:
        filters.append(PaperMatch.score >= min_score)
    if match_type is not None:
        allowed = {"precise", "explore", "group_popular"}
        if match_type not in allowed:
            raise HTTPException(
                status_code=400,
                detail=f"match_type must be one of {sorted(allowed)}",
            )
        filters.append(PaperMatch.match_type == match_type)
    base = select(PaperMatch).join(Paper).join(MemberProfile).where(*filters)
    total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = session.execute(
        select(PaperMatch, Paper.title, MemberProfile.name, MemberProfile.open_id)
        .join(Paper, Paper.id == PaperMatch.paper_id)
        .join(MemberProfile, MemberProfile.id == PaperMatch.member_profile_id)
        .where(*filters)
        .order_by(PaperMatch.created_at.desc())
        .offset(_offset(page, page_size))
        .limit(page_size)
    )
    items = [
        {
            **model_snapshot(match),
            "paper_title": title,
            "member_name": name,
            "member_open_id": open_id,
        }
        for match, title, name, open_id in rows
    ]
    return _page(items, total, page, page_size)


@router.delete("/matches/{match_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_match(
    match_id: int,
    payload: DeleteConfirmation,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> None:
    match = session.get(PaperMatch, match_id)
    if match is None:
        raise HTTPException(status_code=404, detail="Match not found")
    if payload.confirmation != str(match.id):
        raise HTTPException(status_code=400, detail="Confirmation does not match match ID")
    before = model_snapshot(match)
    session.delete(match)
    record_audit(
        session, principal, "delete", "match", match.id, before=before, ip_address=_ip(request)
    )
    session.commit()


@router.get("/push-logs")
def list_push_logs(
    session: Annotated[Session, Depends(get_db)],
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status_filter: str | None = Query(default=None, alias="status"),
    channel: str | None = None,
    chat_id: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> dict[str, object]:
    filters: list[Any] = []
    if status_filter:
        filters.append(PushLog.status == status_filter)
    if channel:
        filters.append(PushLog.channel == channel)
    if chat_id:
        filters.append(PushLog.chat_id == chat_id)
    if date_from:
        filters.append(PushLog.created_at >= datetime.combine(date_from, time.min, tzinfo=UTC))
    if date_to:
        filters.append(
            PushLog.created_at < datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=UTC)
        )
    total = session.scalar(select(func.count(PushLog.id)).where(*filters)) or 0
    rows = session.execute(
        select(PushLog, Paper.title)
        .join(Paper, Paper.id == PushLog.paper_id)
        .where(*filters)
        .order_by(PushLog.created_at.desc())
        .offset(_offset(page, page_size))
        .limit(page_size)
    )
    items = [{**model_snapshot(log), "paper_title": title} for log, title in rows]
    return _page(items, total, page, page_size)


@router.post("/push-logs/{push_id}/retry", status_code=status.HTTP_202_ACCEPTED)
def retry_push(
    push_id: int,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, str]:
    log = session.get(PushLog, push_id)
    if log is None:
        raise HTTPException(status_code=404, detail="Push log not found")
    job_id, task_id = enqueue_repush(push_id, session=session)
    record_audit(
        session,
        principal,
        "retry",
        "push",
        push_id,
        after={"job_id": job_id},
        ip_address=_ip(request),
    )
    session.commit()
    return {"job_id": job_id, "task_id": task_id}


@router.get("/jobs")
def list_jobs(
    session: Annotated[Session, Depends(get_db)],
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status_filter: str | None = Query(default=None, alias="status"),
    kind: str | None = None,
    chat_id: str | None = None,
) -> dict[str, object]:
    filters: list[Any] = []
    if status_filter:
        filters.append(JobRun.status == status_filter)
    if kind:
        filters.append(JobRun.kind == kind)
    if chat_id:
        filters.append(JobRun.chat_id == chat_id)
    total = session.scalar(select(func.count(JobRun.id)).where(*filters)) or 0
    items = list(
        session.scalars(
            select(JobRun)
            .where(*filters)
            .order_by(JobRun.created_at.desc())
            .offset(_offset(page, page_size))
            .limit(page_size)
        )
    )
    return _page(items, total, page, page_size)


@router.post("/jobs/{job_id}/retry", status_code=status.HTTP_202_ACCEPTED)
def retry_job(
    job_id: str,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, str]:
    job = session.get(JobRun, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.status not in {
        JobStatus.FAILED.value,
        JobStatus.SKIPPED.value,
        JobStatus.CANCELLED.value,
    }:
        raise HTTPException(status_code=409, detail="Only failed or skipped jobs can be retried")
    query = job.parameters.get("query")
    max_results = job.parameters.get("max_results")
    if job.kind == "paper_discovery" and job.chat_id:
        from app.workers.paper_tasks import enqueue_catalog

        new_job_id = enqueue_catalog(job.chat_id, force=True, session=session)
        new_job = session.get(JobRun, new_job_id)
        task_id = str(new_job.celery_task_id) if new_job else ""
    elif job.kind in {"news_digest", "manual_news_digest"} and job.chat_id:
        new_job_id, task_id = enqueue_news_digest(job.chat_id, force=True, session=session)
    else:
        new_job_id, task_id = enqueue_digest(
            f"retry_{job.kind}"[:64],
            job.chat_id,
            query=str(query) if query else None,
            max_results=int(max_results) if isinstance(max_results, int) else None,
            session=session,
        )
    record_audit(
        session,
        principal,
        "retry",
        "job",
        job.id,
        after={"job_id": new_job_id},
        ip_address=_ip(request),
    )
    session.commit()
    return {"job_id": new_job_id, "task_id": task_id}


@router.post("/jobs/{job_id}/cancel")
def cancel_job(
    job_id: str,
    payload: CancelJobRequest,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, str]:
    job = session.get(JobRun, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    terminal_statuses = {
        JobStatus.COMPLETED.value,
        JobStatus.FAILED.value,
        JobStatus.SKIPPED.value,
        JobStatus.CANCELLED.value,
    }
    if job.status in terminal_statuses:
        raise HTTPException(status_code=409, detail="This job has already finished")

    redis = get_redis()
    redis.set(cancellation_key(job.id), "1", ex=3600)
    if job.celery_task_id:
        if payload.force:
            celery_app.control.revoke(job.celery_task_id, terminate=True, signal="SIGTERM")
        else:
            celery_app.control.revoke(job.celery_task_id)
    child_task_ids = session.scalars(
        select(JobPaper.celery_task_id).where(
            JobPaper.job_id == job.id,
            JobPaper.celery_task_id.is_not(None),
        )
    )
    for child_task_id in child_task_ids:
        celery_app.control.revoke(
            child_task_id,
            terminate=payload.force,
            signal="SIGTERM" if payload.force else None,
        )

    before = model_snapshot(job)
    if job.status == JobStatus.PENDING.value or payload.force:
        mark_job_cancelled(job, forced=payload.force)
        if payload.force:
            redis.delete(f"research-radar:pipeline:{job.chat_id or 'all'}")
            if job.chat_id:
                redis.delete(personalized_lock_key(job.chat_id))
    else:
        mark_job_cancel_requested(job)
    record_audit(
        session,
        principal,
        "force_cancel" if payload.force else "cancel",
        "job",
        job.id,
        before=before,
        after=model_snapshot(job),
        ip_address=_ip(request),
    )
    session.commit()
    return {"job_id": job.id, "status": job.status}


@router.delete("/jobs/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_job(
    job_id: str,
    payload: DeleteConfirmation,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> None:
    job = session.get(JobRun, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.status in {
        JobStatus.PENDING.value,
        JobStatus.RUNNING.value,
        JobStatus.CANCEL_REQUESTED.value,
    }:
        raise HTTPException(status_code=409, detail="Pending or running jobs cannot be deleted")
    if payload.confirmation != job.id:
        raise HTTPException(status_code=400, detail="Confirmation does not match job ID")
    before = model_snapshot(job)
    session.delete(job)
    record_audit(
        session, principal, "delete", "job", job.id, before=before, ip_address=_ip(request)
    )
    session.commit()


@router.get("/command-logs")
def list_commands(
    session: Annotated[Session, Depends(get_db)],
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str | None = None,
    status_filter: str | None = Query(default=None, alias="status"),
) -> dict[str, object]:
    filters: list[Any] = []
    if search:
        filters.append(
            or_(
                CommandLog.raw_message.ilike(f"%{search}%"), CommandLog.command.ilike(f"%{search}%")
            )
        )
    if status_filter:
        filters.append(CommandLog.status == status_filter)
    total = session.scalar(select(func.count(CommandLog.id)).where(*filters)) or 0
    items = list(
        session.scalars(
            select(CommandLog)
            .where(*filters)
            .order_by(CommandLog.created_at.desc())
            .offset(_offset(page, page_size))
            .limit(page_size)
        )
    )
    return _page(items, total, page, page_size)


@router.post("/command-logs/cleanup")
def cleanup_commands(
    payload: BulkCleanupRequest,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, int]:
    result = cast(
        CursorResult[Any],
        session.execute(delete(CommandLog).where(CommandLog.created_at < payload.before)),
    )
    count = int(result.rowcount or 0)
    record_audit(
        session,
        principal,
        "cleanup",
        "command_log",
        None,
        after={"deleted": count, "before": payload.before.isoformat()},
        ip_address=_ip(request),
    )
    session.commit()
    return {"deleted": count}


@router.get("/feedback")
def list_feedback(
    session: Annotated[Session, Depends(get_db)],
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    action: str | None = None,
    member_id: int | None = None,
    paper_id: int | None = None,
) -> dict[str, object]:
    filters: list[Any] = []
    if action:
        filters.append(MemberFeedback.action == action)
    if member_id is not None:
        filters.append(MemberFeedback.member_profile_id == member_id)
    if paper_id is not None:
        filters.append(MemberFeedback.paper_id == paper_id)
    total = session.scalar(select(func.count(MemberFeedback.id)).where(*filters)) or 0
    rows = session.execute(
        select(MemberFeedback, MemberProfile, Paper)
        .join(MemberProfile, MemberProfile.id == MemberFeedback.member_profile_id)
        .join(Paper, Paper.id == MemberFeedback.paper_id)
        .where(*filters)
        .order_by(MemberFeedback.created_at.desc())
        .offset(_offset(page, page_size))
        .limit(page_size)
    ).all()
    items = [
        {
            **model_snapshot(feedback),
            "member_name": member.name,
            "member_open_id": member.open_id,
            "paper_title": paper.title,
            "paper_source": paper.source,
            "paper_external_id": paper.external_id,
        }
        for feedback, member, paper in rows
    ]
    return _page(items, total, page, page_size)


@router.get("/feedback/stats")
def feedback_stats(session: Annotated[Session, Depends(get_db)]) -> dict[str, object]:
    total = session.scalar(select(func.count(MemberFeedback.id))) or 0
    rows = session.execute(
        select(MemberFeedback.action, func.count(MemberFeedback.id)).group_by(MemberFeedback.action)
    ).all()
    by_action = {str(action): int(count) for action, count in rows}
    return {"total": int(total), "by_action": by_action}


@router.get("/comments")
def list_comments(
    session: Annotated[Session, Depends(get_db)],
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    q: str | None = None,
    chat_id: str | None = None,
    sentiment: str | None = None,
) -> dict[str, object]:
    filters: list[Any] = []
    if chat_id:
        filters.append(PaperComment.chat_id == chat_id)
    if sentiment:
        filters.append(PaperComment.sentiment == sentiment)
    keyword = (q or "").strip()
    if keyword:
        like = f"%{keyword}%"
        filters.append(
            or_(
                PaperComment.content.ilike(like),
                Paper.title.ilike(like),
                MemberProfile.name.ilike(like),
            )
        )
    join_base = (
        select(PaperComment, MemberProfile, Paper, FeishuChat.chat_name)
        .join(MemberProfile, MemberProfile.id == PaperComment.member_profile_id)
        .join(Paper, Paper.id == PaperComment.paper_id)
        .outerjoin(FeishuChat, FeishuChat.chat_id == PaperComment.chat_id)
    )
    total = (
        session.scalar(
            select(func.count(PaperComment.id))
            .join(MemberProfile, MemberProfile.id == PaperComment.member_profile_id)
            .join(Paper, Paper.id == PaperComment.paper_id)
            .where(*filters)
        )
        or 0
    )
    rows = session.execute(
        join_base.where(*filters)
        .order_by(PaperComment.created_at.desc(), PaperComment.id.desc())
        .offset(_offset(page, page_size))
        .limit(page_size)
    ).all()
    missing_names = {
        profile.open_id for _, profile, _, _ in rows if not (profile.name or "").strip()
    }
    fallback_names = resolve_member_names(session, missing_names)
    items = [
        {
            "id": comment.id,
            "member_name": (member.name or "").strip()
            or fallback_names.get(member.open_id)
            or "组员",
            "member_open_id": member.open_id,
            "chat_id": comment.chat_id,
            "chat_name": chat_name,
            "paper_id": paper.id,
            "paper_title": paper.title,
            "paper_url": paper.url,
            "content": comment.content,
            "sentiment": comment.sentiment,
            "topics": list(comment.topics or []),
            "analysis_status": comment.analysis_status,
            "created_at": jsonable_encoder(comment.created_at),
        }
        for comment, member, paper, chat_name in rows
    ]
    return _page(items, int(total), page, page_size)


@router.get("/comments/stats")
def comment_stats(session: Annotated[Session, Depends(get_db)]) -> dict[str, object]:
    total = session.scalar(select(func.count(PaperComment.id))) or 0
    rows = session.execute(
        select(PaperComment.sentiment, func.count(PaperComment.id)).group_by(PaperComment.sentiment)
    ).all()
    by_sentiment = {str(sentiment): int(count) for sentiment, count in rows if sentiment}
    return {"total": int(total), "by_sentiment": by_sentiment}


@router.get("/audit-logs")
def list_audits(
    session: Annotated[Session, Depends(get_db)],
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    action: str | None = None,
    resource_type: str | None = None,
) -> dict[str, object]:
    filters: list[Any] = []
    if action:
        filters.append(AdminAuditLog.action == action)
    if resource_type:
        filters.append(AdminAuditLog.resource_type == resource_type)
    total = session.scalar(select(func.count(AdminAuditLog.id)).where(*filters)) or 0
    items = list(
        session.scalars(
            select(AdminAuditLog)
            .where(*filters)
            .order_by(AdminAuditLog.created_at.desc())
            .offset(_offset(page, page_size))
            .limit(page_size)
        )
    )
    return _page(items, total, page, page_size)


@router.get("/system/status")
def system_status() -> dict[str, object]:
    now = datetime.now(UTC)
    services: list[dict[str, object]] = [
        {"key": "api", "name": "API", "status": "healthy", "detail": "当前请求正常"}
    ]
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        services.append(
            {
                "key": "postgres",
                "name": "PostgreSQL",
                "status": "healthy",
                "detail": "连接与查询正常",
            }
        )
    except Exception as exc:
        services.append(
            {
                "key": "postgres",
                "name": "PostgreSQL",
                "status": "offline",
                "detail": str(exc)[:200],
            }
        )
    try:
        redis = get_redis(decode_responses=True)
        redis.ping()
        services.append(
            {"key": "redis", "name": "Redis", "status": "healthy", "detail": "连接正常"}
        )
        for key, name in (("celery", "Celery Worker / Beat"), ("feishu", "飞书长连接")):
            raw = redis.get(f"research-radar:heartbeat:{key}")
            raw_text = raw.decode() if isinstance(raw, bytes) else raw
            last_seen = datetime.fromisoformat(raw_text) if raw_text else None
            age = (now - last_seen).total_seconds() if last_seen else None
            state = "healthy" if age is not None and age <= 180 else "offline"
            services.append(
                {
                    "key": key,
                    "name": name,
                    "status": state,
                    "last_seen": last_seen,
                    "detail": "心跳正常" if state == "healthy" else "超过 180 秒未收到心跳",
                }
            )
    except (RedisError, ValueError) as exc:
        services.append(
            {"key": "redis", "name": "Redis", "status": "offline", "detail": str(exc)[:200]}
        )
    return _encoded({"checked_at": now, "services": services})
