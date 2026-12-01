"""Real isolated PostgreSQL/Redis; network and LLM adapters are explicit fixtures."""

from __future__ import annotations

import io
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.security import AdminPrincipal, MemberPrincipal, require_admin, require_member
from app.core.config import Settings
from app.db.models import (
    FeishuChat,
    MemberAccount,
    MemberChatSubscription,
    MemberProfile,
    NewsFeed,
    NewsItem,
    NewsMatch,
    TopicReport,
)
from app.db.models_lab_directions import LabDirection, LabDirectionMaterial
from app.db.models_libraries import (
    LabDirectionMembership,
    LabDirectionProfileVersion,
    TopicKnowledgeResource,
    TopicKnowledgeVersion,
)
from app.db.session import get_db
from app.main import app
from app.schemas.llm import DirectionHit, MatchAssessment, NewsAnalysis
from app.schemas.topics import TopicAnswer
from app.services import lab_directions, lab_memberships, topic_knowledge
from app.services.combined_recommendations import combine, delivery_check
from app.services.lab_directions import LabDirectionError
from app.services.news_pipeline import NewsPipelineService
from app.services.pipeline import to_member_context
from app.services.web_fetch import FetchedPage
from tests.test_lab_directions_integration import lab_db as _lab_db

lab_db = _lab_db

pytestmark = pytest.mark.integration


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    s = Settings(
        _env_file=None,
        lab_directions_enabled=True,
        lab_memberships_enabled=True,
        lab_recommendations_enabled=True,
        topic_knowledge_enabled=True,
        academic_research_enabled=True,
        topic_knowledge_dir=str(tmp_path / "knowledge"),
        redis_url=os.environ.get("AIHOT_TEST_REDIS_URL", "redis://127.0.0.1:56397/11"),
    )
    for module in (lab_directions, lab_memberships, topic_knowledge):
        monkeypatch.setattr(module, "get_settings", lambda: s)
    import app.api.routes.topic_knowledge as routes

    monkeypatch.setattr(routes, "get_settings", lambda: s)
    import app.api.routes.member_lab_directions as member_routes

    monkeypatch.setattr(member_routes, "get_settings", lambda: s)
    import app.api.routes.admin_lab_directions as admin_routes

    monkeypatch.setattr(admin_routes, "get_settings", lambda: s)
    return s


@pytest.fixture
def seeded(lab_db: sessionmaker[Session], settings: Settings) -> dict[str, Any]:
    with lab_db() as session:
        accounts = [
            MemberAccount(
                username="owner",
                open_id="owner",
                display_name="负责人",
                password_hash="synthetic",
                enabled=True,
            ),
            MemberAccount(
                username="member",
                open_id="member",
                display_name="同学甲",
                password_hash="synthetic",
                enabled=True,
            ),
        ]
        session.add_all(accounts)
        session.flush()
        session.add_all(
            [
                FeishuChat(chat_id="one", chat_name="群一"),
                FeishuChat(chat_id="two", chat_name="群二"),
            ]
        )
        session.flush()
        profile = MemberProfile(
            primary_chat_id="one",
            open_id="member",
            name="同学甲",
            keywords=["robotics"],
            negative_keywords=[],
            enabled=True,
        )
        session.add(profile)
        session.flush()
        session.add_all(
            [
                MemberChatSubscription(
                    chat_id="one", member_profile_id=profile.id, enabled=True
                ),
                MemberChatSubscription(
                    chat_id="two", member_profile_id=profile.id, enabled=True
                ),
            ]
        )
        directions = [
            LabDirection(
                name="事件相机",
                name_key="事件相机",
                description="事件相机运动估计与三维重建方向",
                status="active",
                owner_account_id=accounts[0].id,
            ),
            LabDirection(
                name="钙钛矿",
                name_key="钙钛矿",
                description="钙钛矿材料与器件稳定性研究方向",
                status="active",
                owner_account_id=accounts[0].id,
            ),
        ]
        session.add_all(directions)
        session.flush()
        material = LabDirectionMaterial(
            direction_id=directions[0].id,
            kind="paper",
            extracted_payload={"kind_source": "user"},
            title="Event camera reconstruction",
            source_kind="manual",
            dedupe_key="synthetic-material",
            processing_status="ready",
            ai_status="skipped",
            abstract="Event cameras estimate motion and reconstruct 3D scenes.",
            tags=["event camera"],
            authors=[],
        )
        session.add(material)
        report = TopicReport(
            owner_key="admin:teacher",
            owner_name="教师",
            topic="事件相机",
            instructions="synthetic",
            source_types=["paper", "web"],
            status="completed",
            generation=1,
            sources=[
                {
                    "id": 1,
                    "title": "Event camera motion reconstruction",
                    "url": "https://example.org/paper",
                    "kind": "paper",
                    "content": "Event camera motion reconstruction uses asynchronous events.",
                    "evidence_level": "abstract",
                    "citable": True,
                },
                {
                    "id": 2,
                    "title": "事件相机工程博客",
                    "url": "https://example.org/blog",
                    "kind": "web",
                    "content": "事件相机运动重建工程经验。",
                    "evidence_level": "web_text",
                    "citable": True,
                },
            ],
            report={"summary": "test", "sections": []},
        )
        session.add(report)
        session.flush()
        session.commit()
        return {
            "owner": accounts[0].id,
            "member": accounts[1].id,
            "profile": profile.id,
            "other_profile": profile.id,
            "d1": directions[0].id,
            "d2": directions[1].id,
            "material": material.id,
            "report": report.id,
        }


def test_multiple_memberships_idempotent_and_preserve_materials(
    lab_db: sessionmaker[Session], seeded: dict[str, Any]
) -> None:
    with lab_db() as session:
        for direction in (seeded["d1"], seeded["d2"]):
            assert lab_memberships.set_membership(
                session, seeded["member"], direction, active=True
            )["joined"]
            assert not lab_memberships.set_membership(
                session, seeded["member"], direction, active=True
            )["changed"]
        session.commit()
        assert session.scalar(select(func.count()).select_from(LabDirectionMembership)) == 2
        summary = lab_memberships.membership_summaries(session, [seeded["d1"]], seeded["member"])[
            seeded["d1"]
        ]
        assert summary["member_count"] == 2
        assert next(m for m in summary["members"] if not m["is_owner"])["display_name"] == "同学甲"
        lab_memberships.set_membership(session, seeded["member"], seeded["d1"], active=False)
        session.commit()
        assert session.get(LabDirectionMaterial, seeded["material"]) is not None
        assert (
            session.scalar(
                select(func.count())
                .select_from(LabDirectionMembership)
                .where(LabDirectionMembership.active.is_(True))
            )
            == 1
        )


def test_pending_archived_account_and_cross_chat(
    lab_db: sessionmaker[Session], seeded: dict[str, Any], settings: Settings
) -> None:
    with lab_db() as session:
        lab_memberships.set_membership(session, seeded["member"], seeded["d1"], active=True)
        session.commit()
        a = to_member_context(session.get(MemberProfile, seeded["profile"]), session, settings)
        b = to_member_context(
            session.get(MemberProfile, seeded["other_profile"]), session, settings
        )
        assert len(a.lab_directions) == len(b.lab_directions) == 1
        direction = session.get(LabDirection, seeded["d1"])
        direction.status = "archived"
        session.commit()
        assert not to_member_context(
            session.get(MemberProfile, seeded["profile"]), session, settings
        ).lab_directions
        with pytest.raises(LabDirectionError):
            lab_memberships.set_membership(session, seeded["member"], direction.id, active=True)
        session.rollback()
        lab_memberships.set_membership(session, seeded["member"], direction.id, active=False)
        session.commit()
        direction.status = "active"
        session.commit()
        assert not lab_memberships.joined_contexts(session, "member", settings)


def test_profile_auto_activation_manual_override_and_deleted_evidence(
    lab_db: sessionmaker[Session],
    seeded: dict[str, Any],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Llm:
        def __init__(self, *args: Any):
            pass

        def build_lab_profile(self, context: Any) -> dict[str, Any]:
            return {
                "overview": "事件相机运动估计",
                "keywords": ["event camera", "motion estimation"],
            }

    monkeypatch.setattr("app.services.llm_service.LlmService", Llm)
    with lab_db() as session:
        assert lab_memberships.build_profile(session, seeded["d1"])["ok"]
        direction = session.get(LabDirection, seeded["d1"])
        assert (
            lab_memberships.effective_profile(session, direction, settings)["source"] == "materials"
        )
        lab_memberships.correct_profile(session, direction.id, {"keywords": ["owner override"]})
        session.commit()
        m = session.get(LabDirectionMaterial, seeded["material"])
        m.abstract = "Updated event reconstruction evidence"
        session.commit()
        assert lab_memberships.build_profile(session, direction.id)["ok"]
        profile = lab_memberships.effective_profile(session, direction, settings)
        assert profile["payload"]["keywords"] == ["owner override"]
        assert session.scalar(select(func.count()).select_from(LabDirectionProfileVersion)) == 3
        m.removed_at = datetime.now(UTC)
        session.commit()
        assert (
            lab_memberships.effective_profile(session, direction, settings)["source"]
            == "name_description"
        )


@pytest.mark.parametrize("personal", [0, 95])
def test_leave_rechecks_pending_delivery_preserves_personal(
    lab_db: sessionmaker[Session], seeded: dict[str, Any], settings: Settings, personal: int
) -> None:
    with lab_db() as session:
        lab_memberships.set_membership(session, seeded["member"], seeded["d1"], active=True)
        session.commit()
        p = session.get(MemberProfile, seeded["profile"])
        c = to_member_context(p, session, settings)
        d = c.lab_directions[0]
        a = MatchAssessment(
            member_profile_id=p.id,
            score=95,
            personal_score=personal,
            personal_reason="个人机器人兴趣",
            reason="x",
            lab_direction_hits=[
                DirectionHit(
                    direction_id=d.direction_id,
                    direction_version_id=d.version_id,
                    score=95,
                    reason="方向证据",
                )
            ],
        )
        _, _, evidence = combine(c, a, "event camera robotics", 80)
        assert delivery_check(session, settings, p, "event camera robotics", evidence, 80)[0]
        lab_memberships.set_membership(session, seeded["member"], seeded["d1"], active=False)
        session.commit()
        ok, reason = delivery_check(session, settings, p, "event camera robotics", evidence, 80)
        assert ok is bool(personal)
        if personal:
            assert "方向" not in reason


def test_news_uses_same_independent_context_and_negative_scope(
    lab_db: sessionmaker[Session], seeded: dict[str, Any], settings: Settings
) -> None:
    with lab_db() as session:
        lab_memberships.set_membership(session, seeded["member"], seeded["d1"], active=True)
        session.commit()
        p = session.get(MemberProfile, seeded["profile"])
        c = to_member_context(p, session, settings)
        d = c.lab_directions[0]
        feed = NewsFeed(name="synthetic", url="https://example.org/rss", enabled=True)
        session.add(feed)
        session.flush()
        item = NewsItem(
            feed_id=feed.id,
            external_id="new",
            published_at=datetime.now(UTC),
            title="Event camera motion reconstruction",
            summary="event camera robotics",
            url="https://example.org/news",
            content_hash="s",
        )
        session.add(item)
        session.flush()
        analysis = NewsAnalysis(
            summary_zh="测试",
            matches=[
                MatchAssessment(
                    member_profile_id=p.id,
                    score=92,
                    personal_score=5,
                    reason="方向匹配",
                    lab_direction_hits=[
                        DirectionHit(
                            direction_id=d.direction_id,
                            direction_version_id=d.version_id,
                            score=92,
                            reason="事件相机",
                        )
                    ],
                )
            ],
        )
        pipeline = NewsPipelineService(session, settings, connect_limiter=False)
        members = pipeline._persist_matches(item, analysis, [p], contexts=[c])
        session.commit()
        assert members[0].score == 92 and "已加入方向" in members[0].reason
        row = session.scalar(select(NewsMatch))
        assert row.combined_evidence["match_class"] == "lab"
        p.negative_keywords = ["event camera"]
        session.commit()
        assert not delivery_check(
            session, settings, p, item.summary, row.combined_evidence, settings.news_threshold
        )[0]


def pdf_bytes() -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=400, height=300)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
    )
    stream = DecodedStreamObject()
    stream.set_data(
        b"BT /F1 12 Tf 30 250 Td "
        b"(Event camera motion reconstruction uses asynchronous visual events.) Tj ET"
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def build_resources(
    session: Session, report_id: str, monkeypatch: pytest.MonkeyPatch
) -> TopicKnowledgeVersion:
    report = session.get(TopicReport, report_id)
    version = topic_knowledge.create_version(session, report)
    session.commit()

    def fetch(url: str, **kwargs: Any) -> FetchedPage:
        pdf = "paper" in url
        text = "事件相机运动重建使用异步事件流。" * 40
        return FetchedPage(
            url=url,
            final_url=url,
            provider="direct",
            kind="pdf" if pdf else "html",
            body=pdf_bytes() if pdf else None,
            text="" if pdf else text,
            title="synthetic",
            description="",
            author="",
            published="",
            metadata={},
            status_code=200,
            fallback_reason=None,
            body_chars=len(text),
            duration_ms=1,
            html="",
        )

    monkeypatch.setattr(topic_knowledge, "fetch_page", fetch)
    for r in list(
        session.scalars(
            select(TopicKnowledgeResource).where(TopicKnowledgeResource.version_id == version.id)
        )
    ):
        topic_knowledge.fetch_resource(session, r.id)
    session.refresh(version)
    assert version.status == "ready"
    return version


def test_web_build_multiple_resource_types_files_and_immutable_versions(
    lab_db: sessionmaker[Session],
    seeded: dict[str, Any],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with lab_db() as session:
        v = build_resources(session, seeded["report"], monkeypatch)
        resources = list(
            session.scalars(
                select(TopicKnowledgeResource).where(TopicKnowledgeResource.version_id == v.id)
            )
        )
        assert {r.kind for r in resources} == {"paper", "blog"}
        assert {r.file_format for r in resources} == {"pdf", "md"}
        original_files = [(r.storage_key, r.sha256) for r in resources]
        assert all(topic_knowledge.storage_path(key).is_file() for key, _ in original_files)
        v2 = topic_knowledge.create_version(
            session, session.get(TopicReport, seeded["report"]), force=True
        )
        session.commit()
        assert v2.id != v.id and v2.version == v.version + 1
        assert session.get(TopicKnowledgeVersion, v.id).status == "ready"
        assert [(r.storage_key, r.sha256) for r in resources] == original_files


def test_no_match_refuses_without_model_and_bad_citation_is_rejected(
    lab_db: sessionmaker[Session],
    seeded: dict[str, Any],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with lab_db() as session:
        v = build_resources(session, seeded["report"], monkeypatch)
        assert topic_knowledge.retrieve(session, v, "量子金融政策") == []
        with patch("app.services.llm_service.LlmService") as model:
            answer = topic_knowledge.answer_question(
                session, v, "test:" + uuid4().hex, "事件相机", "量子金融政策"
            )
            assert answer["insufficient_evidence"] and not answer["citations"]
            model.assert_not_called()

        class Model:
            def answer_kb(self, context: Any) -> TopicAnswer:
                return TopicAnswer(answer="unsupported", source_ids=[999])

        monkeypatch.setattr("app.services.llm_service.LlmService", Model)
        a = topic_knowledge.answer_question(
            session, v, "test:" + uuid4().hex, "事件相机", "event camera reconstruction"
        )
        assert a["insufficient_evidence"] and a["answer"] != "unsupported"


def test_answer_uses_retrieved_passage_and_keeps_version(
    lab_db: sessionmaker[Session],
    seeded: dict[str, Any],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Model:
        def answer_kb(self, context: Any) -> TopicAnswer:
            assert context["sources"][0]["locator"] == "PDF 第 1 页"
            return TopicAnswer(answer="依据资料，事件相机采用异步视觉事件。", source_ids=[1])

        def review_kb_answer(self, context: Any) -> bool:
            return True

    monkeypatch.setattr("app.services.llm_service.LlmService", Model)
    with lab_db() as session:
        v = build_resources(session, seeded["report"], monkeypatch)
        a = topic_knowledge.answer_question(
            session, v, "test:" + uuid4().hex, "事件相机", "event camera reconstruction"
        )
        assert not a["insufficient_evidence"] and a["version_id"] == v.id
        assert a["citations"][0]["locator"] == "PDF 第 1 页"


@pytest.fixture
def client(
    lab_db: sessionmaker[Session], seeded: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> Any:
    def db():
        with lab_db() as session:
            yield session

    app.dependency_overrides[get_db] = db
    app.dependency_overrides[require_admin] = lambda: AdminPrincipal(
        user_id=None, username="teacher"
    )
    app.dependency_overrides[require_member] = lambda: MemberPrincipal(
        account_id=seeded["member"], open_id="member", username="member"
    )
    monkeypatch.setattr("app.workers.knowledge_tasks.enqueue_version", lambda version: True)
    try:
        with TestClient(app) as c:
            yield c
    finally:
        app.dependency_overrides.clear()


def test_api_membership_not_management_and_private_topic_not_visible(
    client: TestClient, seeded: dict[str, Any]
) -> None:
    endpoint = f"/api/member/lab-directions/{seeded['d1']}"
    assert client.put(endpoint + "/membership").status_code == 200
    data = client.get(endpoint).json()
    assert data["joined_by_me"] and not data["can_edit"] and data["member_count"] == 2
    assert (
        client.patch(
            endpoint + "/recommendation-profile", json={"keywords": ["hijack"]}
        ).status_code
        == 403
    )
    assert client.get(f"/api/member/topics/{seeded['report']}/knowledge-base").status_code == 404


def test_file_authorization_wrong_report_and_actual_download(
    client: TestClient,
    lab_db: sessionmaker[Session],
    seeded: dict[str, Any],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with lab_db() as session:
        version = build_resources(session, seeded["report"], monkeypatch)
        resources = list(
            session.scalars(
                select(TopicKnowledgeResource).where(
                    TopicKnowledgeResource.version_id == version.id
                )
            )
        )
        pdf = next(r for r in resources if r.file_format == "pdf")
        path = f"/api/admin/topics/{seeded['report']}/knowledge-base/resources/{pdf.id}/file"
        response = client.get(path + "?inline=true")
        assert response.status_code == 200 and response.content.startswith(b"%PDF-")
        assert response.headers["content-disposition"].startswith("inline")
        assert client.get(path.replace("/api/admin/", "/api/member/")).status_code == 404
        other = TopicReport(
            owner_key="admin:teacher",
            owner_name="teacher",
            topic="另一个主题",
            instructions="test",
            source_types=["web"],
            status="completed",
        )
        session.add(other)
        session.commit()
        assert client.get(path.replace(seeded["report"], other.id)).status_code == 404


def test_concurrent_join_is_idempotent(lab_db, seeded):
    from concurrent.futures import ThreadPoolExecutor

    def join():
        with lab_db() as session:
            result = lab_memberships.set_membership(
                session, seeded["member"], seeded["d1"], active=True
            )
            session.commit()
            return result["changed"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: join(), range(2))) == [False, True]
    with lab_db() as session:
        assert session.scalar(select(func.count()).select_from(LabDirectionMembership)) == 1


def test_late_profile_generation_cannot_replace_manual_correction(
    lab_db, seeded, settings, monkeypatch
):
    class Llm:
        def __init__(self, *args):
            pass

        def build_lab_profile(self, context):
            with lab_db() as concurrent:
                lab_memberships.correct_profile(
                    concurrent, seeded["d1"], {"keywords": ["owner final"]}
                )
                concurrent.commit()
            return {"overview": "late output", "keywords": ["outdated"]}

    monkeypatch.setattr("app.services.llm_service.LlmService", Llm)
    with lab_db() as session:
        result = lab_memberships.build_profile(session, seeded["d1"])
        assert result["reason"] == "superseded"
        direction = session.get(LabDirection, seeded["d1"], populate_existing=True)
        assert lab_memberships.effective_profile(session, direction, settings)["payload"][
            "keywords"
        ] == ["owner final"]
        assert session.scalar(select(func.count()).select_from(LabDirectionProfileVersion)) == 1


def test_dispatch_bounds_recovers_stalled_work_and_ignores_legacy_reports(
    lab_db, seeded, settings, monkeypatch
):
    from datetime import timedelta

    from app.db.models import KnowledgeBase
    from app.workers import knowledge_tasks as tasks

    monkeypatch.setattr(tasks, "SessionLocal", lab_db)
    monkeypatch.setattr(tasks, "get_settings", lambda: settings)
    dispatched = []
    monkeypatch.setattr(
        tasks.fetch_topic_resource,
        "apply_async",
        lambda **kwargs: dispatched.extend(kwargs["args"]),
    )
    monkeypatch.setattr(tasks, "enqueue_version", lambda version_id: True)
    with lab_db() as session:
        report = session.get(TopicReport, seeded["report"])
        report.sources = [
            {**report.sources[0], "id": i, "url": f"https://example.org/{i}"} for i in range(1, 9)
        ]
        version = topic_knowledge.create_version(session, report)
        session.commit()
        vid = version.id
    assert tasks.build_topic_knowledge.run(vid)["queued"] == 4
    assert tasks.build_topic_knowledge.run(vid)["queued"] == 0
    assert len(dispatched) == 4
    with lab_db() as session:
        resources = list(
            session.scalars(
                select(TopicKnowledgeResource)
                .where(TopicKnowledgeResource.version_id == vid)
                .order_by(TopicKnowledgeResource.source_id)
            )
        )
        resources[0].status = "html"
        resources[1].status = "fetching"
        resources[1].metadata_snapshot = {
            "fetch_started_at": (datetime.now(UTC) - timedelta(minutes=4)).isoformat()
        }
        resources[2].status = "queued"
        resources[2].metadata_snapshot = {"enqueued_at": datetime.now(UTC).isoformat()}
        legacy = TopicReport(
            owner_key="admin:teacher",
            owner_name="t",
            topic="legacy",
            instructions="x",
            source_types=["web"],
            status="completed",
        )
        new = TopicReport(
            owner_key="admin:teacher",
            owner_name="t",
            topic="new",
            instructions="x",
            source_types=["web"],
            status="completed",
            academic_config={"build_knowledge_base": True},
        )
        session.add_all([legacy, new])
        session.commit()
        legacy_id, new_id = legacy.id, new.id
    assert tasks.reconcile_topic_knowledge.run()["queued"] == 1
    with lab_db() as session:
        assert (
            session.scalar(select(KnowledgeBase).where(KnowledgeBase.report_id == legacy_id))
            is None
        )
        assert (
            session.scalar(select(KnowledgeBase).where(KnowledgeBase.report_id == new_id))
            is not None
        )
        assert session.get(TopicKnowledgeResource, resources[1].id).status == "pending"
        assert session.get(TopicKnowledgeResource, resources[2].id).status == "queued"
        assert session.get(TopicKnowledgeResource, resources[-1].id).status == "pending"
        report = session.get(TopicReport, seeded["report"])
        report.generation += 1
        session.commit()
    assert tasks.build_topic_knowledge.run(vid)["queued"] == 0
    with lab_db() as session:
        assert not session.scalar(
            select(TopicKnowledgeResource).where(
                TopicKnowledgeResource.version_id == vid,
                TopicKnowledgeResource.status.in_(["pending", "queued", "fetching"]),
            )
        )


def test_selected_resource_scope_and_failed_support_review(lab_db, seeded, settings, monkeypatch):
    class Model:
        def answer_kb(self, context):
            assert all(s["source_id"] == 2 for s in context["sources"])
            return TopicAnswer(answer="伪造的实验结果", source_ids=[1])

        def review_kb_answer(self, context):
            return False

    monkeypatch.setattr("app.services.llm_service.LlmService", Model)
    with lab_db() as session:
        version = build_resources(session, seeded["report"], monkeypatch)
        resource = session.scalar(
            select(TopicKnowledgeResource).where(
                TopicKnowledgeResource.version_id == version.id,
                TopicKnowledgeResource.source_id == 2,
            )
        )
        passages = topic_knowledge.retrieve(
            session, version, "总结这篇资料", resource_id=resource.id
        )
        assert passages and all(p["source_id"] == 2 for p in passages)
        answer = topic_knowledge.answer_question(
            session,
            version,
            "test:" + uuid4().hex,
            "topic",
            "总结这篇资料",
            resource_id=resource.id,
        )
        assert answer["insufficient_evidence"] and not answer["citations"]


def test_manual_upload_creates_new_version_and_tamper_is_detected(
    client, lab_db, seeded, settings, monkeypatch
):
    with lab_db() as session:
        version = build_resources(session, seeded["report"], monkeypatch)
        resource = session.scalar(
            select(TopicKnowledgeResource).where(
                TopicKnowledgeResource.version_id == version.id,
                TopicKnowledgeResource.source_id == 1,
            )
        )
        resource_id, old_hash = resource.id, resource.sha256
    path = f"/api/admin/topics/{seeded['report']}/knowledge-base/resources/{resource_id}/file"
    result = client.post(path, content=pdf_bytes(), headers={"Content-Type": "application/pdf"})
    assert result.status_code == 201, result.text
    assert result.json()["version_id"] != version.id
    with lab_db() as session:
        original = session.get(TopicKnowledgeResource, resource_id)
        assert original.sha256 == old_hash
        topic_knowledge.storage_path(original.storage_key).write_bytes(b"tampered")
    assert client.get(path).status_code == 409


def test_news_without_qualified_members_is_excluded(lab_db, seeded, settings):
    from app.services.cards import NewsDigestItem

    with lab_db() as session:
        pipeline = NewsPipelineService(session, settings, connect_limiter=False)
        item = NewsDigestItem(
            news_item_id=1,
            title="General news",
            url="https://example.org/news",
            summary_zh="普通资讯",
            source_name="test",
            members=[],
        )
        assert pipeline._select_group([item]) == []
        assert pipeline._select_for_member([item], "member", {1}) == []
        pipeline._lab_members = {"member"}
        assert pipeline._select_group([item]) == []
        assert pipeline._select_for_member([item], "member", {1}) == []


def test_paper_persistence_uses_lab_score_and_exit_rechecks_snapshot(
    lab_db, seeded, settings, monkeypatch
):
    from app.db.models import Paper, PaperMatch
    from app.schemas.llm import PaperAnalysis
    from app.services.direction_evidence import delivery_allowed
    from app.services.pipeline import PipelineService

    with lab_db() as session:
        lab_memberships.set_membership(session, seeded["member"], seeded["d1"], active=True)
        session.commit()
        profile = session.get(MemberProfile, seeded["profile"])
        context = to_member_context(profile, session, settings)
        direction = context.lab_directions[0]
        paper = Paper(
            source="arxiv",
            external_id="synthetic-paper",
            title="Event camera reconstruction",
            abstract="event camera motion",
            url="https://example.org/p",
            published_at=datetime.now(UTC),
            authors=[],
            categories=[],
        )
        session.add(paper)
        session.flush()
        service = PipelineService.__new__(PipelineService)
        service._session, service._settings = session, settings
        result = service._persist_analysis(
            paper,
            PaperAnalysis(
                summary_zh="test",
                matches=[
                    MatchAssessment(
                        member_profile_id=profile.id,
                        score=92,
                        personal_score=5,
                        reason="lab",
                        lab_direction_hits=[
                            DirectionHit(
                                direction_id=direction.direction_id,
                                direction_version_id=direction.version_id,
                                score=92,
                                reason="event camera",
                            )
                        ],
                    )
                ],
            ),
            [profile],
            None,
            None,
            contexts=[context],
        )
        session.commit()
        match = session.scalar(select(PaperMatch).where(PaperMatch.paper_id == paper.id))
        assert (
            result == [profile.id]
            and match.score == 92
            and match.combined_evidence["match_class"] == "lab"
        )
        assert delivery_allowed(
            session,
            settings,
            profile,
            paper,
            [],
            threshold=80,
            combined_evidence=match.combined_evidence,
        )
        assert not delivery_allowed(
            session,
            settings.model_copy(update={"lab_recommendations_enabled": False}),
            profile,
            paper,
            [],
            threshold=80,
            combined_evidence=match.combined_evidence,
        )
        lab_memberships.set_membership(session, seeded["member"], seeded["d1"], active=False)
        session.commit()
        assert not delivery_allowed(
            session,
            settings,
            profile,
            paper,
            [],
            threshold=80,
            combined_evidence=match.combined_evidence,
        )


def test_news_pending_lab_only_item_drops_after_leave(lab_db, seeded, settings, monkeypatch):

    with lab_db() as session:
        lab_memberships.set_membership(session, seeded["member"], seeded["d1"], active=True)
        session.commit()
        profile = session.get(MemberProfile, seeded["profile"])
        context = to_member_context(profile, session, settings)
        direction = context.lab_directions[0]
        feed = NewsFeed(name="test", url="https://example.org/feed", enabled=True)
        session.add(feed)
        session.flush()
        item = NewsItem(
            feed_id=feed.id,
            external_id="pending",
            published_at=datetime.now(UTC),
            title="event camera",
            summary="event camera motion",
            url="https://example.org/n",
            content_hash="synthetic",
        )
        session.add(item)
        session.flush()
        pipeline = NewsPipelineService(session, settings, connect_limiter=False)
        pipeline._persist_matches(
            item,
            NewsAnalysis(
                summary_zh="test",
                matches=[
                    MatchAssessment(
                        member_profile_id=profile.id,
                        score=95,
                        personal_score=0,
                        reason="lab only",
                        lab_direction_hits=[
                            DirectionHit(
                                direction_id=direction.direction_id,
                                direction_version_id=direction.version_id,
                                score=95,
                                reason="event camera",
                            )
                        ],
                    )
                ],
            ),
            [profile],
            contexts=[context],
        )
        session.commit()
        monkeypatch.setattr(
            "app.services.news_feeds.effective_feed_ids_for_open_id", lambda *args: {feed.id}
        )
        assert pipeline._items_from_ids([item.id], "one", open_id="member")
        lab_memberships.set_membership(session, seeded["member"], seeded["d1"], active=False)
        session.commit()
        assert pipeline._items_from_ids([item.id], "one", open_id="member") == []
        rollback = NewsPipelineService(
            session,
            settings.model_copy(update={"lab_recommendations_enabled": False}),
            connect_limiter=False,
        )
        assert rollback._items_from_ids([item.id], "one", open_id="member") == []


def test_owner_is_counted_without_implicit_join(lab_db, seeded, settings):
    with lab_db() as session:
        result = lab_memberships.membership_summaries(session, [seeded["d1"]], seeded["owner"])[
            seeded["d1"]
        ]
        assert result["member_count"] == 1 and not result["joined_by_me"]
        assert result["members"] == [
            {
                "account_id": seeded["owner"],
                "display_name": "负责人",
                "joined_at": None,
                "is_me": True,
                "is_owner": True,
            }
        ]
        assert session.scalar(select(func.count()).select_from(LabDirectionMembership)) == 0
        assert lab_memberships.joined_contexts(session, "owner", settings) == []
        lab_memberships.set_membership(session, seeded["owner"], seeded["d1"], active=True)
        session.commit()
        result = lab_memberships.membership_summaries(session, [seeded["d1"]], seeded["owner"])[
            seeded["d1"]
        ]
        assert result["member_count"] == 1 and result["joined_by_me"]
        assert result["members"][0]["joined_at"] is not None
        lab_memberships.set_membership(session, seeded["owner"], seeded["d1"], active=False)
        session.commit()
        result = lab_memberships.membership_summaries(session, [seeded["d1"]], seeded["owner"])[
            seeded["d1"]
        ]
        assert result["member_count"] == 1 and not result["joined_by_me"]


def test_owner_transfer_updates_roster_and_deduplicates(lab_db, seeded):
    with lab_db() as session:
        for account in ["owner", "member"]:
            lab_memberships.set_membership(session, seeded[account], seeded["d1"], active=True)
        direction = session.get(LabDirection, seeded["d1"])
        direction.owner_account_id = seeded["member"]
        session.commit()
        result = lab_memberships.membership_summaries(
            session, [seeded["d1"], seeded["d2"]], seeded["member"]
        )
        assert result[seeded["d1"]]["member_count"] == 2
        assert result[seeded["d1"]]["members"][0]["account_id"] == seeded["member"]
        assert sum(m["is_owner"] for m in result[seeded["d1"]]["members"]) == 1
        assert result[seeded["d2"]]["member_count"] == 1
        assert result[seeded["d2"]]["members"][0]["account_id"] == seeded["owner"]
        page = lab_memberships.members(session, direction, seeded["member"], page=2, page_size=1)
        assert page["total"] == 2 and len(page["items"]) == 1
        assert page["items"][0]["account_id"] == seeded["owner"]


def test_unassigned_owner_and_disabled_joiner_counts(lab_db, seeded):
    with lab_db() as session:
        direction = session.get(LabDirection, seeded["d1"])
        direction.owner_account_id = None
        session.commit()
        assert (
            lab_memberships.membership_summaries(session, [direction.id])[direction.id][
                "member_count"
            ]
            == 0
        )
        direction.owner_account_id = seeded["owner"]
        lab_memberships.set_membership(session, seeded["member"], direction.id, active=True)
        session.get(MemberAccount, seeded["member"]).enabled = False
        session.commit()
        result = lab_memberships.membership_summaries(session, [direction.id])[direction.id]
        assert result["member_count"] == 1 and result["members"][0]["is_owner"]


def test_api_roster_matches_inclusive_count(client, seeded):
    endpoint = f"/api/member/lab-directions/{seeded['d1']}"
    assert client.put(endpoint + "/membership").status_code == 200
    detail = client.get(endpoint).json()
    members = client.get(endpoint + "/members?page=1&page_size=1").json()
    assert detail["member_count"] == members["total"] == 2
    assert len(detail["members"]) == 2
    assert members["items"][0]["is_owner"]
    admin = client.get(endpoint.replace("/api/member/", "/api/admin/")).json()
    assert admin["member_count"] == detail["member_count"]
