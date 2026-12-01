"""Person × chat membership helpers (one profile per open_id)."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import FeishuChat, MemberChatSubscription, MemberProfile


def profile_for_open_id(session: Session, open_id: str) -> MemberProfile | None:
    return session.scalar(
        select(MemberProfile).where(MemberProfile.open_id == open_id)
    )


def profiles_for_chat(
    session: Session,
    chat_id: str,
    *,
    include_disabled: bool = False,
) -> list[MemberProfile]:
    stmt = (
        select(MemberProfile)
        .join(
            MemberChatSubscription,
            MemberChatSubscription.member_profile_id == MemberProfile.id,
        )
        .where(MemberChatSubscription.chat_id == chat_id)
        .order_by(MemberProfile.id)
    )
    if not include_disabled:
        stmt = stmt.where(
            MemberChatSubscription.enabled.is_(True),
            MemberProfile.enabled.is_(True),
        )
    return list(session.scalars(stmt))


def subscriptions_for_profile(
    session: Session, member_profile_id: int
) -> list[MemberChatSubscription]:
    return list(
        session.scalars(
            select(MemberChatSubscription)
            .where(MemberChatSubscription.member_profile_id == member_profile_id)
            .order_by(MemberChatSubscription.id)
        )
    )


def chats_for_profile(session: Session, member_profile_id: int) -> list[FeishuChat]:
    return list(
        session.scalars(
            select(FeishuChat)
            .join(
                MemberChatSubscription,
                MemberChatSubscription.chat_id == FeishuChat.chat_id,
            )
            .where(MemberChatSubscription.member_profile_id == member_profile_id)
            .order_by(FeishuChat.id)
        )
    )


def chat_ids_for_open_id(session: Session, open_id: str) -> list[str]:
    return list(
        session.scalars(
            select(MemberChatSubscription.chat_id)
            .join(
                MemberProfile,
                MemberProfile.id == MemberChatSubscription.member_profile_id,
            )
            .where(MemberProfile.open_id == open_id)
            .order_by(MemberChatSubscription.id)
        )
    )


def open_ids_for_chat(session: Session, chat_id: str) -> list[str]:
    return list(
        session.scalars(
            select(MemberProfile.open_id)
            .join(
                MemberChatSubscription,
                MemberChatSubscription.member_profile_id == MemberProfile.id,
            )
            .where(
                MemberChatSubscription.chat_id == chat_id,
                MemberChatSubscription.enabled.is_(True),
                MemberProfile.enabled.is_(True),
            )
            .order_by(MemberProfile.id)
        )
    )


def get_subscription(
    session: Session, member_profile_id: int, chat_id: str
) -> MemberChatSubscription | None:
    return session.scalar(
        select(MemberChatSubscription).where(
            MemberChatSubscription.member_profile_id == member_profile_id,
            MemberChatSubscription.chat_id == chat_id,
        )
    )


def ensure_subscription(
    session: Session,
    chat_id: str,
    member_profile_id: int,
    *,
    enabled: bool = True,
    source: str = "feishu_sync",
) -> MemberChatSubscription:
    subscription = get_subscription(session, member_profile_id, chat_id)
    if subscription is None:
        subscription = MemberChatSubscription(
            chat_id=chat_id,
            member_profile_id=member_profile_id,
            enabled=enabled,
            source=source,
            last_synced_at=func.now(),
        )
        session.add(subscription)
    else:
        subscription.last_synced_at = func.now()
        if enabled:
            subscription.enabled = True
    session.flush()
    return subscription
