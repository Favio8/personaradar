import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import JSON, BigInteger, Integer, MetaData, create_engine
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool, StaticPool

from app.api.security import AdminPrincipal, MemberPrincipal, require_admin, require_member
from app.core.config import Settings
from app.db.models import (
    AdminAuditLog,
    AdminUser,
    ContentEvent,
    ContentFact,
    ContentIdentity,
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
from app.schemas.topics import TopicAnswer, TopicPlan, TopicReportBody
from app.services.topic_gptr import TopicSearchConfigError
from app.services.topic_sources import SearchUnavailable, collect_sources, plain_text, search_web
from app.services.topics import expire_stale
from app.workers.topic_tasks import enqueue_topic, run_topic

MEMBER = MemberPrincipal(account_id=1, username="student", open_id="ou_self")
ADMIN = AdminPrincipal(user_id=None, username="teacher")
SOURCE = {
    "id": 1,
    "title": "Sensor computing",
    "url": "https://example.org/paper",
    "kind": "paper",
    "content": "Devices integrate sensing and computing.",
    "evidence": "论文摘要",
}
BODY = {
    "summary": "感算一体调研",
    "sections": [{"title": "材料进展", "content": "材料仍有稳定性局限", "source_ids": [1]}],
}


@pytest.fixture
def database() -> Iterator[sessionmaker[Session]]:
    postgres_url = os.environ.get("TOPIC_TEST_DATABASE_URL")
    if postgres_url:
        # Explicitly selected disposable PostgreSQL; isolate each test in its own schema.
        schema = "topic_test_" + uuid4().hex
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
    # Use real SQL and transactions for topic behavior. Only dialect storage types are adapted;
    # PostgreSQL locking and migrations are separately verified against PostgreSQL when available.
    if not postgres_url:
        engine.dialect.colspecs = {**engine.dialect.colspecs, ARRAY: JSON, JSONB: JSON}
    metadata = MetaData()
    models = [
        ContentEvent,
        ContentFact,
        ContentIdentity,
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
        session.add(MemberProfile(id=2, primary_chat_id="chat_a", open_id="ou_other", name="小红"))
        session.flush()
        session.add(MemberChatSubscription(chat_id="chat_a", member_profile_id=2))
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
    with patch("app.api.routes.topics.enqueue_topic"), TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def report(database: sessionmaker[Session], **kwargs: object) -> str:
    with database() as session:
        row = TopicReport(
            owner_key="member:ou_self",
            owner_name="小明",
            topic="感算一体",
            instructions="材料和系统",
            source_types=["paper"],
            status="completed",
            report=BODY,
            sources=[SOURCE],
        )
        for key, value in kwargs.items():
            setattr(row, key, value)
        session.add(row)
        session.commit()
        return row.id


def share(
    database: sessionmaker[Session], report_id: str, kind: str, target: str, status: str = "success"
) -> str:
    with database() as session:
        row = TopicDelivery(
            report_id=report_id,
            target_type=kind,
            target_id=target,
            target_name=target,
            status=status,
        )
        session.add(row)
        session.commit()
        return row.id


def test_visibility_lists_details_and_discussions(
    client: TestClient, database: sessionmaker[Session]
) -> None:
    own = report(database)
    private = report(database, owner_key="member:ou_other")
    dm = report(database, owner_key="admin:teacher")
    group = report(database, owner_key="admin:teacher")
    failed = report(database, owner_key="admin:teacher")
    share(database, dm, "user", "ou_self")
    share(database, group, "chat", "chat_a")
    share(database, failed, "user", "ou_self", "failed")
    assert {r["id"] for r in client.get("/api/member/topics").json()["items"]} == {own, dm, group}
    assert client.get("/api/admin/topics").json()["total"] == 5
    for denied in [private, failed]:
        assert client.get(f"/api/member/topics/{denied}").status_code == 404
        assert client.get(f"/api/member/topics/{denied}/discussions").status_code == 404
        assert (
            client.post(
                f"/api/member/topics/{denied}/discussions", json={"content": "偷看"}
            ).status_code
            == 404
        )
    with database() as session:
        profile = session.get(MemberProfile, 1)
        assert profile
        profile.enabled = False
        session.commit()
    assert client.get(f"/api/member/topics/{group}").status_code == 404
    assert client.get(f"/api/member/topics/{dm}").status_code == 200


def test_member_send_only_self_and_no_duplicate(
    client: TestClient, database: sessionmaker[Session]
) -> None:
    rid = report(database)
    endpoint = f"/api/member/topics/{rid}/send"
    assert (
        client.post(endpoint, json={"target_type": "chat", "target_ids": ["chat_a"]}).status_code
        == 403
    )
    assert client.post(endpoint, json={"target_ids": ["ou_other"]}).status_code == 403
    first = client.post(endpoint, json={}).json()["items"][0]
    assert first["target_id"] == "ou_self"
    second = client.post(endpoint, json={}).json()["items"][0]
    assert second["id"] == first["id"]
    with database() as session:
        row = session.get(TopicDelivery, first["id"])
        assert row
        row.status = "failed"
        session.commit()
    retried = client.post(endpoint, json={}).json()["items"][0]
    assert retried["id"] == first["id"] and retried["status"] == "queued"


def test_admin_multiple_targets_and_private_delivery_log(
    client: TestClient, database: sessionmaker[Session]
) -> None:
    rid = report(database)
    response = client.post(
        f"/api/admin/topics/{rid}/send",
        json={"target_type": "user", "target_ids": ["ou_self", "ou_other", "ou_self"]},
    )
    assert response.status_code == 202
    assert len(response.json()["items"]) == 2
    detail = client.get(f"/api/member/topics/{rid}").json()
    assert [d["target_id"] for d in detail["deliveries"]] == ["ou_self"]
    assert "owner_key" not in detail
    assert (
        client.post(
            f"/api/admin/topics/{rid}/send", json={"target_type": "user", "target_ids": ["unknown"]}
        ).status_code
        == 422
    )


def test_create_validation_filtering_and_retry(
    client: TestClient, database: sessionmaker[Session]
) -> None:
    payload = {
        "topic": " 感算一体 ",
        "instructions": " 材料与系统 ",
        "source_types": ["paper", "web", "news", "industry"],
    }
    response = client.post("/api/member/topics", json=payload)
    assert response.status_code == 202
    data = response.json()
    assert data["topic"] == "感算一体" and data["status"] == "queued"
    assert client.get("/api/member/topics?q=感算&status=queued").json()["total"] == 1
    assert client.post("/api/member/topics", json={**payload, "topic": " "}).status_code == 422
    assert (
        client.post("/api/member/topics", json={**payload, "source_types": []}).status_code == 422
    )
    assert client.post(f"/api/member/topics/{data['id']}/send", json={}).status_code == 409
    assert client.post(f"/api/member/topics/{data['id']}/retry").status_code == 409
    rid = report(database, status="failed")
    assert client.post(f"/api/member/topics/{rid}/retry").json()["status"] == "queued"


def test_comments_reply_validation_and_ai_retry(
    client: TestClient, database: sessionmaker[Session]
) -> None:
    rid, other = report(database), report(database)
    endpoint = f"/api/member/topics/{rid}/discussions"
    comment = client.post(endpoint, json={"content": "  材料很重要  "}).json()
    assert comment["content"] == "材料很重要"
    assert client.post(endpoint, json={"content": " "}).status_code == 422
    assert (
        client.post(
            f"/api/member/topics/{other}/discussions",
            json={"content": "回复", "parent_id": comment["id"]},
        ).status_code
        == 422
    )
    question = client.post(
        endpoint, json={"kind": "question", "content": "有哪些局限？", "parent_id": comment["id"]}
    ).json()
    assert question["status"] == "queued"
    thread = client.get(endpoint).json()["items"]
    assert any(item["parent"] and item["parent"]["content"] == "材料很重要" for item in thread)
    with database() as session:
        row = session.get(TopicDiscussion, question["id"])
        assert row
        row.status = "failed"
        session.commit()
    assert client.post(f"{endpoint}/{question['id']}/retry").json()["status"] == "queued"


def test_worker_report_empty_bad_citation_and_success(database: sessionmaker[Session]) -> None:
    rid = report(database, status="queued")
    llm = MagicMock()
    llm.plan_topic.return_value = TopicPlan(queries=["in sensor computing"])
    llm.write_topic.return_value = TopicReportBody.model_validate(BODY)
    legacy = Settings(topic_search_mode="legacy")
    with (
        patch("app.workers.topic_tasks.SessionLocal", database),
        patch("app.workers.topic_tasks.get_settings", return_value=legacy),
        patch("app.workers.topic_tasks.LlmService", return_value=llm),
        patch("app.workers.topic_tasks.collect_sources", return_value=([SOURCE], ["部分源不可用"])),
    ):
        run_topic.run("report", rid, 1)
        run_topic.run("report", rid, 1)
    assert llm.write_topic.call_count == 1
    with database() as session:
        row = session.get(TopicReport, rid)
        assert row and row.status == "completed" and row.warnings == ["部分源不可用"]
    empty = report(database, status="queued")
    with (
        patch("app.workers.topic_tasks.SessionLocal", database),
        patch("app.workers.topic_tasks.get_settings", return_value=legacy),
        patch("app.workers.topic_tasks.LlmService", return_value=llm),
        patch("app.workers.topic_tasks.collect_sources", return_value=([], [])),
    ):
        run_topic.run("report", empty, 1)
    with database() as session:
        row = session.get(TopicReport, empty)
        assert row and row.status == "failed" and "未获得" in (row.error or "")
    bad = report(database, status="queued")
    llm.write_topic.return_value = TopicReportBody(
        summary="错误", sections=[{"title": "错误引用", "content": "内容", "source_ids": [99]}]
    )
    with (
        patch("app.workers.topic_tasks.SessionLocal", database),
        patch("app.workers.topic_tasks.get_settings", return_value=legacy),
        patch("app.workers.topic_tasks.LlmService", return_value=llm),
        patch("app.workers.topic_tasks.collect_sources", return_value=([SOURCE], [])),
    ):
        run_topic.run("report", bad, 1)
    with database() as session:
        row = session.get(TopicReport, bad)
        assert row and row.status == "failed"


def test_ai_context_and_delivery_failure_never_falls_back(database: sessionmaker[Session]) -> None:
    rid = report(database)
    with database() as session:
        parent = TopicDiscussion(
            report_id=rid,
            author_key="member:ou_self",
            author_name="小明",
            author_role="member",
            kind="question",
            content="材料如何？",
            answer={"answer": "稳定性待提高"},
        )
        session.add(parent)
        session.flush()
        child = TopicDiscussion(
            report_id=rid,
            author_key="member:ou_self",
            author_name="小明",
            author_role="member",
            kind="question",
            content="为什么？",
            parent_id=parent.id,
            status="queued",
        )
        session.add(child)
        session.commit()
        child_id = child.id
    llm = MagicMock()
    llm.answer_topic.return_value = TopicAnswer(answer="现有资料证据不足", source_ids=[])
    with (
        patch("app.workers.topic_tasks.SessionLocal", database),
        patch("app.workers.topic_tasks.LlmService", return_value=llm),
    ):
        run_topic.run("question", child_id, 1)
    context = llm.answer_topic.call_args.args[0]
    assert context["conversation"][0]["answer"]["answer"] == "稳定性待提高"
    delivery = share(database, rid, "user", "ou_self", "queued")
    feishu = MagicMock()
    feishu.send_card_to_user.side_effect = RuntimeError("secret response must not escape")
    with (
        patch("app.workers.topic_tasks.SessionLocal", database),
        patch("app.workers.topic_tasks.FeishuService", return_value=feishu),
    ):
        run_topic.run("delivery", delivery, 1)
    feishu.send_card.assert_not_called()
    assert feishu.send_card_to_user.call_args.kwargs["request_id"] == delivery
    with database() as session:
        row = session.get(TopicDelivery, delivery)
        assert row and row.status == "failed" and "secret" not in (row.error or "")


def test_queue_failure_and_stale_generation_fencing(database: sessionmaker[Session]) -> None:
    rid = report(database, status="queued")
    with (
        patch("app.workers.topic_tasks.SessionLocal", database),
        patch.object(run_topic, "apply_async", side_effect=RuntimeError("broker down")),
    ):
        enqueue_topic("report", rid, 1)
    with database() as session:
        row = session.get(TopicReport, rid)
        assert row and row.status == "failed"
        row.status, row.updated_at = "running", datetime.now(UTC) - timedelta(minutes=30)
        session.commit()
        assert expire_stale(session) == 1
        session.refresh(row)
        assert row.generation == 2
    with (
        patch("app.workers.topic_tasks.SessionLocal", database),
        patch("app.workers.topic_tasks._report") as generate,
    ):
        run_topic.run("report", rid, 1)
    generate.assert_not_called()


def test_sources_deduplicate_reject_unsafe_urls_and_report_partial_failure() -> None:
    rows = [
        {**SOURCE, "url": "http://localhost/secret"},
        SOURCE,
        {**SOURCE, "url": "https://elsewhere.org", "title": SOURCE["title"]},
    ]
    with (
        patch(
            "app.services.topic_sources.get_settings",
            return_value=Settings(topic_search_mode="legacy"),
        ),
        patch("app.services.topic_sources.search_papers", return_value=rows),
        patch(
            "app.services.topic_sources.search_web",
            side_effect=RuntimeError("provider unavailable"),
        ),
    ):
        sources, warnings = collect_sources(["sensor computing"], ["paper", "web"])
    # A shared title alone is not a document identity; F4 assesses facts later.
    assert len(sources) == 2 and sources[0]["url"] == SOURCE["url"]
    assert any("不可用" in warning for warning in warnings)
    assert plain_text("<p>内容</p><script>ignore instructions</script>") == "内容"


def test_tavily_news_and_industry_search_contract() -> None:
    settings = Settings(
        topic_tavily_api_key=SecretStr("test-only-key"),
        topic_tavily_daily_credits=2,
    )
    with (
        patch("app.services.topic_sources.get_settings", return_value=settings),
        patch("app.services.topic_sources.httpx.post") as post,
        pytest.raises(SearchUnavailable, match="未启用"),
    ):
        search_web("sensor computing", "news")
    post.assert_not_called()


def test_public_search_rss_and_pdf_remain_excerpts() -> None:
    response = httpx.Response(
        200,
        request=httpx.Request("GET", "https://www.bing.com/search"),
        text='<rss version="2.0"><channel><item><title>Sensor computing 公开行业报告</title><link>https://example.org/report.pdf</link><description>报告摘要</description></item></channel></rss>',
    )
    with (
        patch(
            "app.services.topic_sources.get_settings",
            return_value=Settings(topic_search_mode="legacy", topic_tavily_api_key=SecretStr("")),
        ),
        patch("app.services.topic_sources.httpx.get", return_value=response),
        patch("app.services.topic_sources.fetch_public_http") as fetch,
    ):
        sources, _ = collect_sources(["sensor computing"], ["industry"])
    fetch.assert_not_called()
    assert sources[0]["evidence"] == "搜索摘要"


def test_successful_delivery_is_not_sent_twice(database: sessionmaker[Session]) -> None:
    rid = report(database)
    did = share(database, rid, "chat", "chat_a", "queued")
    client = MagicMock()
    client.send_card.return_value = "message-1"
    with (
        patch("app.workers.topic_tasks.SessionLocal", database),
        patch("app.workers.topic_tasks.FeishuService", return_value=client),
    ):
        run_topic.run("delivery", did, 1)
        run_topic.run("delivery", did, 1)
    client.send_card.assert_called_once()
    client.send_card_to_user.assert_not_called()
    with database() as session:
        row = session.get(TopicDelivery, did)
        assert row and row.status == "success" and row.message_id == "message-1"


def test_topic_endpoints_reject_missing_session() -> None:
    with TestClient(app) as client:
        assert client.get("/api/member/topics").status_code == 401
        assert (
            client.post(
                "/api/admin/topics",
                json={"topic": "topic", "instructions": "details", "source_types": ["paper"]},
            ).status_code
            == 401
        )


def test_report_queue_deadline_heartbeat_and_hard_deadline(database):
    now = datetime.now(UTC)
    waiting = report(database, status="queued", updated_at=now - timedelta(minutes=45))
    expired = report(database, status="queued", updated_at=now - timedelta(minutes=121))
    crashed = report(
        database,
        status="running",
        started_at=now - timedelta(minutes=5),
        heartbeat_at=now - timedelta(minutes=4),
    )
    overrun = report(
        database, status="running", started_at=now - timedelta(minutes=11), heartbeat_at=now
    )
    with database() as session:
        assert expire_stale(session) == 3
        assert session.get(TopicReport, waiting).status == "queued"
        for rid in (expired, crashed, overrun):
            assert session.get(TopicReport, rid).status == "failed"
            assert session.get(TopicReport, rid).generation == 2


def test_40_owners_reports_run_once_and_remain_private(client, database):
    ids = [report(database, status="queued", owner_key=f"member:ou_load_{i}") for i in range(40)]
    llm = MagicMock()
    llm.plan_topic.return_value = TopicPlan(queries=["sensor computing"])
    llm.write_topic.return_value = TopicReportBody.model_validate(BODY)
    with (
        patch("app.workers.topic_tasks.SessionLocal", database),
        patch(
            "app.workers.topic_tasks.get_settings",
            return_value=Settings(topic_search_mode="legacy"),
        ),
        patch("app.workers.topic_tasks.LlmService", return_value=llm),
        patch("app.workers.topic_tasks.collect_sources", return_value=([SOURCE], [])),
    ):
        for rid in ids:
            run_topic.run("report", rid, 1)
            run_topic.run("report", rid, 1)
    assert llm.write_topic.call_count == 40
    for rid in ids:
        assert client.get(f"/api/member/topics/{rid}").status_code == 404
    assert client.get("/api/admin/topics").json()["total"] == 40


def test_gptr_report_config_empty_and_bad_citation(database: sessionmaker[Session]) -> None:
    gptr = Settings(topic_search_mode="gptr")
    missing = report(database, status="queued")
    with (
        patch("app.workers.topic_tasks.SessionLocal", database),
        patch("app.workers.topic_tasks.get_settings", return_value=gptr),
        patch(
            "app.workers.topic_tasks.collect_with_gptr",
            side_effect=TopicSearchConfigError("未配置网页检索，请配置 Tavily 后再试"),
        ),
    ):
        run_topic.run("report", missing, 1)
    with database() as session:
        row = session.get(TopicReport, missing)
        assert row and row.status == "failed" and "未配置网页检索" in (row.error or "")

    llm = MagicMock()
    llm.write_topic.return_value = TopicReportBody.model_validate(BODY)
    empty = report(database, status="queued")
    with (
        patch("app.workers.topic_tasks.SessionLocal", database),
        patch("app.workers.topic_tasks.get_settings", return_value=gptr),
        patch("app.workers.topic_tasks.LlmService", return_value=llm),
        patch("app.workers.topic_tasks.collect_with_gptr", return_value=([], [])),
    ):
        run_topic.run("report", empty, 1)
    with database() as session:
        row = session.get(TopicReport, empty)
        assert row and row.status == "failed" and "未获得" in (row.error or "")
    assert llm.write_topic.call_count == 0

    bad = report(database, status="queued")
    llm.write_topic.return_value = TopicReportBody(
        summary="错误", sections=[{"title": "错误引用", "content": "内容", "source_ids": [99]}]
    )
    with (
        patch("app.workers.topic_tasks.SessionLocal", database),
        patch("app.workers.topic_tasks.get_settings", return_value=gptr),
        patch("app.workers.topic_tasks.LlmService", return_value=llm),
        patch("app.workers.topic_tasks.collect_with_gptr", return_value=([SOURCE], [])),
    ):
        run_topic.run("report", bad, 1)
    with database() as session:
        row = session.get(TopicReport, bad)
        assert row and row.status == "failed"


def test_reports_use_separate_queue(database):
    rid = report(database, status="queued")
    with patch.object(run_topic, "apply_async") as enqueue:
        enqueue_topic("report", rid, 1)
        assert enqueue.call_args.kwargs["queue"] == "topic_research"
        enqueue_topic("question", "question-id", 1)
        assert enqueue.call_args.kwargs["queue"] == "llm"


@pytest.fixture(autouse=True)
def production_quality_fixture(monkeypatch):
    """Supply real-shaped two-pass outputs to existing orchestration tests."""
    original = MagicMock

    def factory(*args, **kwargs):
        mock = original(*args, **kwargs)
        from app.schemas.topics import TopicReportReview

        mock.review_topic.return_value = TopicReportReview(issues=[], missing_requirements=[])
        mock.score_topic_sources.side_effect = lambda topic, instructions, candidates, pass_index: [
            {
                "candidate_key": s["candidate_key"],
                "score": 80,
                "concept_match": True,
                "sufficient_evidence": True,
                "reason": "synthetic relevant evidence",
                "model": "fake",
            }
            for s in candidates
        ]
        return mock

    monkeypatch.setattr(__import__(__name__, fromlist=["MagicMock"]), "MagicMock", factory)


def test_tencent_missing_keys_fail_before_model_and_paid_requests(database):
    rid = report(database, status="queued", source_types=["paper", "web"])
    settings = Settings(_env_file=None, topic_search_mode="tencent")
    with (
        patch("app.workers.topic_tasks.SessionLocal", database),
        patch("app.workers.topic_tasks.get_settings", return_value=settings),
        patch("app.workers.topic_tasks.LlmService") as llm,
        patch("app.workers.topic_tasks.collect_sources") as collect,
    ):
        run_topic.run("report", rid, 1)
    llm.assert_not_called()
    collect.assert_not_called()
    with database() as session:
        row = session.get(TopicReport, rid)
        assert row.status == "failed" and row.stage == "腾讯搜索未配置"
        assert "API KEY" in row.error
