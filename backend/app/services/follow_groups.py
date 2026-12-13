"""Group-level follow submissions, review and bindings."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.db.models import (
    FeishuChat,
    MemberAccount,
    MemberChatSubscription,
    MemberFeedback,
    MemberProfile,
    PaperMatch,
    ProfileEvent,
)
from app.db.models_follows import (
    FollowedEntity,
    FollowGroupBinding,
    FollowSubmission,
    MemberFollow,
)
from app.db.models_lab_directions import LabDirection
from app.db.models_libraries import LabDirectionMembership
from app.services.follow_service import FollowKeys


def _member_in_chat(session: Session, open_id: str, chat_id: str) -> bool:
    return (
        session.scalar(
            select(MemberChatSubscription.id)
            .join(
                MemberProfile,
                MemberProfile.id == MemberChatSubscription.member_profile_id,
            )
            .where(
                MemberProfile.open_id == open_id,
                MemberChatSubscription.chat_id == chat_id,
                MemberChatSubscription.enabled.is_(True),
            )
            .limit(1)
        )
        is not None
    )


def submit_follow(
    session: Session,
    *,
    open_id: str,
    follow_id: int,
    chat_id: str,
    reason: str | None = None,
) -> dict[str, Any]:
    follow = session.scalar(
        select(MemberFollow).where(
            MemberFollow.id == follow_id, MemberFollow.open_id == open_id
        )
    )
    if follow is None:
        raise ValueError("关注不存在")
    if not _member_in_chat(session, open_id, chat_id):
        raise ValueError("你不在该群中，无法提交群级关注")
    binding = session.scalar(
        select(FollowGroupBinding).where(
            FollowGroupBinding.chat_id == chat_id,
            FollowGroupBinding.entity_id == follow.entity_id,
        )
    )
    if binding is not None:
        return {"status": "approved", "submission_id": None}
    pending = session.scalar(
        select(FollowSubmission).where(
            FollowSubmission.chat_id == chat_id,
            FollowSubmission.entity_id == follow.entity_id,
            FollowSubmission.status == "pending",
        )
    )
    if pending is not None:
        return {"status": "pending", "submission_id": pending.id}
    submission = FollowSubmission(
        chat_id=chat_id,
        entity_id=follow.entity_id,
        requested_by_open_id=open_id,
        status="pending",
        reason=(reason or "").strip()[:500] or None,
    )
    session.add(submission)
    session.flush()
    return {"status": "pending", "submission_id": submission.id}


def _serialize_submission(
    submission: FollowSubmission, entity: FollowedEntity, chat_name: str | None
) -> dict[str, Any]:
    return {
        "id": submission.id,
        "chat_id": submission.chat_id,
        "chat_name": chat_name,
        "entity_id": entity.id,
        "kind": entity.kind,
        "display_name": entity.display_name,
        "canonical_key": entity.canonical_key,
        "requested_by_open_id": submission.requested_by_open_id,
        "status": submission.status,
        "reason": submission.reason,
        "review_note": submission.review_note,
        "reviewed_at": submission.reviewed_at,
        "created_at": submission.created_at,
    }


def _reviewer_scope(session: Session, account_id: int) -> tuple[set[str], set[str]]:
    """Return (reviewer_chat_ids, reviewable_requester_open_ids) for a direction owner."""
    reviewer = session.get(MemberAccount, account_id)
    if reviewer is None:
        return set(), set()
    direction_ids = list(
        session.scalars(
            select(LabDirection.id).where(
                LabDirection.owner_account_id == account_id,
                LabDirection.status == "active",
            )
        )
    )
    if not direction_ids:
        return set(), set()
    chat_ids = set(
        session.scalars(
            select(MemberChatSubscription.chat_id)
            .join(MemberProfile, MemberProfile.id == MemberChatSubscription.member_profile_id)
            .where(
                MemberProfile.open_id == reviewer.open_id,
                MemberChatSubscription.enabled.is_(True),
            )
        )
    )
    if not chat_ids:
        return set(), set()
    requester_open_ids = set(
        session.scalars(
            select(MemberAccount.open_id)
            .join(LabDirectionMembership, LabDirectionMembership.account_id == MemberAccount.id)
            .where(
                LabDirectionMembership.direction_id.in_(direction_ids),
                LabDirectionMembership.active.is_(True),
            )
        )
    )
    return chat_ids, requester_open_ids


def list_submissions(
    session: Session,
    *,
    open_id: str | None = None,
    status: str | None = None,
    chat_id: str | None = None,
    account_id: int | None = None,
) -> list[dict[str, Any]]:
    from app.db.models import FeishuChat

    reviewer_chats: set[str] | None = None
    reviewable_requesters: set[str] | None = None
    if account_id is not None:
        reviewer_chats, reviewable_requesters = _reviewer_scope(session, account_id)
        if not reviewer_chats or not reviewable_requesters:
            return []

    query = (
        select(FollowSubmission, FollowedEntity, FeishuChat.chat_name)
        .join(FollowedEntity, FollowedEntity.id == FollowSubmission.entity_id)
        .outerjoin(FeishuChat, FeishuChat.chat_id == FollowSubmission.chat_id)
        .order_by(FollowSubmission.created_at.desc(), FollowSubmission.id.desc())
    )
    if open_id is not None:
        query = query.where(FollowSubmission.requested_by_open_id == open_id)
    if status:
        query = query.where(FollowSubmission.status == status)
    if chat_id:
        query = query.where(FollowSubmission.chat_id == chat_id)
    if reviewer_chats is not None and reviewable_requesters is not None:
        query = query.where(
            FollowSubmission.chat_id.in_(reviewer_chats),
            FollowSubmission.requested_by_open_id.in_(reviewable_requesters),
        )
    rows = session.execute(query).all()
    return [_serialize_submission(sub, entity, name) for sub, entity, name in rows]


def owner_can_review(
    session: Session, account_id: int, submission: FollowSubmission
) -> bool:
    reviewer = session.get(MemberAccount, account_id)
    if reviewer is None or not _member_in_chat(session, reviewer.open_id, submission.chat_id):
        return False
    direction_ids = list(
        session.scalars(
            select(LabDirection.id).where(
                LabDirection.owner_account_id == account_id,
                LabDirection.status == "active",
            )
        )
    )
    if not direction_ids:
        return False
    requester = session.scalar(
        select(MemberAccount).where(
            MemberAccount.open_id == submission.requested_by_open_id
        )
    )
    if requester is None:
        return False
    return (
        session.scalar(
            select(LabDirectionMembership.id)
            .where(
                LabDirectionMembership.direction_id.in_(direction_ids),
                LabDirectionMembership.account_id == requester.id,
                LabDirectionMembership.active.is_(True),
            )
            .limit(1)
        )
        is not None
    )


def review_submission(
    session: Session,
    *,
    submission_id: int,
    approve: bool,
    note: str | None = None,
    reviewer_admin_id: int | None = None,
    reviewer_account_id: int | None = None,
) -> dict[str, Any]:
    submission = session.scalar(
        select(FollowSubmission)
        .where(FollowSubmission.id == submission_id)
        .with_for_update()
    )
    if submission is None:
        raise ValueError("提交不存在")
    if submission.status != "pending":
        raise ValueError("该提交已处理")
    if reviewer_account_id is not None and not owner_can_review(
        session, reviewer_account_id, submission
    ):
        raise ValueError("无权审核该提交")
    submission.status = "approved" if approve else "rejected"
    submission.review_note = (note or "").strip()[:500] or None
    submission.reviewer_admin_id = reviewer_admin_id
    submission.reviewed_at = datetime.now(UTC)
    if approve:
        bind = session.get_bind() if hasattr(session, "get_bind") else None
        dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
        if dialect_name == "sqlite":
            from sqlalchemy.dialects.sqlite import insert as sqlite_insert

            stmt: Any = sqlite_insert(FollowGroupBinding)
        else:
            from sqlalchemy.dialects.postgresql import insert as pg_insert

            stmt = pg_insert(FollowGroupBinding)
        session.execute(
            stmt.values(
                chat_id=submission.chat_id,
                entity_id=submission.entity_id,
                approved_by_admin_id=reviewer_admin_id,
            ).on_conflict_do_nothing(index_elements=["chat_id", "entity_id"])
        )
    session.flush()
    return {"id": submission.id, "status": submission.status}


def group_follow_keys(session: Session, chat_id: str) -> FollowKeys:
    rows = session.execute(
        select(FollowedEntity)
        .join(FollowGroupBinding, FollowGroupBinding.entity_id == FollowedEntity.id)
        .where(
            FollowGroupBinding.chat_id == chat_id,
            FollowedEntity.status == "active",
        )
    ).scalars()
    author_keys: set[str] = set()
    venue_keys: set[str] = set()
    feed_ids: set[int] = set()
    author_names: dict[str, str] = {}
    venue_names: dict[str, str] = {}
    for entity in rows:
        metadata = entity.metadata_json or {}
        if entity.kind == "author":
            author_keys.add(entity.canonical_key)
            author_names[entity.canonical_key] = entity.display_name
        elif entity.kind == "venue":
            venue_keys.add(entity.canonical_key)
            venue_names[entity.canonical_key] = entity.display_name
        elif entity.kind == "source":
            feed_id = metadata.get("feed_id")
            if isinstance(feed_id, int):
                feed_ids.add(feed_id)
    return FollowKeys(
        author_keys=frozenset(author_keys),
        venue_keys=frozenset(venue_keys),
        feed_ids=frozenset(feed_ids),
        author_names=author_names,
        venue_names=venue_names,
    )


def group_feed_ids(session: Session, chat_id: str) -> set[int]:
    return set(group_follow_keys(session, chat_id).feed_ids)


def list_group_bindings(
    session: Session, *, chat_id: str | None = None
) -> list[dict[str, Any]]:
    query = (
        select(FollowGroupBinding, FollowedEntity, FeishuChat.chat_name)
        .join(FollowedEntity, FollowedEntity.id == FollowGroupBinding.entity_id)
        .join(FeishuChat, FeishuChat.chat_id == FollowGroupBinding.chat_id)
        .order_by(FollowGroupBinding.chat_id, FollowedEntity.kind, FollowedEntity.display_name)
    )
    if chat_id:
        query = query.where(FollowGroupBinding.chat_id == chat_id)
    return [
        {
            "id": binding.id,
            "chat_id": binding.chat_id,
            "chat_name": chat_name,
            "entity_id": entity.id,
            "kind": entity.kind,
            "display_name": entity.display_name,
            "canonical_key": entity.canonical_key,
            "approved_at": binding.approved_at,
        }
        for binding, entity, chat_name in session.execute(query).all()
    ]


def remove_group_binding(session: Session, binding_id: int) -> bool:
    binding = session.get(FollowGroupBinding, binding_id)
    if binding is None:
        return False
    session.delete(binding)
    session.flush()
    return True


def follow_stats(session: Session, *, days: int = 30) -> dict[str, Any]:
    since = datetime.now(UTC) - timedelta(days=max(1, days))
    by_kind = {
        str(kind): int(count)
        for kind, count in session.execute(
            select(FollowedEntity.kind, func.count(MemberFollow.id))
            .join(MemberFollow, MemberFollow.entity_id == FollowedEntity.id)
            .group_by(FollowedEntity.kind)
        ).all()
    }
    submissions = {
        str(status): int(count)
        for status, count in session.execute(
            select(FollowSubmission.status, func.count(FollowSubmission.id)).group_by(
                FollowSubmission.status
            )
        ).all()
    }
    bindings = int(session.scalar(select(func.count(FollowGroupBinding.id))) or 0)
    follow_matches = int(
        session.scalar(
            select(func.count(PaperMatch.id)).where(
                PaperMatch.combined_evidence.has_key("follow_hits"),
                PaperMatch.created_at >= since,
            )
        )
        or 0
    )
    feedback = {
        str(action): int(count)
        for action, count in session.execute(
            select(MemberFeedback.action, func.count(MemberFeedback.id))
            .join(
                PaperMatch,
                and_(
                    PaperMatch.member_profile_id == MemberFeedback.member_profile_id,
                    PaperMatch.paper_id == MemberFeedback.paper_id,
                ),
            )
            .where(
                PaperMatch.combined_evidence.has_key("follow_hits"),
                MemberFeedback.created_at >= since,
            )
            .group_by(MemberFeedback.action)
        ).all()
    }
    removed = int(
        session.scalar(
            select(func.count(ProfileEvent.id)).where(
                ProfileEvent.event_type == "follow_removed",
                ProfileEvent.created_at >= since,
            )
        )
        or 0
    )
    total_matches = int(
        session.scalar(
            select(func.count(PaperMatch.id)).where(PaperMatch.created_at >= since)
        )
        or 0
    )
    total_follows = int(session.scalar(select(func.count(MemberFollow.id))) or 0)
    feedback_total = sum(feedback.values())
    return {
        "days": max(1, days),
        "follows_by_kind": by_kind,
        "submissions_by_status": submissions,
        "group_bindings": bindings,
        "follow_matches": follow_matches,
        "follow_feedback": feedback,
        "removed_follows": removed,
        "follow_hit_rate": round(follow_matches / total_matches, 4) if total_matches else 0.0,
        "follow_feedback_rate": (
            round(feedback_total / follow_matches, 4) if follow_matches else 0.0
        ),
        "follow_unfollow_rate": round(removed / total_follows, 4) if total_follows else 0.0,
    }
