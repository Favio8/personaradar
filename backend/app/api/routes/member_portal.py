from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from app.api.security import MemberPrincipal, require_member
from app.core.config import get_settings
from app.db.models import (
    FeishuChat,
    MemberBookmark,
    MemberFeedback,
    MemberProfile,
    MemberRecommendation,
    NewsFeed,
    NewsItem,
    NewsMatch,
    NewsPushLog,
    Paper,
    PaperComment,
    PaperSummary,
)
from app.db.session import get_db
from app.schemas.member_portal import (
    MemberFeedbackRequest,
    MemberFollowCreate,
    MemberFollowReviewRequest,
    MemberFollowSubmitRequest,
    MemberFollowUpdate,
    MemberNewsFeedsUpdate,
    MemberPaperSourcePrefsUpdate,
    MemberProfileSelfUpdate,
    PaperCommentRequest,
)
from app.services.cards import venue_from_raw
from app.services.feedback import ALLOWED_ACTIONS, INTEREST_ACTIONS, handle_feedback
from app.services.follow_groups import (
    list_submissions,
    review_submission,
    submit_follow,
)
from app.services.follow_service import (
    create_follow,
    delete_follow,
    follow_matches,
    list_follows,
    paper_sources_payload,
    set_paper_source_prefs,
    update_follow,
)
from app.services.member_chats import (
    chat_ids_for_open_id,
    chats_for_profile,
    profile_for_open_id,
    subscriptions_for_profile,
)
from app.services.member_names import resolve_member_names
from app.services.news_feeds import (
    NewsFeedPrefError,
    count_member_news_pushed,
    effective_feed_ids_for_open_id,
    list_member_feed_options,
    save_member_feed_prefs,
)
from app.services.profile_learning import record_admin_update
from app.services.recommendation_filters import (
    COLLECTION_FILTERS,
    TIER_FILTERS,
    CollectionFilter,
    FilterError,
    TierFilter,
    collection_condition,
    collection_facet_columns,
    delivery_date_expr,
    recommendation_conditions,
    resolve_recent_window,
    tier_condition,
    tier_facet_columns,
)

router = APIRouter(prefix="/api/member", tags=["member-portal"])
organization_router = APIRouter(prefix="/api/member", tags=["member-portal"])

COMMENT_PAGE_LIMIT = 50


def _own_profiles(session: Session, open_id: str) -> list[MemberProfile]:
    profile = profile_for_open_id(session, open_id)
    return [profile] if profile is not None else []


def _own_profile(session: Session, open_id: str) -> MemberProfile | None:
    return profile_for_open_id(session, open_id)


def _profile_bundle(session: Session, principal: MemberPrincipal) -> dict[str, object]:
    profile = _own_profile(session, principal.open_id)
    if profile is None:
        return {
            "profile": None,
            "chats": [],
            "follows": {"authors": [], "venues": [], "sources": []},
            "follows_enabled": get_settings().member_follows_enabled,
            "paper_sources": {
                "arxiv": True,
                "semantic_scholar": True,
                "pubmed": False,
                "openalex": True,
                "customized": False,
                "editable": get_settings().source_prefs_available,
                "openalex_available": (
                    get_settings().single_user_mode or get_settings().paper_discovery_enabled
                ),
            },
        }
    chats = chats_for_profile(session, profile.id)
    subscriptions = {
        subscription.chat_id: subscription
        for subscription in subscriptions_for_profile(session, profile.id)
    }
    follows = list_follows(session, principal.open_id)
    grouped: dict[str, list[dict[str, object]]] = {"authors": [], "venues": [], "sources": []}
    for item in follows:
        key = {
            "author": "authors",
            "venue": "venues",
            "source": "sources",
        }.get(str(item["kind"]))
        if key:
            grouped[key].append(item)
    has_confirmed = False
    settings = get_settings()
    if settings.use_confirmed_directions:
        from app.services.research_directions import direction_contexts_for_open_id

        has_confirmed = bool(direction_contexts_for_open_id(session, principal.open_id, limit=1))
    source_payload = paper_sources_payload(session, principal.open_id)
    return {
        "profile": {
            "member_profile_id": profile.id,
            "open_id": profile.open_id,
            "display_name": profile.name,
            "research_direction": profile.research_direction,
            "keywords": list(profile.keywords or []),
            "negative_keywords": list(profile.negative_keywords or []),
            "enabled": profile.enabled,
            "classic_enabled": profile.classic_enabled,
            "classic_available": settings.paper_classics_enabled,
            "updated_at": jsonable_encoder(profile.updated_at),
            "has_confirmed_directions": has_confirmed,
        },
        "chats": [
            {
                "chat_id": chat.chat_id,
                "chat_name": chat.chat_name,
                "member_profile_id": profile.id,
                "enabled": (
                    profile.enabled
                    and subscriptions.get(chat.chat_id) is not None
                    and subscriptions[chat.chat_id].enabled
                ),
            }
            for chat in chats
        ],
        "follows": grouped,
        "follows_enabled": settings.member_follows_enabled,
        "paper_sources": {
            **source_payload["items"],
            "customized": source_payload["customized"],
            "editable": settings.source_prefs_available,
            "openalex_available": settings.single_user_mode or settings.paper_discovery_enabled,
        },
    }


def _require_follows_enabled() -> None:
    if not get_settings().member_follows_enabled:
        raise HTTPException(status_code=403, detail="个人关注来源功能尚未开启")


def _chat_names(session: Session, chat_ids: list[str]) -> dict[str, str | None]:
    if not chat_ids:
        return {}
    rows = session.execute(
        select(FeishuChat.chat_id, FeishuChat.chat_name).where(FeishuChat.chat_id.in_(chat_ids))
    ).all()
    return {chat_id: chat_name for chat_id, chat_name in rows}


def _clean_topics(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value.strip() for value in values if value.strip()))


def _profile_topics(profile_data: object, layer: str) -> list[str]:
    if not isinstance(profile_data, dict):
        return []
    layer_value = profile_data.get(layer)
    if not isinstance(layer_value, dict):
        return []
    topics: list[str] = []
    for item in layer_value.get("directions") or []:
        topic = (
            str(item.get("name") or item.get("topic") or "").strip()
            if isinstance(item, dict)
            else str(item).strip()
        )
        if topic:
            topics.append(topic)
    return list(dict.fromkeys(topics))


@router.get("/overview")
def overview(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    profile = _own_profile(session, principal.open_id)
    profile_ids = [profile.id] if profile is not None else []
    chats = chats_for_profile(session, profile.id) if profile is not None else []
    chat_ids = [chat.chat_id for chat in chats]
    chat_names = _chat_names(session, chat_ids)
    subscriptions = (
        {
            subscription.chat_id: subscription
            for subscription in subscriptions_for_profile(session, profile.id)
        }
        if profile is not None
        else {}
    )

    total = 0
    pushed = 0
    by_channel: dict[str, int] = {}
    by_status: dict[str, int] = {}
    by_chat: dict[str, dict[str, object]] = {}
    feedback_counts: dict[str, int] = {}
    with_feedback = 0
    if profile_ids:
        for channel, status_value, chat_id, count in session.execute(
            select(
                MemberRecommendation.channel,
                MemberRecommendation.status,
                MemberRecommendation.chat_id,
                func.count(MemberRecommendation.id),
            )
            .where(MemberRecommendation.member_profile_id.in_(profile_ids))
            .group_by(
                MemberRecommendation.channel,
                MemberRecommendation.status,
                MemberRecommendation.chat_id,
            )
        ):
            count = int(count)
            total += count
            if status_value == "pushed":
                pushed += count
            by_channel[str(channel)] = by_channel.get(str(channel), 0) + count
            by_status[str(status_value)] = by_status.get(str(status_value), 0) + count
            bucket = by_chat.setdefault(
                str(chat_id),
                {"chat_id": str(chat_id), "chat_name": chat_names.get(str(chat_id)), "total": 0},
            )
            bucket["total"] = int(bucket["total"]) + count  # type: ignore[call-overload]

        for action, count in session.execute(
            select(MemberFeedback.action, func.count(MemberFeedback.id))
            .where(MemberFeedback.member_profile_id.in_(profile_ids))
            .group_by(MemberFeedback.action)
        ):
            feedback_counts[str(action)] = int(count)

        with_feedback = int(
            session.scalar(
                select(func.count(MemberRecommendation.id)).where(
                    MemberRecommendation.member_profile_id.in_(profile_ids),
                    MemberRecommendation.feedback.is_not(None),
                )
            )
            or 0
        )

    active_names: list[str] = []
    if get_settings().use_confirmed_directions:
        from app.services.research_directions import direction_contexts_for_open_id

        active_names = [
            str(item["name"])
            for item in direction_contexts_for_open_id(
                session, principal.open_id, limit=get_settings().rd_max_directions
            )
        ]
    interests = []
    if profile is not None:
        for chat in chats:
            interests.append(
                {
                    "chat_id": chat.chat_id,
                    "chat_name": chat.chat_name,
                    "member_profile_id": profile.id,
                    "research_direction": "、".join(active_names)
                    if active_names
                    else profile.research_direction,
                    "keywords": list(profile.keywords or []),
                    "inferred_topics": _profile_topics(profile.profile_data, "inferred"),
                    "temporary_topics": _profile_topics(profile.profile_data, "temporary"),
                }
            )

    return {
        "username": principal.username,
        "chats": [
            {
                "chat_id": chat.chat_id,
                "chat_name": chat.chat_name,
                "member_profile_id": profile.id,
                "enabled": (
                    profile.enabled
                    and subscriptions.get(chat.chat_id) is not None
                    and subscriptions[chat.chat_id].enabled
                ),
            }
            for chat in chats
        ]
        if profile is not None
        else [],
        "stats": {
            "total_recommendations": total,
            "pushed": pushed,
            "by_channel": by_channel,
            "by_status": by_status,
            "by_chat": list(by_chat.values()),
            "feedback_counts": feedback_counts,
            "feedback_rate": round(with_feedback / pushed, 4) if pushed else 0.0,
            "news_pushed": count_member_news_pushed(session, principal.open_id, chat_ids),
        },
        "interests": interests,
    }


@router.get("/news-feeds")
def get_member_news_feeds(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    return list_member_feed_options(session, principal.open_id)


@router.put("/news-feeds")
def update_member_news_feeds(
    payload: MemberNewsFeedsUpdate,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        result = save_member_feed_prefs(
            session,
            principal.open_id,
            feeds=[(item.feed_id, item.enabled) for item in payload.feeds],
            add_url=payload.add_url,
            add_name=payload.add_name,
            reset_to_default=payload.reset_to_default,
        )
    except NewsFeedPrefError as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    session.commit()
    return result


@router.get("/profile")
def get_profile_bundle(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    return _profile_bundle(session, principal)


@router.put("/profile")
def update_profile_bundle(
    payload: MemberProfileSelfUpdate,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    profile = _own_profile(session, principal.open_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="Member profile not found")
    single_user = get_settings().single_user_mode
    if single_user:
        session.refresh(profile, with_for_update=True)
    if payload.classic_enabled is not None:
        profile.classic_enabled = payload.classic_enabled
    if payload.research_direction is not None:
        from app.services.research_directions import legacy_write_blocked

        if not single_user and legacy_write_blocked(session, principal.open_id):
            raise HTTPException(
                status_code=409,
                detail="你已有已确认的研究方向，请到“我的研究方向”更新，避免绕过确认",
            )
        profile.research_direction = payload.research_direction.strip()
    if payload.keywords is not None:
        profile.keywords = _clean_topics(payload.keywords)
    if payload.negative_keywords is not None:
        profile.negative_keywords = _clean_topics(payload.negative_keywords)
    record_admin_update(profile, source="self_edit")
    session.commit()
    session.refresh(profile)
    return _profile_bundle(session, principal)


@router.get("/follows")
def get_follows(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    kind: str | None = Query(default=None, pattern="^(author|venue|source)$"),
) -> dict[str, object]:
    _require_follows_enabled()
    return {"items": list_follows(session, principal.open_id, kind=kind)}


@router.post("/follows", status_code=201)
def create_member_follow(
    payload: MemberFollowCreate,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    _require_follows_enabled()
    try:
        entity, follow, warnings = create_follow(
            session, open_id=principal.open_id, payload=payload
        )
        session.commit()
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "follow_id": follow.id,
        "entity_id": entity.id,
        "kind": entity.kind,
        "display_name": entity.display_name,
        "canonical_key": entity.canonical_key,
        "enabled": bool(follow.enabled),
        "warnings": warnings,
    }


@router.patch("/follows/{follow_id}")
def update_member_follow(
    follow_id: int,
    payload: MemberFollowUpdate,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    _require_follows_enabled()
    result = update_follow(
        session,
        open_id=principal.open_id,
        follow_id=follow_id,
        enabled=payload.enabled,
        weight=payload.weight,
        aliases=payload.aliases,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="关注不存在")
    session.commit()
    return result


@router.delete("/follows/{follow_id}", status_code=204)
def delete_member_follow(
    follow_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> None:
    _require_follows_enabled()
    if not delete_follow(session, open_id=principal.open_id, follow_id=follow_id):
        raise HTTPException(status_code=404, detail="关注不存在")
    session.commit()


@router.get("/follows/matches")
def get_follow_matches(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    days: int = Query(default=90, ge=1, le=365),
    limit: int = Query(default=50, ge=1, le=100),
) -> dict[str, object]:
    _require_follows_enabled()
    return {
        "items": follow_matches(
            session,
            open_id=principal.open_id,
            account_id=principal.account_id,
            days=days,
            limit=limit,
        )
    }


def _require_source_prefs_enabled() -> None:
    if not get_settings().source_prefs_available:
        raise HTTPException(status_code=403, detail="论文源开关功能尚未开启")


@router.get("/paper-sources")
def get_paper_sources(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    _require_source_prefs_enabled()
    return paper_sources_payload(session, principal.open_id)


@router.put("/paper-sources")
def update_paper_sources(
    payload: MemberPaperSourcePrefsUpdate,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    _require_source_prefs_enabled()
    result = set_paper_source_prefs(
        session,
        principal.open_id,
        {
            "arxiv": payload.arxiv,
            "semantic_scholar": payload.semantic_scholar,
            "pubmed": payload.pubmed,
            "openalex": payload.openalex,
        },
    )
    session.commit()
    return result


@organization_router.post("/follows/{follow_id}/submit", status_code=201)
def submit_member_follow(
    follow_id: int,
    payload: MemberFollowSubmitRequest,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    _require_follows_enabled()
    try:
        result = submit_follow(
            session,
            open_id=principal.open_id,
            follow_id=follow_id,
            chat_id=payload.chat_id,
            reason=payload.reason,
        )
        session.commit()
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result


@organization_router.get("/follow-submissions")
def get_my_follow_submissions(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    _require_follows_enabled()
    return {"items": list_submissions(session, open_id=principal.open_id, status=None)}


@organization_router.get("/follow-submissions/review")
def get_reviewable_follow_submissions(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    _require_follows_enabled()
    return {
        "items": list_submissions(
            session,
            status="pending",
            account_id=principal.account_id,
        )
    }


@organization_router.post("/follow-submissions/{submission_id}/review")
def review_follow_submission(
    submission_id: int,
    payload: MemberFollowReviewRequest,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    _require_follows_enabled()
    try:
        result = review_submission(
            session,
            submission_id=submission_id,
            approve=payload.approve,
            note=payload.note,
            reviewer_account_id=principal.account_id,
        )
        session.commit()
    except ValueError as exc:
        session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result


def _member_news_payload(item: NewsItem, feed: NewsFeed) -> dict[str, object]:
    raw = dict(item.raw or {})
    withdrawn = bool(raw.get("withdrawn"))
    invalid = withdrawn or bool(raw.get("correction_pending"))
    return {
        "id": item.id,
        "title": "来源已撤回" if withdrawn else item.title,
        "summary": "" if invalid else item.summary,
        "summary_zh": "" if invalid else item.summary_zh,
        "url": item.url,
        "original_url": None if withdrawn else item.original_url,
        "provider": str(raw.get("provider") or ""),
        "withdrawn": withdrawn,
        "correction_pending": bool(raw.get("correction_pending")),
        "author": item.author,
        "published_at": None
        if feed.source_kind == "lab_material"
        else jsonable_encoder(item.published_at),
        "submitted_at": jsonable_encoder(item.published_at)
        if feed.source_kind == "lab_material"
        else None,
        "original_year": raw.get("original_year"),
        "source_name": feed.name,
        "source_kind": feed.source_kind,
    }


@router.get("/news")
def list_member_news(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    chat_id: str | None = None,
    q: str | None = Query(default=None, max_length=200),
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    page: int = Query(default=1, ge=1, le=1_000_000),
    page_size: int = Query(default=20, ge=1, le=100),
) -> dict[str, object]:
    profiles = _own_profiles(session, principal.open_id)
    profile = profiles[0] if profiles else None
    chat_ids = chat_ids_for_open_id(session, principal.open_id)
    if not chat_ids:
        return {"items": [], "total": 0, "page": page, "page_size": page_size}
    if chat_id and chat_id not in chat_ids:
        return {"items": [], "total": 0, "page": page, "page_size": page_size}

    scoped_chats = [chat_id] if chat_id else chat_ids
    profile_by_chat = (
        {scoped_chat: profile.id for scoped_chat in scoped_chats} if profile is not None else {}
    )
    conditions: list[ColumnElement[bool]] = [
        NewsPushLog.status == "success",
        NewsPushLog.chat_id.in_(scoped_chats),
        NewsPushLog.pushed_to_open_ids.contains([principal.open_id]),
    ]
    if date_from:
        conditions.append(NewsPushLog.pushed_at >= date_from)
    if date_to:
        conditions.append(NewsPushLog.pushed_at <= date_to)
    if q and q.strip():
        needle = f"%{q.strip()}%"
        conditions.append(
            or_(
                NewsItem.title.ilike(needle),
                NewsItem.summary.ilike(needle),
                NewsItem.summary_zh.ilike(needle),
            )
        )

    total = int(
        session.scalar(
            select(func.count())
            .select_from(NewsPushLog)
            .join(NewsItem, NewsItem.id == NewsPushLog.news_item_id)
            .where(*conditions)
        )
        or 0
    )
    rows = session.execute(
        select(NewsPushLog, NewsItem, NewsFeed, FeishuChat.chat_name)
        .join(NewsItem, NewsItem.id == NewsPushLog.news_item_id)
        .join(NewsFeed, NewsFeed.id == NewsItem.feed_id)
        .join(FeishuChat, FeishuChat.chat_id == NewsPushLog.chat_id, isouter=True)
        .where(*conditions)
        .order_by(NewsPushLog.pushed_at.desc(), NewsPushLog.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    item_ids = [item.id for _log, item, _feed, _name in rows]
    profile_ids = [profile.id for profile in profiles]
    matches: list[NewsMatch] = []
    if item_ids and profile_ids:
        matches = list(
            session.scalars(
                select(NewsMatch).where(
                    NewsMatch.news_item_id.in_(item_ids),
                    NewsMatch.member_profile_id.in_(profile_ids),
                )
            )
        )
    match_by_key = {(match.news_item_id, match.member_profile_id): match for match in matches}
    visible_feeds = effective_feed_ids_for_open_id(session, principal.open_id)
    presentations = {}
    qualification_snapshots = {}
    alternate_ids: set[int] = set()
    for log, _, _, _ in rows:
        presentation = log.presentation or {}
        if isinstance(presentation.get("recipients"), dict):
            presentation = presentation["recipients"].get(principal.open_id, {})
        snapshot = (presentation.get("qualifications") or {}).get(principal.open_id)
        if isinstance(snapshot, dict):
            qualification_snapshots[log.id] = snapshot
        ids = [i for i in presentation.get("alternate_item_ids", []) if type(i) is int]
        presentations[log.id] = ids
        alternate_ids.update(ids)
    alternate_rows = (
        session.execute(
            select(NewsItem, NewsFeed)
            .join(NewsFeed, NewsItem.feed_id == NewsFeed.id)
            .where(
                NewsItem.id.in_(alternate_ids),
                NewsFeed.id.in_(visible_feeds),
                NewsFeed.enabled.is_(True),
            )
        ).all()
        if alternate_ids
        else []
    )
    from app.services.material_candidates import readable_news_ids

    all_news_items = [item for _, item, _, _ in rows] + [item for item, _ in alternate_rows]
    readable_ids = readable_news_ids(session, all_news_items, principal.account_id)
    alternates = {
        item.id: _member_news_payload(item, feed)
        for item, feed in alternate_rows
        if not (item.raw or {}).get("withdrawn")
        and not (item.raw or {}).get("correction_pending")
        and item.id in readable_ids
    }
    items = []
    for log, item, feed, chat_name in rows:
        news_payload = _member_news_payload(item, feed)
        source_visible = item.id in readable_ids
        if not source_visible:
            news_payload.update(
                title="原资料当前不可访问", summary="", summary_zh="", original_url=None
            )
        profile_id = profile_by_chat.get(log.chat_id)
        match = match_by_key.get((item.id, profile_id)) if profile_id is not None else None
        qualification = qualification_snapshots.get(log.id, {})
        items.append(
            {
                "id": log.id,
                "chat_id": log.chat_id,
                "chat_name": chat_name,
                "pushed_at": jsonable_encoder(log.pushed_at),
                "score": qualification.get("score", match.score if match is not None else None)
                if source_visible
                else None,
                "reason": qualification.get("reason", match.reason if match is not None else None)
                if source_visible
                else "原资料权限已变化",
                "qualification_recorded": bool(qualification),
                "matched_keywords": list(match.matched_keywords or [])
                if match is not None and source_visible
                else [],
                "news": {
                    **news_payload,
                    "alternate_sources": [
                        alternates[i] for i in presentations[log.id] if i in alternates
                    ],
                },
            }
        )
    return {"items": items, "total": total, "page": page, "page_size": page_size}


def _reading_summary(rec: MemberRecommendation) -> dict[str, object] | None:
    snapshot = (rec.combined_evidence or {}).get("decision_snapshot")
    if not isinstance(snapshot, dict):
        return None
    return {key: value for key, value in snapshot.items() if key != "local_note_html"}


@router.get("/recommendations")
def list_recommendations(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    chat_id: str | None = None,
    q: str | None = Query(default=None, max_length=200),
    channel: str | None = None,
    status: str | None = None,
    recommendation_id: int | None = Query(default=None, ge=1),
    recent_days: int | None = Query(default=None, ge=1, le=30),
    exclude_recent_days: Annotated[int | None, Query(ge=1, le=30)] = None,
    fallback_latest: bool = False,
    read_state: Literal["all", "unread", "read"] = "all",
    direction_id: int | None = Query(default=None, ge=1),
    tier: TierFilter = "all",
    collection: CollectionFilter = "all",
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    page: int = Query(default=1, ge=1, le=1_000_000),
    page_size: int = Query(default=20, ge=1, le=100),
) -> dict[str, object]:
    empty_facets = {"all": 0, **{name: 0 for name in TIER_FILTERS}}
    empty_collection_facets = {"all": 0, **{name: 0 for name in COLLECTION_FILTERS}}
    profiles = _own_profiles(session, principal.open_id)
    profile_ids = [profile.id for profile in profiles]
    if not profile_ids:
        return {
            "items": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
            "facets": empty_facets,
            "collection_facets": empty_collection_facets,
            "window_fallback": False,
            "window_date": None,
        }

    scope_conditions: list[ColumnElement[bool]] = [
        MemberRecommendation.member_profile_id.in_(profile_ids)
    ]
    if chat_id:
        scope_conditions.append(MemberRecommendation.chat_id == chat_id)
    if channel:
        scope_conditions.append(MemberRecommendation.channel == channel)
    if status:
        scope_conditions.append(MemberRecommendation.status == status)
    conditions: list[ColumnElement[bool]] = list(scope_conditions)
    if recommendation_id is not None:
        conditions.append(MemberRecommendation.id == recommendation_id)
    settings = get_settings()
    desktop = settings.desktop_managed and settings.single_user_mode
    delivery_date = delivery_date_expr(desktop)
    window_fallback = False
    window_date: str | None = None
    effective_recent_days = recent_days
    if desktop and recent_days is not None and fallback_latest and recommendation_id is None:
        window_start, window_end, window_fallback, window_date = resolve_recent_window(
            session,
            desktop=desktop,
            timezone=settings.schedule_timezone,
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
                desktop=desktop,
                timezone=settings.schedule_timezone,
                q=q,
                recent_days=effective_recent_days,
                exclude_recent_days=exclude_recent_days,
                read_state=read_state,
                direction_id=direction_id,
                date_from=date_from,
                date_to=date_to,
                focused=recommendation_id is not None,
            )
        )
    except FilterError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # Facet counts share every filter except tier and collection, so tab badges show
    # how many matches exist across all pages rather than on the current page.
    tier_cols = tier_facet_columns()
    coll_cols = collection_facet_columns()[1:]
    counted = session.execute(
        select(*tier_cols, *coll_cols)
        .select_from(MemberRecommendation)
        .join(Paper, Paper.id == MemberRecommendation.paper_id)
        .where(*conditions)
    ).one()
    all_count = int(counted[0] or 0)
    tier_offset = 1 + len(TIER_FILTERS)
    tier_values = tuple(counted[1:tier_offset])
    facets = {"all": all_count}
    facets.update(
        {
            name: int(tier_values[idx] or 0) if idx < len(tier_values) else 0
            for idx, name in enumerate(TIER_FILTERS)
        }
    )
    coll_values = tuple(counted[tier_offset:])
    collection_facets = {"all": all_count}
    collection_facets.update(
        {
            name: int(coll_values[idx] or 0) if idx < len(coll_values) else 0
            for idx, name in enumerate(COLLECTION_FILTERS)
        }
    )
    selected_tier = tier_condition(tier) if recommendation_id is None else None
    selected_collection = collection_condition(collection) if recommendation_id is None else None
    if selected_tier is not None:
        conditions.append(selected_tier)
    if selected_collection is not None:
        conditions.append(selected_collection)
    if selected_tier is not None and selected_collection is not None:
        total = int(
            session.scalar(
                select(func.count())
                .select_from(MemberRecommendation)
                .join(Paper, Paper.id == MemberRecommendation.paper_id)
                .where(*conditions)
            )
            or 0
        )
    elif selected_tier is not None:
        total = facets[tier]
    elif selected_collection is not None:
        total = collection_facets[collection]
    else:
        total = all_count

    base = (
        select(MemberRecommendation, Paper, PaperSummary, FeishuChat.chat_name)
        .join(Paper, Paper.id == MemberRecommendation.paper_id)
        .join(PaperSummary, PaperSummary.paper_id == Paper.id, isouter=True)
        .join(FeishuChat, FeishuChat.chat_id == MemberRecommendation.chat_id, isouter=True)
        .where(*conditions)
    )
    rows = session.execute(
        base.order_by(delivery_date.desc(), MemberRecommendation.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    paper_ids = [paper.id for _, paper, _, _ in rows]
    feedback_map: dict[int, list[str]] = {}
    comment_counts: dict[int, int] = {}
    if paper_ids:
        for paper_id, action in session.execute(
            select(MemberFeedback.paper_id, MemberFeedback.action).where(
                MemberFeedback.member_profile_id.in_(profile_ids),
                MemberFeedback.paper_id.in_(paper_ids),
                or_(
                    MemberFeedback.action != "read_later",
                    select(MemberBookmark.paper_id)
                    .where(
                        MemberBookmark.member_profile_id == MemberFeedback.member_profile_id,
                        MemberBookmark.paper_id == MemberFeedback.paper_id,
                    )
                    .exists(),
                ),
            ).order_by(MemberFeedback.created_at.desc(), MemberFeedback.id.desc())
        ):
            selected = feedback_map.setdefault(int(paper_id), [])
            if action in INTEREST_ACTIONS and any(
                value in INTEREST_ACTIONS for value in selected
            ):
                continue
            selected.append(str(action))
        requester_chat_ids = chat_ids_for_open_id(session, principal.open_id)
        if requester_chat_ids:
            for paper_id, count in session.execute(
                select(PaperComment.paper_id, func.count(PaperComment.id))
                .where(
                    PaperComment.paper_id.in_(paper_ids),
                    PaperComment.chat_id.in_(requester_chat_ids),
                )
                .group_by(PaperComment.paper_id)
            ):
                comment_counts[int(paper_id)] = int(count)

    read_times: dict[str, datetime] = {}
    if desktop and rows:
        from app.db.models import DesktopReadingState

        read_query = select(DesktopReadingState.identity, DesktopReadingState.read_at).where(
            DesktopReadingState.kind == "papers", DesktopReadingState.read_at.is_not(None),
            DesktopReadingState.identity.in_([str(rec.id) for rec, *_ in rows]),
        )
        read_times = {
            identity: read_at
            for identity, read_at in session.execute(read_query).all()
            if read_at is not None
        }
    items = [
        {
            "id": rec.id,
            "chat_id": rec.chat_id,
            "chat_name": chat_name,
            "channel": rec.channel,
            "content_lane": rec.content_lane,
            "review_id": rec.review_id,
            "status": rec.status,
            "score": rec.score,
            "reason": rec.reason,
            "decision": _reading_summary(rec),
            "direction_evidence": list(rec.direction_evidence or []),
            "rank": rec.rank,
            "recommended_at": jsonable_encoder(rec.recommended_at),
            "pushed_at": jsonable_encoder(rec.pushed_at),
            **({"read_at": jsonable_encoder(read_times.get(str(rec.id)))} if desktop else {}),
            "feedback_actions": feedback_map.get(paper.id, []),
            "comment_count": comment_counts.get(paper.id, 0),
            "paper": {
                "id": paper.id,
                "source": paper.source,
                "title": paper.title,
                "abstract": paper.abstract,
                "summary_zh": summary.summary_zh if summary is not None else None,
                "contributions": list(summary.contributions or []) if summary is not None else [],
                "keywords": list(summary.keywords or []) if summary is not None else [],
                "authors": list(paper.authors or []),
                "url": paper.url,
                "pdf_url": paper.pdf_url,
                "categories": list(paper.categories or []),
                "published_at": jsonable_encoder(paper.published_at),
                "venue": venue_from_raw(paper.raw),
            },
        }
        for rec, paper, summary, chat_name in rows
    ]
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "facets": facets,
        "collection_facets": collection_facets,
        "window_fallback": window_fallback,
        "window_date": window_date,
    }


@router.post("/feedback")
def submit_feedback(
    payload: MemberFeedbackRequest,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    if payload.action not in ALLOWED_ACTIONS:
        raise HTTPException(status_code=422, detail="Unsupported feedback action")
    profile_ids = [profile.id for profile in _own_profiles(session, principal.open_id)]
    recommended = bool(profile_ids) and (
        session.scalar(
            select(MemberRecommendation.id)
            .where(
                MemberRecommendation.member_profile_id.in_(profile_ids),
                MemberRecommendation.paper_id == payload.paper_id,
            )
            .limit(1)
        )
        is not None
    )
    if not recommended:
        raise HTTPException(status_code=404, detail="Paper was not recommended to you")

    # Same code path as Feishu card feedback: same table, same profile learning.
    result = handle_feedback(principal.open_id, payload.action, payload.paper_id, session=session)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=str(result.get("message", "feedback failed")))
    return {"ok": True, "duplicate": bool(result.get("duplicate", False))}


@organization_router.post("/comments")
def submit_comment(
    payload: PaperCommentRequest,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    content = payload.content.strip()
    if not content:
        raise HTTPException(status_code=422, detail="Comment content is required")
    profile_ids = [profile.id for profile in _own_profiles(session, principal.open_id)]
    if not profile_ids:
        raise HTTPException(status_code=404, detail="No member profile found")
    # Attribute the comment to the profile that actually received this paper.
    recommendation = session.scalar(
        select(MemberRecommendation)
        .where(
            MemberRecommendation.member_profile_id.in_(profile_ids),
            MemberRecommendation.paper_id == payload.paper_id,
        )
        .order_by(MemberRecommendation.recommended_at.desc())
    )
    if recommendation is None:
        raise HTTPException(status_code=404, detail="Paper was not recommended to you")
    duplicate = session.scalar(
        select(PaperComment.id).where(
            PaperComment.member_profile_id == recommendation.member_profile_id,
            PaperComment.paper_id == payload.paper_id,
            PaperComment.content == content,
        )
    )
    if duplicate is not None:
        raise HTTPException(status_code=409, detail="Identical comment already submitted")
    comment = PaperComment(
        member_profile_id=recommendation.member_profile_id,
        chat_id=recommendation.chat_id,
        paper_id=payload.paper_id,
        content=content,
    )
    session.add(comment)
    session.commit()
    session.refresh(comment)
    # Analysis and profile learning run async; failures never block the submit.
    from app.workers.tasks import enqueue_process_comment

    enqueue_process_comment(comment.id)
    return {
        "ok": True,
        "comment_id": comment.id,
        "paper_id": comment.paper_id,
        "content": comment.content,
        "created_at": jsonable_encoder(comment.created_at),
    }


@organization_router.get("/comments")
def list_comments(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    paper_id: int = Query(gt=0),
) -> dict[str, object]:
    """Group-shared comments for one paper: only commenters in the requester's
    own chats are visible (research-group scope, never cross-group)."""
    chat_ids = chat_ids_for_open_id(session, principal.open_id)
    if not chat_ids:
        return {"items": [], "total": 0, "paper_id": paper_id}
    rows = session.execute(
        select(PaperComment, MemberProfile)
        .join(MemberProfile, MemberProfile.id == PaperComment.member_profile_id)
        .where(
            PaperComment.paper_id == paper_id,
            PaperComment.chat_id.in_(chat_ids),
        )
        .order_by(PaperComment.created_at.desc(), PaperComment.id.desc())
        .limit(COMMENT_PAGE_LIMIT)
    ).all()
    chat_names = _chat_names(session, chat_ids)
    missing_names = {profile.open_id for _, profile in rows if not (profile.name or "").strip()}
    fallback_names = resolve_member_names(session, missing_names)
    items = [
        {
            "id": comment.id,
            "member_name": (profile.name or "").strip()
            or fallback_names.get(profile.open_id)
            or "组员",
            "chat_name": chat_names.get(comment.chat_id),
            "content": comment.content,
            "sentiment": comment.sentiment,
            "analysis_status": comment.analysis_status,
            "created_at": jsonable_encoder(comment.created_at),
        }
        for comment, profile in rows
    ]
    return {"items": items, "total": len(items), "paper_id": paper_id}


@organization_router.get("/comments/history")
def list_comment_history(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    chat_id: str | None = None,
    mine_only: bool = False,
    sentiment: str | None = None,
    q: str | None = None,
    page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(20, ge=1, le=100),
) -> dict[str, object]:
    """Aggregated comment feed across the requester's chats (group-shared,
    same scope as the per-paper panel), with an optional "only mine" filter."""
    profiles = _own_profiles(session, principal.open_id)
    chat_ids = chat_ids_for_open_id(session, principal.open_id)
    if chat_id is not None:
        if chat_id not in chat_ids:
            raise HTTPException(status_code=403, detail="Chat is not yours")
        chat_ids = [chat_id]
    if not chat_ids:
        return {"items": [], "total": 0, "page": page, "page_size": page_size}
    conditions: list[ColumnElement[bool]] = [PaperComment.chat_id.in_(chat_ids)]
    if mine_only:
        conditions.append(PaperComment.member_profile_id.in_([profile.id for profile in profiles]))
    if sentiment:
        conditions.append(PaperComment.sentiment == sentiment)
    keyword = (q or "").strip()
    if keyword:
        like = f"%{keyword}%"
        conditions.append(or_(PaperComment.content.ilike(like), Paper.title.ilike(like)))
    base = (
        select(PaperComment, MemberProfile, Paper)
        .join(MemberProfile, MemberProfile.id == PaperComment.member_profile_id)
        .join(Paper, Paper.id == PaperComment.paper_id)
        .where(*conditions)
    )
    total = (
        session.scalar(
            select(func.count(PaperComment.id))
            .join(MemberProfile, MemberProfile.id == PaperComment.member_profile_id)
            .join(Paper, Paper.id == PaperComment.paper_id)
            .where(*conditions)
        )
        or 0
    )
    rows = session.execute(
        base.order_by(PaperComment.created_at.desc(), PaperComment.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    chat_names = _chat_names(session, chat_ids)
    missing_names = {profile.open_id for _, profile, _ in rows if not (profile.name or "").strip()}
    fallback_names = resolve_member_names(session, missing_names)
    items = [
        {
            "id": comment.id,
            "member_name": (profile.name or "").strip()
            or fallback_names.get(profile.open_id)
            or "组员",
            "chat_name": chat_names.get(comment.chat_id),
            "paper_id": paper.id,
            "paper_title": paper.title,
            "paper_url": paper.url,
            "content": comment.content,
            "sentiment": comment.sentiment,
            "analysis_status": comment.analysis_status,
            "created_at": jsonable_encoder(comment.created_at),
        }
        for comment, profile, paper in rows
    ]
    return {"items": items, "total": int(total), "page": page, "page_size": page_size}


@organization_router.get("/profiles")
def list_profiles(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> list[dict[str, object]]:
    profile = _own_profile(session, principal.open_id)
    if profile is None:
        return []
    chat_ids = chat_ids_for_open_id(session, principal.open_id)
    chat_names = _chat_names(session, chat_ids)
    subscriptions = {
        subscription.chat_id: subscription
        for subscription in subscriptions_for_profile(session, profile.id)
    }
    return [
        {
            "member_profile_id": profile.id,
            "chat_id": chat_id_value,
            "chat_name": chat_names.get(chat_id_value),
            "enabled": (
                profile.enabled
                and subscriptions.get(chat_id_value) is not None
                and subscriptions[chat_id_value].enabled
            ),
            "research_direction": profile.research_direction,
            "keywords": list(profile.keywords or []),
            "negative_keywords": list(profile.negative_keywords or []),
        }
        for chat_id_value in chat_ids
    ]


@organization_router.put("/profiles/{member_profile_id}")
def update_profile(
    member_profile_id: int,
    payload: MemberProfileSelfUpdate,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    profile = session.get(MemberProfile, member_profile_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="Member profile not found")
    if profile.open_id != principal.open_id:
        raise HTTPException(status_code=403, detail="Cannot edit another member's profile")

    if payload.classic_enabled is not None:
        profile.classic_enabled = payload.classic_enabled
    if payload.research_direction is not None:
        from app.services.research_directions import legacy_write_blocked

        if legacy_write_blocked(session, principal.open_id):
            raise HTTPException(
                status_code=409,
                detail="你已有已确认的研究方向，请到“我的研究方向”更新，避免绕过确认",
            )
        profile.research_direction = payload.research_direction.strip()
    if payload.keywords is not None:
        profile.keywords = _clean_topics(payload.keywords)
    if payload.negative_keywords is not None:
        profile.negative_keywords = _clean_topics(payload.negative_keywords)
    # Sync the explicit profile layer and record the event so learning stays
    # consistent with admin-side edits; takes effect immediately.
    record_admin_update(profile, source="self_edit")
    session.commit()
    session.refresh(profile)
    return {
        "member_profile_id": profile.id,
        "chat_id": profile.primary_chat_id,
        "research_direction": profile.research_direction,
        "keywords": list(profile.keywords or []),
        "negative_keywords": list(profile.negative_keywords or []),
        "classic_enabled": profile.classic_enabled,
    }
