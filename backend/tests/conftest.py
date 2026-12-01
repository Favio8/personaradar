"""Explicitly opt-in disposable PostgreSQL/Redis for AIHOT integration acceptance."""

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from redis import Redis
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.base import Base
from app.db.models import (
    ContentEvent,
    ContentFact,
    FeishuChat,
    HotObservation,
    MemberAccount,
    MemberChatSubscription,
    MemberNewsFeedPref,
    MemberProfile,
    NewsFeed,
    NewsItem,
)


def pytest_configure() -> None:
    # Existing suites exercise multi-member and Feishu behavior by default.
    os.environ.setdefault("SINGLE_USER_MODE", "false")


@pytest.fixture
def aihot_db() -> Iterator[sessionmaker[Session]]:
    url = os.environ.get("AIHOT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("AIHOT_TEST_DATABASE_URL must point to a disposable PostgreSQL")
    schema = "aihot_test_" + uuid4().hex
    admin = create_engine(url)
    with admin.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    engine = create_engine(
        url,
        pool_size=45,
        max_overflow=5,
        execution_options={"schema_translate_map": {None: schema}},
    )
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
        admin.dispose()


@pytest.fixture
def aihot_redis() -> Iterator[Redis]:
    url = os.environ.get("AIHOT_TEST_REDIS_URL")
    if not url:
        pytest.skip("AIHOT_TEST_REDIS_URL must point to a disposable Redis")
    client = Redis.from_url(url, decode_responses=True)
    client.flushdb()
    yield client
    client.flushdb()
    client.close()


@pytest.fixture
def hot_fixture(aihot_db: sessionmaker[Session]) -> dict[str, Any]:
    now = datetime.now(UTC).replace(microsecond=0)
    event_id, fact_id = str(uuid4()), str(uuid4())
    settings = Settings(
        _env_file=None, event_dedup_max_pairs=0, admin_frontend_url="https://radar.example.org"
    )
    with aihot_db() as session:
        session.add(
            FeishuChat(
                chat_id="hot_chat",
                chat_name="合成测试群",
                enabled=True,
                push_config={"night_silence": {"enabled": False}},
            )
        )
        session.add(
            MemberAccount(
                username="hot_student", open_id="hot_self", password_hash="synthetic", enabled=True
            )
        )
        profile = MemberProfile(
            primary_chat_id="hot_chat",
            open_id="hot_self",
            name="合成成员",
            enabled=True,
        )
        session.add(profile)
        session.add(ContentEvent(id=event_id, title="不可直接用于展示的全局标题"))
        session.flush()
        session.add(MemberChatSubscription(chat_id="hot_chat", member_profile_id=profile.id))
        session.add(
            ContentFact(
                id=fact_id, event_id=event_id, fingerprint="a" * 64, facts={}, rule_version="test"
            )
        )
        session.flush()
        feeds, items = [], []
        for index, host in enumerate(["example.com", "example.org", "example.net"], 1):
            feed = NewsFeed(
                name=f"合成来源{index}",
                url=f"https://{host}/rss",
                enabled=True,
                source_kind="member_rss" if index == 3 else "official_rss",
                last_success_at=now,
            )
            session.add(feed)
            session.flush()
            summary = "合成模型发布，提供多模态输入和开放评测，包含足够长度的真实测试摘要。"
            item = NewsItem(
                feed_id=feed.id,
                external_id=str(index),
                title=f"合成模型发布 {index}",
                summary=summary,
                url=f"https://{host}/release",
                event_fact_id=fact_id,
                published_at=now - timedelta(hours=24 if index == 2 else 0),
                content_hash=str(index) * 64,
                hot_processed_hash=str(index) * 64,
                raw={},
            )
            session.add(item)
            session.flush()
            session.add(
                HotObservation(
                    news_item_id=item.id,
                    feed_id=feed.id,
                    fact_id=fact_id,
                    canonical_key=str(index) * 64,
                    publisher_key=f"domain:{host}",
                    source_name=feed.name,
                    source_at=item.published_at,
                    time_basis="published_at",
                    category="ai-models",
                    content_hash=item.content_hash,
                    eligible=True,
                )
            )
            if index < 3:
                session.add(MemberNewsFeedPref(open_id="hot_self", feed_id=feed.id, enabled=True))
            feeds.append(feed.id)
            items.append(item.id)
        session.commit()
    return {
        "now": now,
        "event_id": event_id,
        "fact_id": fact_id,
        "feeds": feeds,
        "items": items,
        "settings": settings,
        "factory": aihot_db,
    }
