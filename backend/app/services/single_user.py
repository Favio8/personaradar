"""Local account and delivery scope backed by the existing tables."""

import secrets

from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    FeishuChat,
    MemberAccount,
    MemberChatSubscription,
    MemberNewsFeedPref,
    MemberProfile,
    NewsFeed,
)
from app.services.profile_learning import sync_explicit_layer

LOCAL_SCHOLAR = "local_scholar"
LOCAL_CHAT = "local_workspace"


def is_local_delivery(settings: Settings, chat_id: str | None) -> bool:
    return settings.single_user_mode and chat_id == LOCAL_CHAT


def delivery_chats(
    session: Session, settings: Settings, chat_id: str | None = None
) -> list[FeishuChat]:
    scope = (
        FeishuChat.chat_id == LOCAL_CHAT
        if settings.single_user_mode
        else FeishuChat.chat_id != LOCAL_CHAT
    )
    query = select(FeishuChat).where(FeishuChat.enabled.is_(True), scope)
    if chat_id:
        query = query.where(FeishuChat.chat_id == chat_id)
    return list(session.scalars(query.order_by(FeishuChat.id)))


def initialize_local_scholar(session: Session, settings: Settings) -> None:
    if settings.desktop_managed:
        from app.services.desktop_delivery import ensure_daily_feed

        ensure_daily_feed(session)
    session.execute(
        insert(FeishuChat)
        .values(
            chat_id=LOCAL_CHAT,
            chat_name="个人科研工作台",
            timezone=settings.schedule_timezone,
            push_config={"news_push_mode": "direct"},
        )
        .on_conflict_do_nothing(index_elements=[FeishuChat.chat_id])
    )
    account = session.scalar(select(MemberAccount).where(MemberAccount.open_id == LOCAL_SCHOLAR))
    if account is None:
        session.execute(
            insert(MemberAccount)
            .values(
                open_id=LOCAL_SCHOLAR,
                username=LOCAL_SCHOLAR,
                display_name="本地学者",
                password_hash=PasswordHash.recommended().hash(secrets.token_urlsafe(32)),
            )
            .on_conflict_do_nothing(index_elements=[MemberAccount.open_id])
        )

    profile = session.scalar(select(MemberProfile).where(MemberProfile.open_id == LOCAL_SCHOLAR))
    if profile is None:
        seed = MemberProfile(
            open_id=LOCAL_SCHOLAR,
            name="本地学者",
            research_direction="LLM Agents\nMultimodal Reasoning\nEfficient Model Inference",
            keywords=[
                "LLM Agents",
                "Multimodal Reasoning",
                "Efficient Model Inference",
                "Tool Use",
                "Vision-Language Models",
                "Model Quantization",
            ],
            negative_keywords=[],
        )
        if settings.desktop_managed:
            seed.research_direction = ""
            seed.keywords = []
            from app.services.desktop_delivery import PRESET_FEEDS

            defaults = select(NewsFeed.id).where(NewsFeed.url.in_(PRESET_FEEDS))
            for feed_id in session.scalars(defaults):
                session.execute(
                    insert(MemberNewsFeedPref)
                    .values(open_id=LOCAL_SCHOLAR, feed_id=feed_id, enabled=True)
                    .on_conflict_do_nothing(constraint="uq_member_news_feed_pref")
                )
        sync_explicit_layer(seed)
        session.execute(
            insert(MemberProfile)
            .values(
                open_id=seed.open_id,
                name=seed.name,
                research_direction=seed.research_direction,
                keywords=seed.keywords,
                profile_data=seed.profile_data,
            )
            .on_conflict_do_nothing(index_elements=[MemberProfile.open_id])
        )
        profile = session.scalars(
            select(MemberProfile).where(MemberProfile.open_id == LOCAL_SCHOLAR)
        ).one()

    session.execute(
        insert(MemberChatSubscription)
        .values(chat_id=LOCAL_CHAT, member_profile_id=profile.id, source="admin")
        .on_conflict_do_nothing(constraint="uq_member_chat_subscription")
    )
