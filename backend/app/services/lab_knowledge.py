"""Generate, validate and publish material-backed direction knowledge."""

import hashlib
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import MemberAccount, Paper
from app.db.models_lab_directions import LabDirection, LabDirectionMaterial
from app.db.models_lab_knowledge import LabKnowledgeEntry, LabKnowledgeVersion
from app.services.lab_directions import LabDirectionError, load_direction, load_for_member
from app.services.lab_materials import resolve_material_file
from app.services.material_candidates import material_hash
from app.services.paper_reviews import current_review
from app.services.safe_http import safe_article_url
from app.services.topic_knowledge import pdf_content

logger = logging.getLogger(__name__)
LEASE = timedelta(minutes=15)
MAX_ATTEMPTS = 3


class KnowledgeRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    question: str = Field(min_length=3, max_length=400)
    material_ids: list[int] = Field(min_length=2, max_length=8)
    request_key: str = Field(min_length=8, max_length=80)

    @field_validator("material_ids")
    @classmethod
    def distinct_sources(cls, value: list[int]) -> list[int]:
        if len(set(value)) != len(value) or min(value) < 1:
            raise ValueError("请选择不同的资料")
        return sorted(value)


class Claim(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    text: str = Field(min_length=1, max_length=1500)
    evidence_ids: list[str] = Field(min_length=1, max_length=8)


class KnowledgeContent(BaseModel):
    conclusions: list[Claim] = Field(default_factory=list, max_length=12)
    conditions: list[Claim] = Field(default_factory=list, max_length=12)
    disagreements: list[Claim] = Field(default_factory=list, max_length=12)
    open_questions: list[str] = Field(default_factory=list, max_length=12)

    @field_validator("open_questions")
    @classmethod
    def valid_questions(cls, value: list[str]) -> list[str]:
        value = [question.strip() for question in value]
        if any(not question or len(question) > 1000 for question in value):
            raise ValueError("待验证问题长度无效")
        return value


def access(
    session: Session, direction_id: int, account_id: int | None, *, write: bool = False
) -> tuple[LabDirection, bool]:
    settings = get_settings()
    if (
        not settings.lab_directions_enabled
        or not settings.lab_knowledge_enabled
        or (
            settings.lab_knowledge_direction_ids
            and direction_id not in settings.lab_knowledge_direction_ids
        )
    ):
        raise LabDirectionError("feature_disabled", "该方向暂未开放知识凝练", 404)
    direction = (
        load_direction(session, direction_id, for_update=write)
        if account_id is None or write
        else load_for_member(session, account_id, direction_id)
    )
    owner = account_id is not None and direction.owner_account_id == account_id
    if write and (not owner or direction.status != "active"):
        raise LabDirectionError("forbidden", "仅进行中方向的当前负责人可编辑和发布", 403)
    return direction, owner or account_id is None


def entry_for(
    session: Session, direction_id: int, entry_id: str, *, lock: bool = False
) -> LabKnowledgeEntry:
    query = select(LabKnowledgeEntry).where(
        LabKnowledgeEntry.id == entry_id, LabKnowledgeEntry.direction_id == direction_id
    )
    entry = session.scalar(query.with_for_update() if lock else query)
    if entry is None:
        raise LabDirectionError("not_found", "知识条目不存在", 404)
    return entry


def versions_for(
    session: Session, entry: LabKnowledgeEntry, *, drafts: bool = True
) -> list[LabKnowledgeVersion]:
    query = select(LabKnowledgeVersion).where(LabKnowledgeVersion.entry_id == entry.id)
    if not drafts:
        query = query.where(LabKnowledgeVersion.status == "published")
    return list(session.scalars(query.order_by(LabKnowledgeVersion.number.desc())))


def _sources(
    session: Session, direction_id: int, material_ids: list[int], *, lock: bool = False
) -> tuple[list[dict[str, Any]], list[LabDirectionMaterial]]:
    query = (
        select(LabDirectionMaterial)
        .where(
            LabDirectionMaterial.direction_id == direction_id,
            LabDirectionMaterial.id.in_(material_ids),
            LabDirectionMaterial.removed_at.is_(None),
            LabDirectionMaterial.processing_status == "ready",
        )
        .order_by(LabDirectionMaterial.id)
        .execution_options(populate_existing=True)
    )
    rows = list(session.scalars(query.with_for_update() if lock else query))
    if len(rows) != len(material_ids):
        raise LabDirectionError("source_unavailable", "部分资料已移除、未就绪或不属于该方向", 409)
    snapshots: list[dict[str, Any]] = []
    for material in rows:
        file_hash = None
        if material.file_id is not None:
            file, _ = resolve_material_file(session, material, get_settings())
            if file.direction_id != direction_id or file.material_id != material.id:
                raise LabDirectionError("source_unavailable", "资料文件归属已变更", 409)
            file_hash = file.sha256
        review = None
        if material.source_kind == "library" and material.paper_id:
            paper = session.get(Paper, material.paper_id, populate_existing=True)
            review = current_review(session, paper, get_settings()) if paper is not None else None
            if (
                review
                and not review.usage.get("public_source_verified")
                and (
                    review.usage.get("material_sources")
                    or review.usage.get("material_candidate_id")
                )
            ):
                review = None
        has_text = material.source_kind in {"url", "manual"} and (material.excerpt or "").strip()
        if not material.file_id and not has_text and review is None:
            raise LabDirectionError(
                "missing_evidence", f"「{material.title[:100]}」需要可读的 PDF 或原文摘录", 422
            )
        evidence_revision = {
            "file_id": material.file_id,
            "file_hash": file_hash,
            "excerpt": material.excerpt if has_text and file_hash is None else None,
            "review_id": review.id if review and file_hash is None else None,
            "title": material.title,
            "url": material.url,
        }
        snapshots.append(
            {
                "material_id": material.id,
                "title": material.title,
                "hash": hashlib.sha256(
                    json.dumps(evidence_revision, sort_keys=True).encode()
                ).hexdigest(),
                "review_id": evidence_revision["review_id"],
                "file_hash": file_hash,
                "provenance_version": 2,
            }
        )
    return snapshots, rows


def check_sources(
    session: Session, direction_id: int, version: LabKnowledgeVersion, *, lock: bool = False
) -> list[LabDirectionMaterial]:
    material_ids = [int(str(s["material_id"])) for s in version.sources]
    sources, materials = _sources(session, direction_id, material_ids, lock=lock)
    for expected, current, material in zip(version.sources, sources, materials, strict=True):
        if "provenance_version" not in expected:
            # Older versions used the broad recommendation-material hash.
            current = {
                "material_id": material.id,
                "title": material.title,
                "hash": material_hash(material),
                "review_id": current["review_id"],
            }
        if expected != current:
            raise LabDirectionError("sources_changed", "资料已变更，请用当前资料创建新版本", 409)
    return materials


def describe(
    session: Session, direction_id: int, version: LabKnowledgeVersion, *, detail: bool = False
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": version.id,
        "number": version.number,
        "question": version.question,
        "status": version.status,
        "revision": version.revision,
        "published_at": version.published_at,
        "error": version.error,
    }
    try:
        check_sources(session, direction_id, version)
    except LabDirectionError:
        payload.update(status="stale", error="资料已变更或不可用，请用当前资料创建新版本")
        return payload
    if detail:
        evidence = version.evidence
        if version.status == "published":
            content = KnowledgeContent.model_validate(version.content)
            cited = {
                reference
                for claim in content.conclusions + content.conditions + content.disagreements
                for reference in claim.evidence_ids
            }
            evidence = [item for item in evidence if str(item["id"]) in cited]
        payload.update(
            sources=[s["material_id"] for s in version.sources],
            content=version.content,
            evidence=evidence,
        )
    return payload


def start_version(
    session: Session,
    direction: LabDirection,
    account_id: int,
    request: KnowledgeRequest,
    entry: LabKnowledgeEntry | None = None,
) -> tuple[LabKnowledgeEntry, LabKnowledgeVersion]:
    if entry is None:
        entry = session.scalar(
            select(LabKnowledgeEntry).where(
                LabKnowledgeEntry.direction_id == direction.id,
                LabKnowledgeEntry.request_key == request.request_key,
            )
        )
    versions = versions_for(session, entry) if entry else []
    for version in versions:
        if version.request_key == request.request_key:
            if (
                version.question != request.question
                or [s["material_id"] for s in version.sources] != request.material_ids
            ):
                raise LabDirectionError("request_conflict", "此提交标识已用于不同内容", 409)
            assert entry is not None
            return entry, version
    if versions and versions[0].status in {"queued", "running"}:
        previous = session.get(
            LabKnowledgeVersion, versions[0].id, with_for_update=True, populate_existing=True
        )
        assert previous is not None
        if previous.status in {"queued", "running"}:
            try:
                check_sources(session, direction.id, previous)
            except LabDirectionError:
                previous.status, previous.error = "failed", "原资料已失效，任务已结束"
                previous.lease_token, previous.lease_until = None, None
                previous.revision += 1
            else:
                raise LabDirectionError("generation_pending", "请等待当前生成任务完成", 409)
    sources, _ = _sources(session, direction.id, request.material_ids, lock=True)
    if entry is None:
        entry = LabKnowledgeEntry(
            id=str(uuid4()), direction_id=direction.id, request_key=request.request_key
        )
        session.add(entry)
        session.flush()
    version = LabKnowledgeVersion(
        id=str(uuid4()),
        entry_id=entry.id,
        number=versions[0].number + 1 if versions else 1,
        request_key=request.request_key,
        requester_id=account_id,
        question=request.question,
        sources=sources,
        status="queued",
    )
    session.add(version)
    session.commit()
    return entry, version


def validate_content(
    content: KnowledgeContent, evidence: list[dict[str, object]], *, publish: bool = False
) -> None:
    sources = {item["id"]: item["material_id"] for item in evidence}
    cited_sources = set()
    for claim in content.conclusions + content.conditions + content.disagreements:
        if any(reference not in sources for reference in claim.evidence_ids):
            raise LabDirectionError("invalid_citation", "引用必须来自本版证据", 422)
        claim_sources = {sources[reference] for reference in claim.evidence_ids}
        if claim in content.disagreements and len(claim_sources) < 2:
            raise LabDirectionError("comparison_sources", "不同结果需要引用至少两份资料", 422)
        cited_sources.update(claim_sources)
    if publish and (not content.conclusions or len(cited_sources) < 2):
        raise LabDirectionError("insufficient_evidence", "发布需要有结论且至少引用两份资料", 422)


def _segments(
    session: Session, material: LabDirectionMaterial, source: dict[str, object], question: str
) -> list[dict[str, object]]:
    from app.db.models_paper_insights import PaperDocument, PaperReview

    if material.file_id:
        file, path = resolve_material_file(session, material, get_settings())
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != (source.get("file_hash") or file.sha256):
            raise LabDirectionError("sources_changed", "PDF 已变更，请补充有效资料后重试", 409)
        _, chunks, _ = pdf_content(data)
    elif source.get("review_id"):
        review = session.get(PaperReview, str(source["review_id"]))
        document = session.get(PaperDocument, review.document_id) if review else None
        chunks = document.segments if document else []
    else:
        text = material.excerpt or ""
        chunks = [
            {"text": text[offset : offset + 1300], "locator": f"原文片段 {offset // 1100 + 1}"}
            for offset in range(0, len(text), 1100)
        ]
    terms = set(re.findall(r"[a-z0-9]{2,}|[\u4e00-\u9fff]", question.casefold()))
    ranked = sorted(
        (chunk for chunk in chunks if str(chunk.get("text") or "").strip()),
        key=lambda chunk: -sum(term in str(chunk.get("text")).casefold() for term in terms),
    )
    if not ranked:
        raise ValueError("No readable source segments")
    return [
        {
            "id": f"{material.id}:{index}",
            "material_id": material.id,
            "title": material.title,
            "locator": str(chunk.get("locator") or chunk.get("id") or "原文片段"),
            "quote": str(chunk["text"])[:1300],
            "has_file": material.file_id is not None,
            "source_url": safe_article_url(material.url or ""),
        }
        for index, chunk in enumerate(ranked[:3], 1)
    ]


def generate(session: Session, version_id: str) -> None:
    from app.services.llm_service import LlmService

    version = session.get(LabKnowledgeVersion, version_id, with_for_update=True)
    now = datetime.now(UTC)
    if version is None or version.status not in {"queued", "running"}:
        return
    if version.status == "running" and version.lease_until and version.lease_until > now:
        return
    if version.attempts >= MAX_ATTEMPTS:
        version.status, version.error = "failed", "生成多次中断，请手动重试"
        session.commit()
        return
    token = str(uuid4())
    version.status, version.lease_token, version.lease_until = "running", token, now + LEASE
    version.attempts += 1
    entry_id = version.entry_id
    session.commit()
    usage: dict[str, object] = {}

    def current_request() -> None:
        try:
            session.expire_all()
            current = session.get(LabKnowledgeVersion, version_id, populate_existing=True)
            if current is None or current.status != "running" or current.lease_token != token:
                raise ValueError("Knowledge request was superseded")
            if current.requester_id is None:
                raise ValueError("Requester account disabled")
            requester = session.get(MemberAccount, current.requester_id, populate_existing=True)
            if requester is None or not requester.enabled:
                raise ValueError("Requester account disabled")
            entry = session.get(LabKnowledgeEntry, entry_id, populate_existing=True)
            if entry is None:
                raise ValueError("Knowledge entry was removed")
            direction, owner = access(session, entry.direction_id, current.requester_id)
            if not owner or direction.status != "active":
                raise ValueError("Requester lost permission")
            check_sources(session, entry.direction_id, current)
        finally:
            session.rollback()

    try:
        entry = session.get(LabKnowledgeEntry, entry_id)
        if entry is None or version.requester_id is None:
            raise ValueError("Missing entry or requester")
        requester = session.get(MemberAccount, version.requester_id)
        if requester is None or not requester.enabled:
            raise ValueError("Requester account disabled")
        direction_id = entry.direction_id
        direction, owner = access(session, direction_id, version.requester_id)
        if not owner or direction.status != "active":
            raise ValueError("Requester lost permission")
        materials = check_sources(session, direction_id, version)
        question = version.question
        evidence = [
            segment
            for material, source in zip(materials, version.sources, strict=True)
            for segment in _segments(session, material, source, question)
        ]
        session.commit()
        model = LlmService(get_settings(), request_guard=current_request)
        raw = model.synthesize_direction_knowledge(question, evidence)
        usage = dict(model.last_call_metadata)
        content = KnowledgeContent.model_validate(raw)
        validate_content(content, evidence)
        session.expire_all()
        direction = load_direction(session, direction_id, for_update=True)
        version = session.get(
            LabKnowledgeVersion, version_id, with_for_update=True, populate_existing=True
        )
        if version is None or version.lease_token != token or version.status != "running":
            return
        if direction.owner_account_id != version.requester_id or direction.status != "active":
            raise ValueError("Requester lost permission")
        requester = session.get(MemberAccount, version.requester_id, populate_existing=True)
        if requester is None or not requester.enabled:
            raise ValueError("Requester account disabled")
        access(session, direction_id, version.requester_id)
        check_sources(session, direction_id, version, lock=True)
        version.status, version.error = "draft", None
        version.evidence, version.content, version.usage = evidence, content.model_dump(), usage
        version.lease_token, version.lease_until = None, None
        session.commit()
    except Exception as exc:
        logger.warning(
            "Lab knowledge generation failed for %s (%s)", version_id, type(exc).__name__
        )
        session.rollback()
        version = session.get(LabKnowledgeVersion, version_id, with_for_update=True)
        if version is not None and version.lease_token == token and version.status == "running":
            version.status = "failed"
            version.error = (
                str(exc)
                if isinstance(exc, LabDirectionError)
                else "未能生成可核实的草稿，请检查资料后重试"
            )
            version.usage = usage
            version.lease_token, version.lease_until = None, None
            session.commit()
