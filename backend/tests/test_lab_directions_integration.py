r"""Integration tests for lab directions and shared materials.

Requires a disposable PostgreSQL:
    $env:LAB_TEST_DATABASE_URL='postgresql+psycopg://...'
    .venv/Scripts/python.exe -m pytest -m integration tests/test_lab_directions_integration.py
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.base import Base
from app.db.models import MemberAccount, Paper, PaperSummary
from app.db.models_lab_directions import (
    AI_SKIPPED,
    PROCESSING_READY,
    LabDirectionMaterial,
    LabMaterialFile,
)
from app.schemas.lab_directions import (
    LabDirectionApprove,
    LabDirectionCreate,
    LabDirectionPatch,
    LabDirectionSubmit,
    LabMaterialCreate,
    LabMaterialPatch,
)
from app.services import lab_directions, lab_ingestion, lab_materials
from app.services.lab_directions import LabDirectionError
from app.services.web_fetch import FetchedPage, FetchError

pytestmark = pytest.mark.integration


@pytest.fixture
def lab_db() -> Iterator[sessionmaker[Session]]:
    url = os.environ.get("LAB_TEST_DATABASE_URL") or os.environ.get("RD_TEST_DATABASE_URL")
    if not url:
        pytest.skip("LAB_TEST_DATABASE_URL must point to a disposable PostgreSQL")
    schema = "lab_test_" + uuid4().hex
    admin = create_engine(url)
    with admin.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    engine = create_engine(
        url,
        execution_options={"schema_translate_map": {None: schema}},
        pool_pre_ping=True,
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
def settings(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Settings:
    resolved = Settings(
        _env_file=None,
        lab_directions_enabled=True,
        lab_upload_dir=str(tmp_path / "lab_uploads"),
        lab_similarity_threshold=0.85,
    )
    for module in (lab_directions, lab_materials, lab_ingestion):
        monkeypatch.setattr(module, "get_settings", lambda: resolved)
    return resolved


@pytest.fixture
def seeded(lab_db: sessionmaker[Session]) -> dict[str, int]:
    now = datetime.now(UTC)
    with lab_db() as session:
        owner = MemberAccount(
            username="owner01",
            open_id="ou_owner",
            password_hash="synthetic",
            display_name="博士甲",
            enabled=True,
        )
        member = MemberAccount(
            username="member01",
            open_id="ou_member",
            password_hash="synthetic",
            display_name="硕士乙",
            enabled=True,
        )
        other = MemberAccount(
            username="member02",
            open_id="ou_other",
            password_hash="synthetic",
            display_name="硕士丙",
            enabled=True,
        )
        session.add_all([owner, member, other])
        session.flush()
        paper = Paper(
            source="arxiv",
            external_id="2401.00001",
            title="Event Camera Object Detection",
            abstract="A study of event-camera detection on edge devices.",
            authors=["Alice", "Bob"],
            url="https://arxiv.org/abs/2401.00001",
            categories=["cs.CV"],
            published_at=now,
            raw={},
        )
        session.add(paper)
        session.flush()
        session.add(
            PaperSummary(
                paper_id=paper.id,
                summary_zh="事件相机目标检测综述。",
                keywords=["事件相机", "目标检测"],
                model="test-model",
            )
        )
        session.commit()
        return {
            "owner_id": owner.id,
            "member_id": member.id,
            "other_id": other.id,
            "paper_id": paper.id,
        }


def _create_direction(
    session: Session,
    seeded: dict[str, int],
    *,
    name: str = "具身智能",
    description: str = "关注具身智能的感知、决策与控制，以及真实环境中的泛化能力。",
) -> Any:
    direction, _ = lab_directions.create_admin(
        session,
        None,
        LabDirectionCreate(
            name=name,
            description=description,
            owner_account_id=seeded["owner_id"],
        ),
    )
    session.commit()
    return direction


def _manual(
    session: Session,
    direction: Any,
    account_id: int,
    *,
    title: str = "Event Camera Survey",
    doi: str | None = "10.1000/xyz",
) -> Any:
    return lab_materials.create_manual(
        session,
        direction,
        account_id,
        LabMaterialCreate(source_kind="manual", title=title, doi=doi),
    )


def test_submit_approve_and_visibility(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    with lab_db() as session:
        direction, _ = lab_directions.submit_member(
            session,
            seeded["member_id"],
            LabDirectionSubmit(
                name="具身智能",
                description="关注具身智能的感知、决策与控制，以及真实环境中的泛化能力。",
            ),
        )
        session.commit()
        assert direction.status == "pending"
        assert lab_directions.list_member(session, seeded["other_id"])["total"] == 0
        own = lab_directions.list_member(session, seeded["member_id"])
        assert own["total"] == 1

        lab_directions.approve(
            session,
            None,
            direction.id,
            LabDirectionApprove(owner_account_id=seeded["owner_id"]),
        )
        session.commit()

        visible = lab_directions.list_member(session, seeded["other_id"])
        assert visible["total"] == 1
        detail = lab_directions.detail(
            session, lab_directions.load_direction(session, direction.id)
        )
        assert [event["action"] for event in detail["events"]][:2] == ["approved", "submitted"]


def test_approve_requires_valid_owner(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    with lab_db() as session:
        direction, _ = lab_directions.submit_member(
            session,
            seeded["member_id"],
            LabDirectionSubmit(
                name="AI for Science",
                description="关注人工智能方法在自然科学发现中的应用与可解释性。",
            ),
        )
        session.commit()
        with pytest.raises(LabDirectionError) as exc:
            lab_directions.approve(
                session,
                None,
                direction.id,
                LabDirectionApprove(owner_account_id=999999),
            )
        assert exc.value.status_code == 422
        assert direction.status == "pending"


def test_duplicate_name_and_similarity(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    with lab_db() as session:
        _create_direction(session, seeded, name="event camera object detection")
        with pytest.raises(LabDirectionError) as exc:
            _create_direction(session, seeded, name="Event Camera Object Detection")
        assert exc.value.code == "duplicate_name"
        similar = lab_directions.similar_directions(
            session, "event camera object detection v2"
        )
        assert similar and similar[0]["name"] == "event camera object detection"


def test_manual_material_dedupe_and_permissions(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    with lab_db() as session:
        direction = _create_direction(session, seeded)
        material, duplicate = _manual(session, direction, seeded["member_id"])
        session.commit()
        assert duplicate is False
        assert material.processing_status == PROCESSING_READY

        same, duplicate = _manual(session, direction, seeded["member_id"], title="Other title")
        session.commit()
        assert duplicate is True
        assert same.id == material.id

        with pytest.raises(LabDirectionError) as exc:
            lab_materials.update_material(
                session,
                material,
                direction,
                seeded["other_id"],
                LabMaterialPatch(title="Hijacked"),
                is_admin=False,
            )
        assert exc.value.status_code == 403

        lab_materials.update_material(
            session,
            material,
            direction,
            seeded["member_id"],
            LabMaterialPatch(title="Updated title"),
            is_admin=False,
        )
        session.commit()
        assert material.title == "Updated title"

        lab_materials.soft_delete_material(
            session, material, direction, seeded["member_id"], is_admin=False
        )
        session.commit()
        listing = lab_materials.list_materials(
            session, direction, viewer_account_id=seeded["member_id"]
        )
        assert listing["total"] == 0


def test_upload_download_and_cleanup(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    payload = b"%PDF-1.4 synthetic test bytes"
    with lab_db() as session:
        direction = _create_direction(session, seeded)
        material, duplicate = lab_materials.create_upload(
            session,
            direction,
            seeded["member_id"],
            filename="paper.pdf",
            content_type="application/pdf",
            data=payload,
        )
        session.commit()
        assert duplicate is False
        assert material.file_id is not None
        assert lab_materials.read_file_bytes(session, material) == payload

        same, duplicate = lab_materials.create_upload(
            session,
            direction,
            seeded["member_id"],
            filename="paper.pdf",
            content_type="application/pdf",
            data=payload,
        )
        session.commit()
        assert duplicate is True
        assert same.id == material.id

        lab_materials.soft_delete_material(
            session, material, direction, seeded["member_id"], is_admin=False
        )
        session.commit()
        file_row = session.get(LabMaterialFile, material.file_id)
        assert file_row is not None
        storage_key = file_row.storage_key
        file_row.deleted_at = datetime.now(UTC) - timedelta(days=31)
        session.commit()

        removed = lab_materials.cleanup_removed_files(session)
        session.commit()
        assert removed == 1
        assert session.get(LabMaterialFile, file_row.id) is None
        assert not (Path(settings.lab_upload_dir) / storage_key).exists()


def test_unsafe_url_is_rejected_without_request(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    with lab_db() as session:
        direction = _create_direction(session, seeded)
        with pytest.raises(LabDirectionError) as exc:
            lab_materials.create_url(
                session,
                direction,
                seeded["member_id"],
                url="http://127.0.0.1/secret.pdf",
            )
        assert exc.value.status_code == 422
        assert lab_materials.list_materials(session, direction)["total"] == 0


def test_library_import_reuses_summary_and_dedupes(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    with lab_db() as session:
        direction = _create_direction(session, seeded)
        result = lab_materials.create_from_library(
            session,
            direction,
            seeded["member_id"],
            paper_ids=[seeded["paper_id"]],
        )
        session.commit()
        assert len(result["created"]) == 1
        material = session.scalar(
            select(LabDirectionMaterial).where(
                LabDirectionMaterial.direction_id == direction.id
            )
        )
        assert material is not None
        assert material.ai_status == AI_SKIPPED
        assert material.summary_zh == "事件相机目标检测综述。"

        again = lab_materials.create_from_library(
            session,
            direction,
            seeded["member_id"],
            paper_ids=[seeded["paper_id"]],
        )
        session.commit()
        assert again["created"] == []
        assert again["skipped"][0]["reason"] == "duplicate"


def test_archive_restore_and_delete(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    with lab_db() as session:
        direction = _create_direction(session, seeded)
        with pytest.raises(LabDirectionError):
            lab_directions.archive(
                session, direction.id, is_admin=False, account_id=seeded["other_id"]
            )

        lab_directions.archive(
            session, direction.id, is_admin=False, account_id=seeded["owner_id"]
        )
        session.commit()
        assert direction.status == "archived"
        with pytest.raises(LabDirectionError) as exc:
            _manual(session, direction, seeded["member_id"])
        assert exc.value.code == "archived"

        lab_directions.restore(session, None, direction.id)
        session.commit()
        assert direction.status == "active"

        with pytest.raises(LabDirectionError):
            lab_directions.delete(session, None, direction.id, direction.name)

        lab_directions.archive(session, direction.id, is_admin=False, account_id=seeded["owner_id"])
        session.commit()
        with pytest.raises(LabDirectionError):
            lab_directions.delete(session, None, direction.id, "wrong name")
        lab_directions.delete(session, None, direction.id, direction.name)
        session.commit()
        assert session.get(type(direction), direction.id) is None


def test_member_cannot_view_other_pending_or_edit_owner(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    with lab_db() as session:
        direction, _ = lab_directions.submit_member(
            session,
            seeded["member_id"],
            LabDirectionSubmit(
                name="机器人学习",
                description="关注机器人操作、强化学习与仿真到现实的迁移问题。",
            ),
        )
        session.commit()
        with pytest.raises(LabDirectionError) as exc:
            lab_directions.load_for_member(session, seeded["other_id"], direction.id)
        assert exc.value.status_code == 404

        with pytest.raises(LabDirectionError) as exc:
            lab_directions.update_direction(
                session,
                direction.id,
                LabDirectionPatch(name="xx"),
                is_admin=False,
                account_id=seeded["other_id"],
            )
        assert exc.value.status_code in {403, 409}

        with pytest.raises(LabDirectionError) as exc:
            lab_directions.update_direction(
                session,
                direction.id,
                LabDirectionPatch(owner_account_id=seeded["owner_id"]),
                is_admin=False,
                account_id=seeded["member_id"],
            )
        assert exc.value.status_code == 403


def test_reupload_and_readd_after_soft_delete(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    payload = b"%PDF-1.4 soft delete retry"
    with lab_db() as session:
        direction = _create_direction(session, seeded)
        first, duplicate = lab_materials.create_upload(
            session,
            direction,
            seeded["member_id"],
            filename="paper.pdf",
            content_type="application/pdf",
            data=payload,
        )
        session.commit()
        assert duplicate is False
        lab_materials.soft_delete_material(
            session, first, direction, seeded["member_id"], is_admin=False
        )
        session.commit()

        second, duplicate = lab_materials.create_upload(
            session,
            direction,
            seeded["member_id"],
            filename="paper.pdf",
            content_type="application/pdf",
            data=payload,
        )
        session.commit()
        assert duplicate is False
        assert second.id != first.id
        assert lab_materials.read_file_bytes(session, second) == payload

        manual_first, _ = _manual(session, direction, seeded["member_id"], doi="10.1000/retry")
        session.commit()
        lab_materials.soft_delete_material(
            session, manual_first, direction, seeded["member_id"], is_admin=False
        )
        session.commit()
        manual_second, duplicate = _manual(
            session, direction, seeded["member_id"], doi="10.1000/retry"
        )
        session.commit()
        assert duplicate is False
        assert manual_second.id != manual_first.id


def test_owner_can_edit_active_direction(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    with lab_db() as session:
        direction = _create_direction(session, seeded)
        updated = lab_directions.update_direction(
            session,
            direction.id,
            LabDirectionPatch(description="负责人更新后的方向简介，长度满足最小要求。"),
            is_admin=False,
            account_id=seeded["owner_id"],
        )
        session.commit()
        assert updated.description.startswith("负责人更新")
        with pytest.raises(LabDirectionError) as exc:
            lab_directions.update_direction(
                session,
                direction.id,
                LabDirectionPatch(description="非负责人尝试修改方向简介时，应该被拒绝并返回 403。"),
                is_admin=False,
                account_id=seeded["other_id"],
            )
        assert exc.value.status_code == 403


def test_ai_does_not_overwrite_manual_summary_or_tags(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    with lab_db() as session:
        direction = _create_direction(session, seeded)
        material, _ = lab_materials.create_manual(
            session,
            direction,
            seeded["member_id"],
            LabMaterialCreate(
                source_kind="manual",
                title="Manual summary paper",
                summary_zh="人工摘要",
                tags=["人工标签", "人工标签2"],
            ),
        )
        session.commit()
        lab_materials.apply_ai_result(
            session,
            material,
            "AI 摘要",
            ["AI标签", "AI标签2", "AI标签3"],
            title=None,
            authors=[],
            year=None,
            doi=None,
        )
        session.commit()
        assert material.summary_zh == "人工摘要"
        assert material.tags == ["人工标签", "人工标签2"]


def test_member_detail_omits_admin_events(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    with lab_db() as session:
        direction = _create_direction(session, seeded)
        detail = lab_directions.detail(
            session, direction, viewer_account_id=seeded["member_id"], include_events=False
        )
        assert "events" not in detail
        admin_detail = lab_directions.detail(session, direction, is_admin=True)
        assert "events" in admin_detail


def test_expire_stale_processing_and_ai(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    with lab_db() as session:
        direction = _create_direction(session, seeded)
        processing, _ = lab_materials.create_upload(
            session,
            direction,
            seeded["member_id"],
            filename="stale.pdf",
            content_type="application/pdf",
            data=b"%PDF-1.4 stale processing",
        )
        processing.processing_status = "extracting"
        processing.updated_at = datetime.now(UTC) - timedelta(
            seconds=settings.lab_processing_timeout_seconds + 30
        )
        session.commit()

        result = lab_materials.expire_stale_materials(session)
        session.commit()
        assert result["processing"] == 1
        assert processing.processing_status == "failed"
        assert processing.error_message == "处理超时，请重试"

        ai_material, _ = _manual(session, direction, seeded["member_id"], doi="10.1000/stale-ai")
        ai_material.ai_status = "running"
        ai_material.updated_at = datetime.now(UTC) - timedelta(
            seconds=settings.lab_processing_timeout_seconds + 30
        )
        session.commit()

        result = lab_materials.expire_stale_materials(session)
        session.commit()
        assert result["ai"] == 1
        assert ai_material.ai_status == "failed"
        assert ai_material.error_message == "AI 摘要超时，请重试"


def test_upload_user_kind_and_url_auto_kind(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    with lab_db() as session:
        direction = _create_direction(session, seeded)
        uploaded, duplicate = lab_materials.create_upload(
            session,
            direction,
            seeded["member_id"],
            filename="industry-report.pdf",
            content_type="application/pdf",
            data=b"%PDF-1.4 report",
            kind="report",
        )
        session.commit()
        assert duplicate is False
        assert uploaded.kind == "report"
        assert uploaded.extracted_payload["kind_source"] == "user"

        auto_url, duplicate = lab_materials.create_url(
            session,
            direction,
            seeded["member_id"],
            url="https://93.184.216.34/news/story",
        )
        session.commit()
        assert duplicate is False
        assert auto_url.kind == "news"
        assert auto_url.extracted_payload["kind_source"] == "auto"


def test_auto_kind_and_ai_precedence(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    with lab_db() as session:
        direction = _create_direction(session, seeded)
        auto_blog, _ = lab_materials.create_manual(
            session,
            direction,
            seeded["member_id"],
            LabMaterialCreate(
                source_kind="manual",
                title="Embodied AI blog notes",
                url="https://medium.com/@alice/embodied-ai",
            ),
        )
        auto_report, _ = lab_materials.create_manual(
            session,
            direction,
            seeded["member_id"],
            LabMaterialCreate(
                source_kind="manual",
                title="行业报告：具身智能",
            ),
        )
        user_news, _ = lab_materials.create_manual(
            session,
            direction,
            seeded["member_id"],
            LabMaterialCreate(
                source_kind="manual",
                title="User selected news",
                kind="news",
                doi="10.1000/user-kind",
            ),
        )
        weak_other, _ = lab_materials.create_manual(
            session,
            direction,
            seeded["member_id"],
            LabMaterialCreate(
                source_kind="manual",
                title="课题组内部讨论纪要",
            ),
        )
        session.commit()
        assert auto_blog.kind == "blog"
        assert auto_blog.extracted_payload["kind_source"] == "auto"
        assert auto_report.kind == "report"
        assert user_news.kind == "news"
        assert user_news.extracted_payload["kind_source"] == "user"
        assert weak_other.kind == "other"

        lab_materials.apply_ai_result(
            session,
            auto_blog,
            "AI 摘要",
            ["a", "b", "c"],
            kind="news",
            title=None,
            authors=[],
            year=None,
            doi=None,
        )
        lab_materials.apply_ai_result(
            session,
            weak_other,
            "AI 摘要",
            ["a", "b", "c"],
            kind="blog",
            title=None,
            authors=[],
            year=None,
            doi=None,
        )
        lab_materials.apply_ai_result(
            session,
            user_news,
            "AI 摘要",
            ["a", "b", "c"],
            kind="paper",
            title=None,
            authors=[],
            year=None,
            doi=None,
        )
        session.commit()
        # Priority is user > structural rule > AI: a domain rule already saying
        # "blog" must not be relabelled just because the model disagreed.
        assert auto_blog.kind == "blog"
        assert auto_blog.extracted_payload["kind_source"] == "auto"
        assert weak_other.kind == "blog"
        assert weak_other.extracted_payload["kind_source"] == "ai"
        assert user_news.kind == "news"
        assert user_news.extracted_payload["kind_source"] == "user"

        lab_materials.update_material(
            session,
            auto_blog,
            direction,
            seeded["member_id"],
            LabMaterialPatch(kind="report"),
            is_admin=False,
        )
        session.commit()
        assert auto_blog.kind == "report"
        assert auto_blog.extracted_payload["kind_source"] == "user"

        lab_materials.apply_ai_result(
            session,
            auto_blog,
            "AI 摘要",
            ["a", "b", "c"],
            kind="paper",
            title=None,
            authors=[],
            year=None,
            doi=None,
        )
        session.commit()
        assert auto_blog.kind == "report"


def test_url_markdown_ingestion_with_firecrawl(
    lab_db: sessionmaker[Session],
    settings: Settings,
    seeded: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = FetchedPage(
        url="https://93.184.216.34/news/story",
        final_url="https://example.org/story",
        provider="firecrawl",
        kind="markdown",
        body=None,
        text="# Firecrawl Title\n\n" + ("Body text " * 100),
        title="Firecrawl Title",
        description="A Firecrawl description",
        author="Alice",
        published="2026-05-01",
        metadata={"citation_doi": "10.1000/firecrawl"},
        status_code=200,
        fallback_reason="direct_http_error",
        body_chars=1200,
        duration_ms=900,
    )
    monkeypatch.setattr(lab_ingestion, "fetch_page", lambda *a, **k: page)
    with lab_db() as session:
        direction = _create_direction(session, seeded)
        material, _ = lab_materials.create_url(
            session,
            direction,
            seeded["member_id"],
            url="https://93.184.216.34/news/story",
        )
        session.commit()
        lab_ingestion.fetch_url(session, material)
        session.commit()
        assert material.processing_status == "ready"
        assert material.title == "Firecrawl Title"
        assert material.doi == "10.1000/firecrawl"
        assert "Body text" in (material.excerpt or "")
        assert material.extracted_payload["fetch_provider"] == "firecrawl"
        assert material.extracted_payload["parser"] == "firecrawl-markdown"
        assert material.extracted_payload["fetch_fallback"] == "direct_http_error"


def test_url_fetch_failure_marks_material_failed(
    lab_db: sessionmaker[Session],
    settings: Settings,
    seeded: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: object, **kwargs: object) -> FetchedPage:
        raise FetchError("provider_unavailable", "Firecrawl 服务不可达")

    monkeypatch.setattr(lab_ingestion, "fetch_page", fail)
    with lab_db() as session:
        direction = _create_direction(session, seeded)
        material, _ = lab_materials.create_url(
            session,
            direction,
            seeded["member_id"],
            url="https://93.184.216.34/news/story",
        )
        session.commit()
        lab_ingestion.fetch_url(session, material)
        session.commit()
        assert material.processing_status == "failed"
        assert material.error_message == "Firecrawl 服务不可达"


def test_pending_limit_and_list_metadata(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    with lab_db() as session:
        _create_direction(session, seeded, name="event camera object detection")
        lab_directions.submit_member(
            session,
            seeded["member_id"],
            LabDirectionSubmit(
                name="event camera object detection v2",
                description="与已有方向高度相似，用于验证审批页的相似方向提示。",
            ),
        )
        for index in range(4):
            lab_directions.submit_member(
                session,
                seeded["member_id"],
                LabDirectionSubmit(
                    name=f"pending direction {index}",
                    description="用于验证成员待审批数量上限与列表元数据的描述文本。",
                ),
            )
        session.commit()
        with pytest.raises(LabDirectionError) as exc:
            lab_directions.submit_member(
                session,
                seeded["member_id"],
                LabDirectionSubmit(
                    name="pending direction overflow",
                    description="超过待审批数量上限时应该被拒绝，并给出明确错误。",
                ),
            )
        assert exc.value.code == "pending_limit"

        listing = lab_directions.list_admin(session, status="pending")
        target = next(
            item for item in listing["items"] if item["name"] == "event camera object detection v2"
        )
        assert target["creator"]["account_id"] == seeded["member_id"]
        assert target["similar"]


def test_arxiv_and_doi_links_share_strong_dedupe_keys(
    lab_db: sessionmaker[Session], settings: Settings, seeded: dict[str, int]
) -> None:
    """An arXiv/DOI link must collide with the same paper's PDF, not sit beside it."""
    with lab_db() as session:
        direction = _create_direction(session, seeded)
        pdf, _ = lab_materials.create_upload(
            session,
            direction,
            seeded["member_id"],
            filename="attention.pdf",
            content_type="application/pdf",
            data=b"%PDF-1.4 arxiv paper",
        )
        pdf.arxiv_id = "1706.03762"
        lab_materials.promote_dedupe_key(session, pdf, lab_materials.arxiv_key("1706.03762"))
        session.commit()

        duplicate_link, is_duplicate = lab_materials.create_url(
            session, direction, seeded["member_id"], url="https://arxiv.org/abs/1706.03762"
        )
        assert is_duplicate is True
        assert duplicate_link.id == pdf.id

        fresh_link, created = lab_materials.create_url(
            session, direction, seeded["member_id"], url="https://arxiv.org/pdf/2005.14165.pdf"
        )
        assert created is False
        assert fresh_link.arxiv_id == "2005.14165"
        assert fresh_link.dedupe_key == "arxiv:2005.14165"

        doi_link, _ = lab_materials.create_url(
            session, direction, seeded["member_id"], url="https://doi.org/10.1000/xyz"
        )
        assert doi_link.doi == "10.1000/xyz"
        assert doi_link.dedupe_key == "doi:10.1000/xyz"
        session.commit()


def test_html_ingestion_fills_arxiv_identity(
    lab_db: sessionmaker[Session],
    settings: Settings,
    seeded: dict[str, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = FetchedPage(
        url="https://proceedings.mlr.press/v202/song24a.html",
        final_url="https://proceedings.mlr.press/v202/song24a.html",
        provider="direct",
        kind="html",
        body=(
            b'<html><head><meta name="citation_arxiv_id" content="2303.08774">'
            b'<meta name="citation_title" content="A Learned Optimizer"></head>'
            b"<body><p>A Learned Optimizer abstract body</p></body></html>"
        ),
        text="A Learned Optimizer abstract body",
        title="",
        description="",
        author="",
        published="",
        metadata={},
        status_code=200,
        fallback_reason=None,
        body_chars=200,
        duration_ms=120,
    )
    monkeypatch.setattr(lab_ingestion, "fetch_page", lambda *a, **k: page)
    with lab_db() as session:
        direction = _create_direction(session, seeded)
        material, _ = lab_materials.create_url(
            session,
            direction,
            seeded["member_id"],
            url="https://proceedings.mlr.press/v202/song24a.html",
        )
        session.commit()
        lab_ingestion.fetch_url(session, material)
        session.commit()
        assert material.processing_status == "ready"
        assert material.arxiv_id == "2303.08774"
        assert material.dedupe_key == "arxiv:2303.08774"
