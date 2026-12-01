"""Paid-search usage counters exposed on the topic list and detail endpoints."""

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import JSON, BigInteger, Integer, MetaData, create_engine
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from app.api.security import AdminPrincipal, MemberPrincipal, require_admin, require_member
from app.db.models import (
    AdminAuditLog,
    AdminUser,
    FeishuChat,
    MemberAccount,
    MemberChatSubscription,
    MemberProfile,
    PaidSearchDailyBudget,
    PaidSearchReceipt,
    TopicDelivery,
    TopicDiscussion,
    TopicReport,
)
from app.db.session import get_db
from app.main import app
from app.services.paid_search import usage_by_report, usage_totals

MEMBER = MemberPrincipal(account_id=1, username="student", open_id="ou_self")
ADMIN = AdminPrincipal(user_id=None, username="teacher")


@pytest.fixture
def database() -> Iterator[sessionmaker[Session]]:
    postgres_url = os.environ.get("TOPIC_TEST_DATABASE_URL")
    if postgres_url:
        schema = "usage_test_" + uuid4().hex
        admin_engine = create_engine(
            postgres_url,
            poolclass=NullPool,
            connect_args={"prepare_threshold": None, "connect_timeout": 5},
        )
        with admin_engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        engine = create_engine(
            postgres_url,
            poolclass=NullPool,
            connect_args={"prepare_threshold": None},
            execution_options={"schema_translate_map": {None: schema}},
        )
    else:
        engine = create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
    if not postgres_url:
        engine.dialect.colspecs = {**engine.dialect.colspecs, ARRAY: JSON, JSONB: JSON}
    metadata = MetaData()
    models = [
        AdminUser,
        AdminAuditLog,
        MemberAccount,
        FeishuChat,
        MemberProfile,
        MemberChatSubscription,
        TopicReport,
        TopicDelivery,
        TopicDiscussion,
        PaidSearchReceipt,
        PaidSearchDailyBudget,
    ]
    for model in models:
        table = model.__table__.to_metadata(metadata)
        for column in table.columns:
            if not postgres_url and isinstance(column.type, (JSONB, ARRAY)):
                column.type = JSON()
            elif not postgres_url and isinstance(column.type, BigInteger):
                column.type = Integer()
    metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory() as session:
        session.add(FeishuChat(id=1, chat_id="chat_a", chat_name="研究群"))
        session.add(MemberProfile(id=1, primary_chat_id="chat_a", open_id="ou_self", name="小明"))
        session.flush()
        session.add(MemberChatSubscription(chat_id="chat_a", member_profile_id=1))
        session.add(
            MemberAccount(
                id=1,
                username="student",
                password_hash="test-only",
                open_id="ou_self",
                display_name="小明",
            )
        )
        session.commit()
    yield factory
    engine.dispose()
    if postgres_url:
        with admin_engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
        admin_engine.dispose()


@pytest.fixture
def client(database: sessionmaker[Session]) -> Iterator[TestClient]:
    def db() -> Iterator[Session]:
        with database() as session:
            yield session

    app.dependency_overrides[get_db] = db
    app.dependency_overrides[require_member] = lambda: MEMBER
    app.dependency_overrides[require_admin] = lambda: ADMIN
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def add_report(database: sessionmaker[Session], **kwargs: Any) -> str:
    with database() as session:
        row = TopicReport(
            owner_key="member:ou_self",
            owner_name="小明",
            topic="感算一体",
            instructions="材料和系统",
            source_types=["web"],
            status="completed",
            report={},
            sources=[],
        )
        for key, value in kwargs.items():
            setattr(row, key, value)
        session.add(row)
        session.commit()
        return row.id


def add_receipt(
    database: sessionmaker[Session],
    report_id: str,
    *,
    status: str,
    provider: str = "tencent",
    credits: int = 1,
    reused: int = 0,
    requested_at: datetime | None = None,
) -> None:
    with database() as session:
        moment = requested_at or datetime.now(UTC)
        session.add(
            PaidSearchReceipt(
                provider=provider,
                report_id=report_id,
                report_key=report_id,
                request_hash=f"hash-{uuid4().hex}",
                status=status,
                requested_at=moment,
                budget_date=moment.date(),
                actual_credits=credits,
                reused_count=reused,
            )
        )
        session.commit()


def test_usage_counts_only_requests_that_left_the_process(
    database: sessionmaker[Session],
) -> None:
    report_id = add_report(database)
    add_receipt(database, report_id, status="succeeded")
    add_receipt(database, report_id, status="succeeded", reused=2)
    add_receipt(database, report_id, status="unknown")
    add_receipt(database, report_id, status="expired")
    # Rejected before reaching Tencent, and a request still in progress, consume nothing.
    add_receipt(database, report_id, status="failed", credits=0)
    add_receipt(database, report_id, status="in_flight", credits=0)

    with database() as session:
        usage = usage_by_report(session, [report_id])[report_id]
    assert len(usage) == 1
    item = usage[0]
    assert item["provider"] == "tencent" and item["unit"] == "calls"
    assert item["sent"] == 4 and item["used"] == 4
    assert item["succeeded"] == 2 and item["unknown"] == 1 and item["expired"] == 1
    # Shown in the breakdown, but they never left the process, so they add nothing to used/sent.
    assert item["failed"] == 1 and item["in_flight"] == 1
    assert item["reused"] == 2


def test_usage_is_grouped_per_report_and_provider(database: sessionmaker[Session]) -> None:
    first, second = add_report(database), add_report(database)
    add_receipt(database, first, status="succeeded")
    add_receipt(database, second, status="succeeded", provider="tavily", credits=2)

    with database() as session:
        usage = usage_by_report(session, [first, second])
        totals = usage_totals(session)
    assert usage[first][0]["used"] == 1
    assert usage[second][0]["provider"] == "tavily" and usage[second][0]["unit"] == "credits"
    assert usage[second][0]["used"] == 2
    assert totals["used"] == 3 and totals["sent"] == 2 and totals["reports"] == 2
    assert {item["provider"] for item in totals["by_provider"]} == {"tencent", "tavily"}


def test_usage_totals_ignores_reports_without_sent_calls(
    database: sessionmaker[Session],
) -> None:
    add_report(database)
    with database() as session:
        assert usage_totals(session)["reports"] == 0


def test_admin_list_and_detail_expose_usage(
    client: TestClient, database: sessionmaker[Session]
) -> None:
    report_id = add_report(database)
    add_receipt(database, report_id, status="succeeded")
    add_receipt(database, report_id, status="succeeded")

    listing = client.get("/api/admin/topics", headers={"Authorization": "Bearer token"}).json()
    assert listing["usage_totals"]["used"] == 2 and listing["usage_totals"]["reports"] == 1
    row = next(item for item in listing["items"] if item["id"] == report_id)
    assert row["paid_usage"][0]["used"] == 2

    detail = client.get(f"/api/admin/topics/{report_id}").json()
    assert detail["paid_usage"][0]["succeeded"] == 2


def test_reports_without_receipts_show_empty_usage(
    client: TestClient, database: sessionmaker[Session]
) -> None:
    report_id = add_report(database)
    listing = client.get("/api/admin/topics").json()
    row = next(item for item in listing["items"] if item["id"] == report_id)
    assert row["paid_usage"] == []
    assert client.get(f"/api/admin/topics/{report_id}").json()["paid_usage"] == []


def test_member_endpoints_never_return_usage(
    client: TestClient, database: sessionmaker[Session]
) -> None:
    report_id = add_report(database)
    add_receipt(database, report_id, status="succeeded")
    add_receipt(database, report_id, status="succeeded")

    listing = client.get("/api/member/topics").json()
    assert "usage_totals" not in listing
    row = next(item for item in listing["items"] if item["id"] == report_id)
    assert "paid_usage" not in row

    detail = client.get(f"/api/member/topics/{report_id}").json()
    assert "paid_usage" not in detail


def test_expired_receipts_still_count_as_consumed(database: sessionmaker[Session]) -> None:
    report_id = add_report(database)
    add_receipt(
        database,
        report_id,
        status="expired",
        requested_at=datetime.now(UTC) - timedelta(days=2),
    )
    with database() as session:
        usage = usage_by_report(session, [report_id])[report_id][0]
        totals = usage_totals(session)
    assert usage["used"] == 1 and usage["sent"] == 1
    assert totals["used"] == 1
