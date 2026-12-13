"""Personal reading state and explanations backed by actual feedback events."""

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.api.security import MemberPrincipal, require_member
from app.db.models import (
    MemberBookmark,
    MemberFeedback,
    MemberProfile,
    MemberRecommendation,
    Paper,
    PaperSummary,
    ProfileEvent,
)
from app.db.session import get_db
from app.services.cards import venue_from_raw
from app.services.feedback import handle_feedback
from app.services.member_chats import profile_for_open_id
from app.services.profile_learning import FEEDBACK_EVENT_TYPES, W

router = APIRouter(prefix="/api/member", tags=["member-library"])


def _profile(session: Session, principal: MemberPrincipal) -> MemberProfile:
    profile = profile_for_open_id(session, principal.open_id)
    if profile is None:
        raise HTTPException(404, "成员画像不存在")
    return profile


@router.get("/bookmarks")
def list_bookmarks(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    q: str = Query("", max_length=200),
    page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(20, ge=1, le=100),
) -> dict[str, object]:
    profile = profile_for_open_id(session, principal.open_id)
    conditions = [MemberBookmark.member_profile_id == (profile.id if profile else -1)]
    if q.strip():
        keyword = "%" + q.strip() + "%"
        conditions.append(or_(Paper.title.ilike(keyword), Paper.abstract.ilike(keyword)))
    base = (
        select(MemberBookmark, Paper, PaperSummary.summary_zh)
        .join(Paper, Paper.id == MemberBookmark.paper_id)
        .outerjoin(PaperSummary, PaperSummary.paper_id == Paper.id)
        .where(*conditions)
    )
    total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = session.execute(
        base.order_by(MemberBookmark.created_at.desc(), MemberBookmark.paper_id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    items = [
        {
            "paper_id": paper.id,
            "saved_at": jsonable_encoder(bookmark.created_at),
            "title": paper.title,
            "summary": summary or paper.abstract,
            "authors": paper.authors or [],
            "venue": venue_from_raw(paper.raw),
            "url": paper.url,
            "pdf_url": paper.pdf_url,
        }
        for bookmark, paper, summary in rows
    ]
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.put("/bookmarks/{paper_id}")
def save_bookmark(
    paper_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    profile = _profile(session, principal)
    recommended = session.scalar(
        select(MemberRecommendation.id)
        .where(
            MemberRecommendation.member_profile_id == profile.id,
            MemberRecommendation.paper_id == paper_id,
        )
        .limit(1)
    )
    feedback = session.scalar(
        select(MemberFeedback.id)
        .where(
            MemberFeedback.member_profile_id == profile.id,
            MemberFeedback.paper_id == paper_id,
        )
        .limit(1)
    )
    from app.services.member_paper_search import search_paper_visible

    if (
        recommended is None
        and feedback is None
        and not search_paper_visible(session, principal.account_id, paper_id)
    ):
        raise HTTPException(404, "论文不在你的推荐或反馈中")
    result = handle_feedback(principal.open_id, "read_later", paper_id, session=session)
    if not result.get("ok"):
        raise HTTPException(400, "收藏失败，请重试")
    return {"ok": True, "bookmarked": True}


@router.delete("/bookmarks/{paper_id}", status_code=204)
def remove_bookmark(
    paper_id: int,
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
) -> None:
    profile = _profile(session, principal)
    session.execute(
        delete(MemberBookmark).where(
            MemberBookmark.member_profile_id == profile.id,
            MemberBookmark.paper_id == paper_id,
        )
    )
    session.commit()


@router.get("/feedback-history")
def feedback_history(
    principal: Annotated[MemberPrincipal, Depends(require_member)],
    session: Annotated[Session, Depends(get_db)],
    q: str = Query("", max_length=200),
    page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(20, ge=1, le=100),
) -> dict[str, object]:
    profile = profile_for_open_id(session, principal.open_id)
    profile_id = profile.id if profile else -1
    base = (
        select(MemberFeedback, Paper.title)
        .join(Paper)
        .where(MemberFeedback.member_profile_id == profile_id)
    )
    if q.strip():
        base = base.where(Paper.title.ilike("%" + q.strip() + "%"))
    total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = session.execute(
        base.order_by(MemberFeedback.created_at.desc(), MemberFeedback.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    paper_ids = [feedback.paper_id for feedback, _ in rows]
    events = (
        session.scalars(
            select(ProfileEvent)
            .where(
                ProfileEvent.member_profile_id == profile_id,
                ProfileEvent.event_type.in_(FEEDBACK_EVENT_TYPES.values()),
                ProfileEvent.payload["paper_id"]
                .as_string()
                .in_([str(value) for value in paper_ids]),
            )
            .order_by(ProfileEvent.created_at.desc(), ProfileEvent.id.desc())
        ).all()
        if paper_ids
        else []
    )
    event_map: dict[tuple[str, str], ProfileEvent] = {}
    for event in events:
        payload = event.payload or {}
        event_map.setdefault((str(payload.get("paper_id")), event.event_type), event)
    saved = (
        set(
            session.scalars(
                select(MemberBookmark.paper_id).where(
                    MemberBookmark.member_profile_id == profile_id,
                    MemberBookmark.paper_id.in_(paper_ids),
                )
            )
        )
        if paper_ids
        else set()
    )
    cutoff = datetime.now(UTC) - timedelta(days=int(W["event_ttl_days"]))
    items = []
    for feedback, title in rows:
        processed_event = event_map.get(
            (str(feedback.paper_id), FEEDBACK_EVENT_TYPES.get(feedback.action, ""))
        )
        payload = (processed_event.payload or {}) if processed_event else {}
        raw_topics = payload.get("topics")
        topics = [str(value) for value in raw_topics] if isinstance(raw_topics, list) else []
        weight = payload.get("weight_delta")
        created = feedback.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        state = "pending"
        if feedback.action == "read_later":
            state = "saved" if feedback.paper_id in saved else "removed"
        elif processed_event:
            state = "applied" if topics else "no_topics"
        elif created < cutoff:
            state = "expired"
        items.append(
            {
                "id": feedback.id,
                "paper_id": feedback.paper_id,
                "title": title,
                "action": feedback.action,
                "created_at": jsonable_encoder(feedback.created_at),
                "state": state,
                "topics": topics,
                "weight_delta": weight if isinstance(weight, (int, float)) else None,
                "processed_at": jsonable_encoder(processed_event.created_at)
                if processed_event
                else None,
            }
        )
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "policy": {
            key: W[key]
            for key in (
                "interested",
                "not_relevant",
                "deep_dive",
                "half_life_days",
                "event_ttl_days",
            )
        },
    }
