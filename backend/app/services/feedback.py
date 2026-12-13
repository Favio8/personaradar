from __future__ import annotations

import logging
from contextlib import nullcontext
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import (
    MemberBookmark,
    MemberFeedback,
    MemberProfile,
    MemberRecommendation,
    Paper,
    PaperSummary,
)
from app.db.session import SessionLocal
from app.services.profile_learning import record_feedback_event, update_inferred_profile
from app.services.single_user import LOCAL_SCHOLAR

logger = logging.getLogger(__name__)

ALLOWED_ACTIONS = frozenset({"interested", "not_relevant", "read_later", "deep_dive"})
PROFILE_LEARNING_ACTIONS = frozenset({"interested", "deep_dive", "not_relevant"})
INTEREST_ACTIONS = ("interested", "not_relevant")

REPLY_TEXT = {
    "interested": "已记录：感兴趣。系统会据此加强相关方向推荐。",
    "not_relevant": "已记录：不相关。系统会降低类似论文的推荐权重。",
    "read_later": "已收藏：稍后阅读。",
    "deep_dive": "已记录：深度解读意向。系统会加强相关主题权重。",
}


def topics_for_paper(session: Session, paper: Paper) -> list[str]:
    topics = [str(item).strip() for item in (paper.categories or []) if str(item).strip()]
    summary = session.scalar(select(PaperSummary).where(PaperSummary.paper_id == paper.id))
    if summary is not None:
        for keyword in summary.keywords or []:
            clean = str(keyword).strip()
            if clean:
                topics.append(clean)
    return list(dict.fromkeys(topics))


def resolve_member_for_feedback(
    session: Session, open_id: str, paper_id: int
) -> MemberProfile | None:
    del paper_id
    return session.scalar(
        select(MemberProfile)
        .where(MemberProfile.open_id == open_id, MemberProfile.enabled.is_(True))
        .order_by(MemberProfile.id.asc())
    )


def handle_feedback(
    open_id: str,
    action_type: str,
    paper_id: int,
    card_message_id: str | None = None,
    session: Session | None = None,
) -> dict[str, Any]:
    if action_type not in ALLOWED_ACTIONS:
        return {"ok": False, "message": "unsupported action"}
    if paper_id <= 0:
        return {"ok": False, "message": "invalid paper_id"}

    learn_locally = get_settings().single_user_mode and open_id == LOCAL_SCHOLAR
    session_ctx = nullcontext(session) if session is not None else SessionLocal()
    with session_ctx as active_session:
        member = resolve_member_for_feedback(active_session, open_id, paper_id)
        if member is None:
            logger.warning("feedback from unknown open_id=%s paper_id=%s", open_id, paper_id)
            return {"ok": False, "message": "unknown member"}

        paper = active_session.get(Paper, paper_id)
        if paper is None:
            logger.warning("feedback for unknown paper_id=%s", paper_id)
            return {"ok": False, "message": "unknown paper"}

        active_session.refresh(member, with_for_update=True)

        # Every card click can restore a cancelled bookmark, including an old card.
        if action_type == "read_later":
            active_session.execute(
                insert(MemberBookmark)
                .values(member_profile_id=member.id, paper_id=paper.id)
                .on_conflict_do_nothing()
            )

        existing = active_session.scalar(
            select(MemberFeedback).where(
                MemberFeedback.member_profile_id == member.id,
                MemberFeedback.paper_id == paper.id,
                MemberFeedback.action == action_type,
            )
        )
        correcting = False
        if existing is not None and action_type in INTEREST_ACTIONS:
            latest = active_session.scalar(
                select(MemberFeedback)
                .where(
                    MemberFeedback.member_profile_id == member.id,
                    MemberFeedback.paper_id == paper.id,
                    MemberFeedback.action.in_(INTEREST_ACTIONS),
                )
                .order_by(MemberFeedback.created_at.desc(), MemberFeedback.id.desc())
                .limit(1)
            )
            correcting = latest is not None and latest.action != action_type
        if existing is not None and not correcting:
            if action_type == "read_later":
                active_session.commit()
            _maybe_reply(card_message_id, action_type)
            return {
                "ok": True,
                "duplicate": True,
                "member_profile_id": member.id,
                "paper_id": paper.id,
            }

        rec = active_session.scalar(
            select(MemberRecommendation)
            .where(
                MemberRecommendation.member_profile_id == member.id,
                MemberRecommendation.paper_id == paper.id,
            )
            .order_by(MemberRecommendation.recommended_at.desc())
        )
        source_job_id = rec.job_id if rec is not None else None
        feedback = existing if correcting else MemberFeedback(
            member_profile_id=member.id,
            chat_id=rec.chat_id if rec is not None else None,
            paper_id=paper.id,
            action=action_type,
            source_job_id=source_job_id,
            card_message_id=card_message_id,
            payload={"open_id": open_id},
        )
        assert feedback is not None
        if correcting:
            feedback.created_at = datetime.now(UTC)
        active_session.add(feedback)
        active_session.execute(
            update(MemberRecommendation)
            .where(
                MemberRecommendation.member_profile_id == member.id,
                MemberRecommendation.paper_id == paper.id,
            )
            .values(feedback=action_type)
        )
        try:
            if learn_locally and action_type in PROFILE_LEARNING_ACTIONS:
                topics = topics_for_paper(active_session, paper)
                record_feedback_event(
                    active_session, member.id, paper.id, action_type, topics=topics
                )
                active_session.flush()
                update_inferred_profile(active_session, member.id)
            active_session.commit()
        except IntegrityError:
            active_session.rollback()
            _maybe_reply(card_message_id, action_type)
            return {
                "ok": True,
                "duplicate": True,
                "member_profile_id": member.id,
                "paper_id": paper.id,
            }

        member_id = member.id
        paper_pk = paper.id

    if not learn_locally:
        from app.workers.tasks import enqueue_process_feedback

        enqueue_process_feedback(member_id, paper_pk, action_type)
    _maybe_reply(card_message_id, action_type)
    return {
        "ok": True,
        "duplicate": False,
        "member_profile_id": member_id,
        "paper_id": paper_pk,
    }


def _maybe_reply(card_message_id: str | None, action_type: str) -> None:
    if not card_message_id:
        return
    try:
        from app.services.feishu_service import FeishuService

        FeishuService().reply_text(card_message_id, REPLY_TEXT.get(action_type, "已收到反馈"))
    except Exception:
        logger.exception("feedback reply failed for message %s", card_message_id)
