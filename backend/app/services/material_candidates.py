"""Explicit material submissions, origin validity and direction-scoped recommendation."""

import hashlib
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.core.config import Settings
from app.db.models import (
    JobPaper,
    JobRun,
    MemberAccount,
    MemberProfile,
    NewsFeed,
    NewsItem,
    NewsPushLog,
    Paper,
)
from app.db.models_lab_directions import LabDirection, LabDirectionMaterial
from app.db.models_libraries import LabDirectionMembership
from app.db.models_research_updates import MaterialRecommendationCandidate as Candidate
from app.services.jobs import create_job
from app.services.paper_documents import FullDocument

MATERIAL_FEED = "lab_material"


def material_hash(material: LabDirectionMaterial) -> str:
    values = {
        key: getattr(material, key)
        for key in (
            "kind",
            "title",
            "authors",
            "year",
            "doi",
            "arxiv_id",
            "url",
            "abstract",
            "excerpt",
            "summary_zh",
            "file_id",
            "processing_status",
            "removed_at",
        )
    }
    return hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()


def live_origin(session: Session, origin: Candidate) -> LabDirectionMaterial | None:
    material = session.get(LabDirectionMaterial, origin.material_id, populate_existing=True)
    direction = session.get(LabDirection, origin.direction_id, populate_existing=True)
    if (
        material is None
        or material.removed_at is not None
        or material.direction_id != origin.direction_id
        or direction is None
        or direction.status != "active"
        or origin.status != "ready"
        or material_hash(material) != origin.content_hash
    ):
        return None
    return material


def direction_recipient(session: Session, direction_id: int, profile: MemberProfile) -> bool:
    account = session.scalar(
        select(MemberAccount).where(
            MemberAccount.open_id == profile.open_id, MemberAccount.enabled.is_(True)
        )
    )
    direction = session.get(LabDirection, direction_id)
    if account is None or direction is None or direction.status != "active" or not profile.enabled:
        return False
    if direction.owner_account_id == account.id:
        return True
    return (
        session.scalar(
            select(LabDirectionMembership.id).where(
                LabDirectionMembership.direction_id == direction_id,
                LabDirectionMembership.account_id == account.id,
                LabDirectionMembership.active.is_(True),
            )
        )
        is not None
    )


def origin_readable(session: Session, origin: Candidate, account_id: int) -> bool:
    from app.services.lab_directions import LabDirectionError, load_for_member

    material = session.get(LabDirectionMaterial, origin.material_id)
    if material is None or material.removed_at is not None:
        return False
    try:
        load_for_member(session, account_id, origin.direction_id)
    except LabDirectionError:
        return False
    return True


def paper_readable(session: Session, paper: Paper, account_id: int | None) -> bool:
    if account_id is None or not (paper.raw or {}).get("manual_only"):
        return True
    return any(
        origin_readable(session, origin, account_id)
        for origin in session.scalars(select(Candidate).where(Candidate.paper_id == paper.id))
    )


def readable_papers_filter(account_id: int) -> ColumnElement[bool]:
    accessible = (
        select(Candidate.id)
        .join(LabDirectionMaterial, LabDirectionMaterial.id == Candidate.material_id)
        .join(LabDirection, LabDirection.id == Candidate.direction_id)
        .where(
            Candidate.paper_id == Paper.id,
            LabDirectionMaterial.removed_at.is_(None),
            or_(
                LabDirection.status == "active",
                LabDirection.owner_account_id == account_id,
                LabDirection.created_by_account_id == account_id,
            ),
        )
        .exists()
    )
    return or_(Paper.raw["manual_only"].astext.is_distinct_from("true"), accessible)


def paper_candidate_allowed(
    session: Session, paper: Paper, profile: MemberProfile, settings: Settings
) -> bool:
    if not (paper.raw or {}).get("manual_only"):
        return True
    if not settings.material_candidates_enabled:
        return False
    return any(
        live_origin(session, origin) is not None
        and direction_recipient(session, origin.direction_id, profile)
        for origin in session.scalars(select(Candidate).where(Candidate.paper_id == paper.id))
    )


def news_candidate_allowed(
    session: Session, item: NewsItem, profile: MemberProfile, settings: Settings
) -> bool:
    origin_id = (item.raw or {}).get("material_candidate_id")
    if not origin_id:
        return True
    if not settings.material_candidates_enabled:
        return False
    return (
        any(
            live_origin(session, origin) is not None
            and direction_recipient(session, origin.direction_id, profile)
            for origin in session.scalars(
                select(Candidate).where(Candidate.news_item_id == item.id)
            )
        )
        and session.scalar(
            select(NewsPushLog.id)
            .where(
                NewsPushLog.news_item_id == item.id,
                NewsPushLog.status == "success",
                NewsPushLog.pushed_to_open_ids.contains([profile.open_id]),
            )
            .limit(1)
        )
        is None
    )


def news_readable(session: Session, item: NewsItem, account_id: int) -> bool:
    origin_id = (item.raw or {}).get("material_candidate_id")
    if not origin_id:
        return True
    return any(
        origin_readable(session, origin, account_id)
        for origin in session.scalars(select(Candidate).where(Candidate.news_item_id == item.id))
    )


def readable_news_ids(
    session: Session, items: Sequence[NewsItem], account_id: int
) -> set[int]:
    readable: set[int] = set()
    material_item_ids: list[int] = []
    for item in items:
        if (item.raw or {}).get("material_candidate_id"):
            material_item_ids.append(item.id)
        else:
            readable.add(item.id)
    if not material_item_ids:
        return readable
    accessible_ids = session.scalars(
        select(Candidate.news_item_id)
        .join(LabDirectionMaterial, LabDirectionMaterial.id == Candidate.material_id)
        .join(LabDirection, LabDirection.id == Candidate.direction_id)
        .where(
            Candidate.news_item_id.in_(set(material_item_ids)),
            LabDirectionMaterial.removed_at.is_(None),
            or_(
                LabDirection.status == "active",
                LabDirection.owner_account_id == account_id,
                LabDirection.created_by_account_id == account_id,
            ),
        )
        .distinct()
    )
    readable.update(item_id for item_id in accessible_ids if item_id is not None)
    return readable


def _valid_review_origins(session: Session, usage: dict[str, Any]) -> list[Candidate]:
    records = usage.get("material_sources") or [
        {
            "id": usage.get("material_candidate_id"),
            "content_hash": usage.get("material_content_hash"),
        }
    ]
    result = []
    for record in records:
        if not isinstance(record, dict):
            continue
        origin = session.get(Candidate, str(record.get("id")), populate_existing=True)
        if (
            origin
            and origin.content_hash == record.get("content_hash")
            and live_origin(session, origin)
        ):
            result.append(origin)
    return result


def review_source_live(session: Session, usage: dict[str, Any]) -> bool:
    if usage.get("public_source_verified") or not (
        usage.get("material_candidate_id") or usage.get("material_sources")
    ):
        return True
    return bool(_valid_review_origins(session, usage))


def review_source_visible(session: Session, usage: dict[str, Any], account_id: int | None) -> bool:
    if not review_source_live(session, usage):
        return False
    if (
        account_id is None
        or usage.get("public_source_verified")
        or not (usage.get("material_candidate_id") or usage.get("material_sources"))
    ):
        return True
    return any(
        origin_readable(session, origin, account_id)
        for origin in _valid_review_origins(session, usage)
    )


def material_fulltext(session: Session, paper: Paper, settings: Settings) -> FullDocument:
    from pypdf.errors import PdfReadError

    from app.services.lab_materials import read_file_bytes
    from app.services.paper_documents import (
        FulltextUnavailable,
        parse_document,
        validate_document_identity,
    )

    for origin in session.scalars(select(Candidate).where(Candidate.paper_id == paper.id)):
        material = live_origin(session, origin)
        if material is None or material.file_id is None:
            continue
        body = read_file_bytes(session, material, settings)
        if len(body) > settings.topic_knowledge_max_file_mb * 1024 * 1024:
            raise FulltextUnavailable("document_too_large", "资料全文超过评审大小上限")
        url = (
            settings.admin_frontend_url.rstrip("/")
            + f"/portal/lab-directions/{material.direction_id}"
        )
        try:
            document = parse_document(body, "application/pdf", url, settings)
        except FulltextUnavailable:
            raise
        except (PdfReadError, RecursionError, ValueError, OSError) as exc:
            raise FulltextUnavailable(
                "invalid_pdf", f"资料 PDF 解析失败（{type(exc).__name__}）"
            ) from exc
        validate_document_identity(document, paper)
        document.coverage.update(
            material_candidate_id=origin.id, material_content_hash=origin.content_hash
        )
        return document
    raise FulltextUnavailable("no_material_fulltext", "尚无可核实的资料全文")


def candidate_payload(session: Session, material: LabDirectionMaterial) -> dict[str, Any]:
    origin = session.scalar(select(Candidate).where(Candidate.material_id == material.id))
    if origin is None:
        return {"status": "not_submitted", "generation": 0}
    state = origin.status
    if state == "ready" and origin.paper_id is None and origin.news_item_id is None:
        state = "stale"
    if state != "withdrawn" and material_hash(material) != origin.content_hash:
        state = "stale"
    direction = session.get(LabDirection, material.direction_id)
    if state == "ready" and (direction is None or direction.status != "active"):
        state = "scope_paused"
    return {
        "id": origin.id,
        "status": state,
        "generation": origin.generation,
        "kind": origin.kind,
        "error": origin.error,
        "paper_id": origin.paper_id,
        "news_item_id": origin.news_item_id,
        "submitted_at": jsonable_encoder(origin.submitted_at),
        "job_id": origin.job_id,
    }


def submit_candidate(
    session: Session,
    settings: Settings,
    direction_id: int,
    material_id: int,
    account_id: int,
    request_key: str,
    *,
    admin: bool = False,
    withdraw: bool = False,
    expected_generation: int = 0,
    expected_material_updated_at: datetime | None = None,
    admin_user_id: int | None = None,
) -> Candidate:
    from app.services.lab_directions import add_event, load_for_member
    from app.services.lab_materials import can_manage_material, load_material

    if not settings.material_candidates_enabled:
        raise HTTPException(403, "人工推荐候选功能尚未启用")
    direction = (
        session.get(LabDirection, direction_id)
        if admin
        else load_for_member(session, account_id, direction_id)
    )
    if direction is None:
        raise HTTPException(404, "方向不存在")
    material = load_material(session, direction_id, material_id)
    if not can_manage_material(material, direction, account_id, is_admin=admin):
        raise HTTPException(403, "需要资料贡献人、方向负责人或管理员操作")
    if direction.status != "active" or material.kind not in {"paper", "blog", "news"}:
        raise HTTPException(409, "请选择进行中方向的论文、博客或资讯")
    session.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended(f"material-candidate:{material_id}", 0)
            )
        )
    )
    origin = session.scalar(
        select(Candidate)
        .where(Candidate.material_id == material_id)
        .execution_options(populate_existing=True)
    )
    session.refresh(material, with_for_update=True)
    if not withdraw and expected_material_updated_at != material.updated_at:
        raise HTTPException(409, "资料已更新，请刷新资料后重新提交")
    digest = material_hash(material)
    if origin is not None and origin.request_key == request_key:
        if origin.content_hash != digest or (origin.status == "withdrawn") != withdraw:
            raise HTTPException(409, "重复请求的资料或操作已变化")
        return origin
    if expected_generation != (origin.generation if origin else 0):
        raise HTTPException(409, "候选版本已更新，请刷新后重试")
    now = datetime.now(UTC)
    if origin is None:
        origin = Candidate(material_id=material_id, direction_id=direction_id, generation=0)
        session.add(origin)
    origin.generation += 1
    origin.content_hash = digest
    origin.kind = material.kind
    origin.request_key = request_key
    origin.submitted_by = account_id or None
    origin.submitted_at = now
    origin.updated_at = now
    origin.status = "withdrawn" if withdraw else "pending"
    origin.error = None
    session.flush()
    if not withdraw:
        job = create_job(
            session,
            "material_candidate",
            parameters={
                "candidate_id": origin.id,
                "generation": origin.generation,
            },
        )
        origin.job_id = job.id
    add_event(
        session,
        direction_id,
        "candidate_withdrawn" if withdraw else "candidate_submitted",
        actor_kind="admin" if admin else "member",
        actor_account_id=account_id or None,
        actor_admin_id=admin_user_id,
        material_id=material_id,
        payload={"candidate_id": origin.id, "generation": origin.generation},
    )
    session.flush()
    return origin


def _resolve_material_paper(
    session: Session, material: LabDirectionMaterial, settings: Settings
) -> Paper:
    from app.services.arxiv_service import ArxivService
    from app.services.paper_ingestion import persist_candidate
    from app.services.sources.base import from_arxiv_paper
    from app.services.sources.crossref import CrossrefSource

    if material.paper_id:
        existing = session.get(Paper, material.paper_id)
        if existing is not None:
            return existing
    candidate = None
    if material.arxiv_id:
        result = ArxivService(user_agent=settings.arxiv_user_agent).lookup(material.arxiv_id)
        candidate = from_arxiv_paper(result) if result else None
    elif material.doi:
        candidate = CrossrefSource(settings.crossref_mailto).lookup(material.doi)
    if candidate is None:
        raise ValueError("请补充可核实的 DOI、arXiv 标识或关联论文后重试")
    if candidate.published_at is None:
        raise ValueError("来源缺少可核实的发表时间，请补充关联论文后重试")
    paper = persist_candidate(session, candidate, manual_origin=True)
    material.paper_id = paper.id
    return paper


def _create_material_news(
    session: Session, origin: Candidate, material: LabDirectionMaterial, settings: Settings
) -> NewsItem:
    body = material.excerpt or material.abstract or material.summary_zh or ""
    if not body.strip():
        raise ValueError("请补充可供摘要和相关性判断的正文后重试")
    homepage = settings.admin_frontend_url.rstrip("/") + "/portal/lab-directions"
    session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended("managed-material-feed", 0)))
    )
    feed = session.scalar(select(NewsFeed).where(NewsFeed.source_kind == MATERIAL_FEED))
    if feed is None:
        feed = NewsFeed(
            name="方向人工供稿",
            url=homepage,
            homepage=homepage,
            source_kind=MATERIAL_FEED,
            visibility="group",
            enabled=True,
        )
        session.add(feed)
        session.flush()
    identity = hashlib.sha256(
        json.dumps([material.title, body, material.url, material.year], ensure_ascii=False).encode()
    ).hexdigest()
    item = session.scalar(
        select(NewsItem).where(
            NewsItem.feed_id == feed.id, NewsItem.external_id == "material:" + identity
        )
    )
    original = material.url
    url = original or homepage
    raw = {
        "material_candidate_id": origin.id,
        "material_id": material.id,
        "direction_id": material.direction_id,
        "submitted_at": origin.submitted_at.isoformat(),
        "original_year": material.year,
        "provider": MATERIAL_FEED,
        "provider_item_id": identity,
    }
    if item is None:
        item = NewsItem(
            feed_id=feed.id,
            external_id="material:" + identity,
            title=material.title,
            summary=body,
            summary_zh="",
            url=url,
            original_url=original,
            author=", ".join(material.authors or []),
            published_at=origin.submitted_at,
            content_hash=origin.content_hash,
            hot_processed_hash=origin.content_hash,
            raw=raw,
        )
        session.add(item)
    else:
        item.published_at = max(item.published_at, origin.submitted_at)
        item.hot_processed_hash, item.event_fact_id = origin.content_hash, None
    session.flush()
    return item


def process_candidate(session: Session, settings: Settings, job: JobRun) -> dict[str, Any]:
    origin = session.get(Candidate, str(job.parameters["candidate_id"]))
    generation = int(str(job.parameters["generation"]))
    if origin is None or origin.generation != generation or origin.status == "withdrawn":
        return {"status": "superseded"}
    if origin.status == "ready":
        if origin.paper_id:
            create_analysis_jobs(session, settings, origin)
        return {"status": "ready"}
    origin.status, origin.updated_at = "processing", datetime.now(UTC)
    session.commit()
    material = session.get(LabDirectionMaterial, origin.material_id)
    direction = session.get(LabDirection, origin.direction_id)
    if (
        material is None
        or material.removed_at is not None
        or direction is None
        or direction.status != "active"
        or material_hash(material) != origin.content_hash
    ):
        origin.status, origin.error = "stale", "原资料或方向已变化，请重新提交"
        session.commit()
        return {"status": "stale"}
    if material.processing_status != "ready":
        raise ValueError("资料正文尚未解析就绪，请补齐资料后重试")
    digest = origin.content_hash
    if material.kind == "paper":
        paper = _resolve_material_paper(session, material, settings)
        target_id, lane = paper.id, "paper"
    else:
        item = _create_material_news(session, origin, material, settings)
        target_id, lane = item.id, "news"
    # Lock again after source I/O so a simultaneous withdrawal wins.
    session.refresh(origin, with_for_update=True)
    session.refresh(material)
    if (
        origin.generation != generation
        or origin.status == "withdrawn"
        or material_hash(material) != digest
    ):
        session.rollback()
        return {"status": "superseded"}
    if lane == "paper":
        origin.paper_id = target_id
        origin.news_item_id = None
    else:
        origin.news_item_id = target_id
        origin.paper_id = None
    origin.status, origin.updated_at, origin.error = "ready", datetime.now(UTC), None
    session.commit()
    if lane == "paper":
        create_analysis_jobs(session, settings, origin)
    return {"status": "ready", "paper_id" if lane == "paper" else "news_item_id": target_id}


def analysis_job_allowed(session: Session, job: JobRun) -> bool:
    from app.db.models import FeishuChat, MemberChatSubscription

    origin = session.get(Candidate, str(job.parameters["candidate_id"]), populate_existing=True)
    profile = session.get(
        MemberProfile, int(str(job.parameters["member_profile_id"])), populate_existing=True
    )
    return bool(
        origin
        and profile
        and origin.generation == job.parameters["generation"]
        and live_origin(session, origin) is not None
        and direction_recipient(session, origin.direction_id, profile)
        and session.scalar(
            select(MemberChatSubscription.id)
            .join(FeishuChat, FeishuChat.chat_id == MemberChatSubscription.chat_id)
            .where(
                MemberChatSubscription.member_profile_id == profile.id,
                MemberChatSubscription.chat_id == job.chat_id,
                MemberChatSubscription.enabled.is_(True),
                FeishuChat.enabled.is_(True),
            )
        )
        is not None
    )


def create_analysis_jobs(session: Session, settings: Settings, origin: Candidate) -> None:
    from app.db.models import FeishuChat, MemberChatSubscription
    from app.services.recommendations import initialize_digest_runs

    if live_origin(session, origin) is None or origin.paper_id is None:
        return
    rows = session.execute(
        select(MemberProfile, MemberChatSubscription.chat_id)
        .join(MemberChatSubscription, MemberChatSubscription.member_profile_id == MemberProfile.id)
        .join(FeishuChat, FeishuChat.chat_id == MemberChatSubscription.chat_id)
        .where(
            MemberProfile.enabled.is_(True),
            MemberChatSubscription.enabled.is_(True),
            FeishuChat.enabled.is_(True),
        )
    ).all()
    for profile, chat_id in rows:
        if not direction_recipient(session, origin.direction_id, profile):
            continue
        key = f"material-analysis:{origin.id}:{origin.generation}:{chat_id}:{profile.id}"
        session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
        if session.scalar(select(JobRun.id).where(JobRun.dedupe_key == key)):
            session.commit()
            continue
        job = create_job(
            session,
            "material_paper_analysis",
            chat_id,
            parameters={
                "candidate_id": origin.id,
                "generation": origin.generation,
                "member_profile_id": profile.id,
                "paper_id": origin.paper_id,
            },
            dedupe_key=key,
        )
        session.add(JobPaper(job_id=job.id, paper_id=origin.paper_id))
        initialize_digest_runs(session, job, [profile], datetime.now(UTC).date(), settings)
        session.commit()
