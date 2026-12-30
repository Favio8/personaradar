"""Versioned, report-authorized multi-format resources and evidence-grounded Q&A."""

from __future__ import annotations

import hashlib
import io
import json
import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.security import atomic_incr_with_ttl
from app.core.config import get_settings
from app.core.redis import get_redis
from app.db.models import KnowledgeBase, TopicReport
from app.db.models_libraries import (
    TopicKnowledgeAnswer,
    TopicKnowledgeResource,
    TopicKnowledgeVersion,
)
from app.services.safe_http import safe_article_url
from app.services.web_fetch import FetchError, fetch_page


class MetadataParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.values: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "meta":
            return
        data = dict(attrs)
        name, content = data.get("name"), data.get("content")
        if name and content:
            self.values.setdefault(name, content)


TERMINAL = {"pdf", "html", "abstract", "snippet", "metadata", "failed", "restricted", "cancelled"}
NO_AUTO_HOSTS = ("cnki.net", "wanfangdata.com.cn", "cqvip.com")


def require_enabled() -> None:
    if not get_settings().topic_knowledge_enabled:
        raise HTTPException(403, "主题知识库尚未开放")


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()
    ).hexdigest()


def storage_path(key: str) -> Path:
    root = Path(get_settings().topic_knowledge_dir).resolve()
    path = (root / key).resolve()
    if not path.is_relative_to(root):
        raise HTTPException(404, "文件不可用")
    return path


def save_file(kb_id: str, data: bytes, extension: str) -> tuple[str, str]:
    sha = hashlib.sha256(data).hexdigest()
    key = f"{kb_id}/{sha}.{extension}"
    path = storage_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Content-addressed, atomic writes: an interrupted transfer is never a valid PDF.
    if not path.exists():
        temp = path.with_suffix(path.suffix + "." + uuid4().hex + ".tmp")
        temp.write_bytes(data)
        temp.replace(path)
    return key, sha


def source_kind(source: dict[str, Any]) -> str:
    if source.get("kind") in {"paper", "academic"}:
        return "paper"
    if source.get("kind") in {"news", "ai_news"}:
        return "news"
    if source.get("kind") in {"industry", "report"}:
        return "report"
    url = str(source.get("url") or "").casefold()
    return "blog" if any(x in url for x in ("blog", "csdn", "cnblogs", "zhihu")) else "article"


def create_version(
    session: Session, report: TopicReport, *, force: bool = False
) -> TopicKnowledgeVersion:
    require_enabled()
    if report.status != "completed":
        raise HTTPException(409, "调研完成后才能建立知识库")
    # Serialize version numbers through the report, including concurrent rebuild requests.
    session.scalar(select(TopicReport).where(TopicReport.id == report.id).with_for_update())
    kb = session.scalar(select(KnowledgeBase).where(KnowledgeBase.report_id == report.id))
    if kb is None:
        kb = KnowledgeBase(report_id=report.id, title=report.topic, status="queued", version=0)
        session.add(kb)
        session.flush()
    identity = digest(
        {"sources": report.sources, "report": report.report, "generation": report.generation}
    )
    last = session.scalar(
        select(TopicKnowledgeVersion)
        .where(TopicKnowledgeVersion.kb_id == kb.id)
        .order_by(TopicKnowledgeVersion.version.desc())
        .limit(1)
    )
    if (
        last
        and last.source_hash == identity
        and (last.status in {"queued", "building"} or not force)
    ):
        return last
    if last and last.status in {"queued", "building"}:
        for old in session.scalars(
            select(TopicKnowledgeResource).where(
                TopicKnowledgeResource.version_id == last.id,
                TopicKnowledgeResource.status.in_(["pending", "queued", "fetching"]),
            )
        ):
            old.status = "cancelled"
        session.flush()
        finish_version(session, last)
    version = TopicKnowledgeVersion(
        kb_id=kb.id,
        version=(last.version if last else 0) + 1,
        report_generation=report.generation,
        source_hash=identity,
        sources=list(report.sources or []),
        report_snapshot=dict(report.report or {}),
        status="queued",
    )
    session.add(version)
    session.flush()
    old_resources = (
        list(
            session.scalars(
                select(TopicKnowledgeResource).where(TopicKnowledgeResource.version_id == last.id)
            )
        )
        if last
        else []
    )
    reusable = {
        (r.source_id, r.url, digest(r.metadata_snapshot.get("original_source", {}))): r
        for r in old_resources
        if r.status in {"pdf", "html", "abstract"}
    }
    seen = set()
    retained = [
        s
        for s in (report.sources or [])
        if s.get("citable") is not False and s.get("document_type") != "catalog"
    ]
    if len(retained) > get_settings().topic_knowledge_max_resources:
        version.error = "资料量达到本版上限，未保留的候选仍可在报告检索记录中查看。"
    for source in retained[: get_settings().topic_knowledge_max_resources]:
        sid = source.get("id")
        if not isinstance(sid, int) or sid in seen:
            continue
        seen.add(sid)
        url = safe_article_url(str(source.get("url") or "")) or ""
        previous = reusable.get((sid, url, digest(source)))
        level = source.get("evidence_level") or source.get("evidence")
        text = str(source.get("content") or "")
        if level in {"metadata", "仅元数据"} or text == "仅有题录，未提供摘要。":
            text = ""
        resource = TopicKnowledgeResource(
            version_id=version.id,
            source_id=sid,
            title=str(source.get("title") or "未命名资料")[:1000],
            url=url,
            kind=source_kind(source),
            status="pending" if url else "abstract" if text else "metadata",
            content=text[:12000],
            segments=[
                {"text": text[:12000], "locator": "摘要" if level == "abstract" else "搜索摘要"}
            ]
            if text
            else [],
            metadata_snapshot={"original_source": source, "evidence_level": level},
        )
        if previous:
            for field in (
                "status",
                "content",
                "segments",
                "storage_key",
                "file_format",
                "sha256",
                "final_url",
            ):
                setattr(resource, field, getattr(previous, field))
            resource.metadata_snapshot = dict(previous.metadata_snapshot)
        if not resource.storage_key:
            label = "仅题录" if not text else "摘要/搜索片段，非论文全文"
            export = f"# {resource.title}\n\n来源：{url}\n\n内容范围：{label}\n\n{text}\n"
            resource.storage_key, resource.sha256 = save_file(kb.id, export.encode(), "md")
            resource.file_format = "md"
        session.add(resource)
    kb.version, kb.status = version.version, "queued"
    session.flush()
    return version


def get_version(
    session: Session, report: TopicReport, version_id: str | None = None
) -> tuple[KnowledgeBase, TopicKnowledgeVersion]:
    kb = session.scalar(select(KnowledgeBase).where(KnowledgeBase.report_id == report.id))
    if kb is None:
        raise HTTPException(404, "知识库尚未建立")
    statement = select(TopicKnowledgeVersion).where(TopicKnowledgeVersion.kb_id == kb.id)
    if version_id:
        statement = statement.where(TopicKnowledgeVersion.id == version_id)
    else:
        statement = statement.order_by(TopicKnowledgeVersion.version.desc()).limit(1)
    version = session.scalar(statement)
    if version is None:
        raise HTTPException(404, "知识库版本不存在")
    return kb, version


def resource_data(resource: TopicKnowledgeResource, *, detail: bool = False) -> dict[str, Any]:
    data = {
        k: getattr(resource, k)
        for k in (
            "id",
            "version_id",
            "source_id",
            "kind",
            "title",
            "url",
            "final_url",
            "status",
            "file_format",
            "error",
        )
    }
    data["has_file"] = bool(resource.storage_key)
    data["pages"] = resource.metadata_snapshot.get("pages")
    original = resource.metadata_snapshot.get("original_source") or {}
    data["metadata"] = {
        k: resource.metadata_snapshot.get(k)
        or (original.get(k) if isinstance(original, dict) else None)
        for k in ("doi", "authors", "year", "venue", "evidence_level", "fetch_provider", "limited")
    }
    if detail:
        data["content"] = resource.content
        data["segments"] = resource.segments
    return data


def valid_source_ids(session: Session, version: TopicKnowledgeVersion) -> set[int]:
    from app.services.source_notices import project_sources

    return {
        int(s["id"])
        for s in project_sources(session, version.sources)
        if isinstance(s.get("id"), int) and s.get("evidence_status", "valid") == "valid"
    }


def finish_version(session: Session, version: TopicKnowledgeVersion) -> None:
    statuses = list(
        session.scalars(
            select(TopicKnowledgeResource.status).where(
                TopicKnowledgeResource.version_id == version.id
            )
        )
    )
    if any(s not in TERMINAL for s in statuses):
        version.status = "building"
    else:
        usable = any(s in {"pdf", "html", "abstract", "snippet"} for s in statuses)
        version.status = (
            "partial"
            if usable
            and any(s in {"failed", "restricted", "metadata", "cancelled"} for s in statuses)
            else "ready"
            if usable
            else "empty"
        )
        if version.status == "ready" and version.error:
            version.status = "partial"
        version.finished_at = datetime.now(UTC)
    kb = session.get(KnowledgeBase, version.kb_id)
    if kb and kb.version == version.version:
        kb.status = version.status


def pdf_content(data: bytes) -> tuple[str, list[dict[str, Any]], int]:
    settings = get_settings()
    if len(data) > settings.topic_knowledge_max_file_mb * 1024 * 1024 or not data.startswith(
        b"%PDF-"
    ):
        raise ValueError("文件不是有效 PDF 或超过大小限制")
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        raise ValueError("PDF 已加密，无法读取")
    segments: list[dict[str, Any]] = []
    for i, page in enumerate(reader.pages[: settings.topic_knowledge_max_pages], 1):
        text = (page.extract_text() or "").strip()[:16000]
        if text:
            segments.extend(
                {"text": text[start : start + 1600], "locator": f"PDF 第 {i} 页"}
                for start in range(0, len(text), 1400)
            )
    if not segments:
        raise ValueError("PDF 未提取到文字，可能需要 OCR")
    return "\n".join(s["text"] for s in segments)[:200000], segments[:250], len(reader.pages)


def fill_pdf(resource: TopicKnowledgeResource, kb_id: str, data: bytes) -> None:
    content, segments, pages = pdf_content(data)
    key, sha = save_file(kb_id, data, "pdf")
    resource.content, resource.segments = content, segments
    resource.storage_key, resource.sha256, resource.file_format = key, sha, "pdf"
    resource.status, resource.error = "pdf", None
    resource.metadata_snapshot = {
        **resource.metadata_snapshot,
        "pages": pages,
        "evidence_level": "pdf_text",
        "limited": pages > get_settings().topic_knowledge_max_pages,
    }


def fetch_resource(session: Session, resource_id: str) -> dict[str, object]:
    if not get_settings().topic_knowledge_enabled:
        return {"ok": False, "reason": "disabled"}
    row = session.scalar(
        select(TopicKnowledgeResource)
        .where(TopicKnowledgeResource.id == resource_id)
        .with_for_update()
    )
    if row is None or row.status not in {"pending", "queued"}:
        return {"ok": True, "reason": "already_processed"}
    version = session.get(TopicKnowledgeVersion, row.version_id)
    assert version is not None
    kb = session.get(KnowledgeBase, version.kb_id)
    assert kb is not None
    report = session.get(TopicReport, kb.report_id)
    if (
        report is None
        or report.generation != version.report_generation
        or kb.version != version.version
    ):
        row.status = "cancelled"
        finish_version(session, version)
        session.commit()
        return {"ok": False, "reason": "stale_generation"}
    host = (urlsplit(row.url).hostname or "").casefold()
    if any(host == h or host.endswith("." + h) for h in NO_AUTO_HOSTS):
        row.status, row.error = (
            "restricted",
            "该数据库尚未配置机器访问授权，可打开原站或按权限补传文件",
        )
        finish_version(session, version)
        session.commit()
        return {"ok": False, "reason": "authorization_required"}
    row.status = "fetching"
    row.metadata_snapshot = {
        **row.metadata_snapshot,
        "fetch_started_at": datetime.now(UTC).isoformat(),
    }
    session.commit()
    settings = get_settings()
    bounded = settings.model_copy(
        update={
            "lab_max_upload_mb": settings.topic_knowledge_max_file_mb,
            "lab_url_fetch_timeout_seconds": 20,
        }
    )
    try:
        page = fetch_page(row.url, settings=bounded)
        row.final_url = page.final_url
        metadata: dict[str, str] = {}
        if page.html:
            parser = MetadataParser()
            parser.feed(page.html)
            metadata = parser.values
        row.metadata_snapshot = {
            **row.metadata_snapshot,
            "fetch_provider": page.provider,
            "doi": metadata.get("citation_doi"),
            "authors": metadata.get("citation_authors"),
            "year": metadata.get("citation_date") or metadata.get("citation_publication_date"),
        }
        if page.kind == "pdf" and page.body:
            fill_pdf(row, kb.id, page.body)
        else:
            # Follow a publisher-advertised PDF, never guess an id/download URL.
            candidate = metadata.get("citation_pdf_url")
            candidate_host = (
                urlsplit(urljoin(page.final_url, candidate or "")).hostname or ""
            ).casefold()
            if (
                candidate
                and safe_article_url(urljoin(page.final_url, candidate))
                and not any(
                    candidate_host == h or candidate_host.endswith("." + h) for h in NO_AUTO_HOSTS
                )
            ):
                try:
                    pdf = fetch_page(urljoin(page.final_url, candidate), settings=bounded)
                    if pdf.kind == "pdf" and pdf.body:
                        row.kind = "paper"
                        fill_pdf(row, kb.id, pdf.body)
                except (FetchError, ValueError):
                    pass
            if row.status != "pdf":
                text = page.text.strip()[:160000]
                if len(text) < 100:
                    raise ValueError("页面没有取得可用正文")
                row.content = text
                row.segments = [
                    {"text": text[i : i + 1600], "locator": f"正文片段 {i // 1400 + 1}"}
                    for i in range(0, len(text), 1400)
                ]
                # A scholarly landing page may contain only its abstract.
                row.status = (
                    "abstract" if metadata.get("citation_title") and len(text) < 8000 else "html"
                )
                row.file_format = "md"
                row.storage_key, row.sha256 = save_file(
                    kb.id, f"# {row.title}\n\n来源：{row.url}\n\n{text}\n".encode(), "md"
                )
                row.metadata_snapshot = {
                    **row.metadata_snapshot,
                    "evidence_level": "abstract" if row.status == "abstract" else "web_text",
                }
    except (FetchError, ValueError, OSError) as exc:
        row.error = exc.message if isinstance(exc, FetchError) else str(exc)[:160]
        row.status = (
            "abstract"
            if row.content and row.metadata_snapshot.get("evidence_level") == "abstract"
            else "snippet"
            if row.content
            else "failed"
        )
    except Exception:
        row.error, row.status = "资料获取或解析失败，可稍后重试或补传", "failed"
    fresh_report = session.get(TopicReport, kb.report_id, populate_existing=True)
    fresh_kb = session.get(KnowledgeBase, version.kb_id, populate_existing=True)
    locked_version = session.scalar(
        select(TopicKnowledgeVersion)
        .where(TopicKnowledgeVersion.id == version.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        fresh_report is None
        or fresh_kb is None
        or locked_version is None
        or fresh_report.generation != locked_version.report_generation
        or fresh_kb.version != locked_version.version
    ):
        session.rollback()
        return {"ok": False, "reason": "stale_generation"}
    session.flush()
    finish_version(session, locked_version)
    session.commit()
    return {"ok": row.status in {"pdf", "html", "abstract"}, "status": row.status}


def limit_ask(actor: str) -> None:
    settings = get_settings()
    now = datetime.now(ZoneInfo(settings.schedule_timezone))
    base = "topic-kb:ask:" + hashlib.sha256(actor.encode()).hexdigest()
    try:
        client = get_redis(redis_url=settings.redis_url)
        minute_count = atomic_incr_with_ttl(client, base + now.strftime("%Y%m%d%H%M"), 120)
        day_count = atomic_incr_with_ttl(client, base + now.strftime("%Y%m%d"), 172800)
        if (
            minute_count > settings.topic_knowledge_ask_per_minute
            or day_count > settings.topic_knowledge_ask_per_day
        ):
            raise HTTPException(429, "提问次数已达上限，请稍后再试")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "问答限流服务暂不可用，请稍后再试") from exc


STOP_TERMS = {
    "什么",
    "如何",
    "哪些",
    "介绍",
    "这个",
    "文献",
    "资料",
    "研究",
    "问题",
    "请问",
    "总结",
    "主题",
    "论文",
    "怎么",
    "可以",
    "有什么",
}


def retrieve(
    session: Session, version: TopicKnowledgeVersion, question: str, resource_id: str | None = None
) -> list[dict[str, Any]]:
    from app.services.academic_pipeline import _terms

    terms = [t for t in _terms(question) if t not in STOP_TERMS]
    allowed = valid_source_ids(session, version)
    candidates: list[tuple[int, dict[str, Any]]] = []
    for resource in session.scalars(
        select(TopicKnowledgeResource).where(TopicKnowledgeResource.version_id == version.id)
    ):
        if resource_id is not None and resource.id != resource_id:
            continue
        if resource.source_id not in allowed or resource.status not in {
            "pdf",
            "html",
            "abstract",
            "snippet",
        }:
            continue
        for segment in resource.segments or []:
            body = str(segment.get("text") or "")
            corpus = f"{resource.title} {body}".casefold()
            hits = {t for t in terms if t in corpus}
            score = sum(2 if len(t) >= 4 else 1 for t in hits)
            if resource_id is not None and score < 2:
                score = 2
            if score < 2:
                continue
            candidates.append(
                (
                    score,
                    {
                        "resource_id": resource.id,
                        "source_id": resource.source_id,
                        "title": resource.title,
                        "url": resource.url,
                        "locator": segment.get("locator"),
                        "text": body[:1800],
                        "evidence_level": resource.status,
                    },
                )
            )
    candidates.sort(key=lambda pair: -pair[0])
    picked: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for _, item in candidates:
        rid = item["resource_id"]
        if counts.get(rid, 0) >= 3:
            continue
        counts[rid] = counts.get(rid, 0) + 1
        picked.append({**item, "id": len(picked) + 1})
        if len(picked) >= 10:
            break
    return picked


def answer_question(
    session: Session,
    version: TopicKnowledgeVersion,
    actor: str,
    topic: str,
    question: str,
    resource_id: str | None = None,
) -> dict[str, Any]:
    require_enabled()
    limit_ask(actor)
    evidence = retrieve(session, version, question, resource_id=resource_id)
    citations: list[dict[str, Any]] = []
    answer = "库内证据不足，请补充相关资料或进一步明确问题。"
    if evidence:
        from app.services.llm_service import LlmService

        try:
            service = LlmService()
            result = service.answer_kb(
                {
                    "topic": topic,
                    "question": question,
                    "entries": [],
                    "sources": evidence,
                    "rules": "Use only supplied passages. IDs refer to passages. Cite source_ids. "
                    "Snippets/abstracts cannot support unstated experimental claims.",
                }
            )
        except Exception as exc:
            raise HTTPException(503, "问答服务暂不可用，请稍后重试") from exc
        available = {int(item["id"]): item for item in evidence}
        ids = list(dict.fromkeys(result.source_ids))
        if ids and set(ids).issubset(available) and not re.search(r"https?://", result.answer):
            try:
                supported = service.review_kb_answer(
                    {
                        "question": question,
                        "answer": result.answer,
                        "evidence": [available[i] for i in ids],
                    }
                )
            except Exception:
                supported = False
            if not supported:
                ids = []
            answer = result.answer if ids else "库内证据不足，当前资料无法支持可靠回答。"
            allowed_sources = valid_source_ids(session, version)
            citations = [
                {k: v for k, v in available[i].items() if k != "text"}
                | {"excerpt": available[i]["text"][:240]}
                for i in ids
                if available[i]["source_id"] in allowed_sources
            ]
            if len(citations) != len(ids):
                citations = []
    if not citations:
        answer = "库内证据不足，请补充相关资料或进一步明确问题。"
    row = TopicKnowledgeAnswer(
        version_id=version.id,
        actor_key=actor,
        question=question,
        answer=answer,
        citations=citations,
        insufficient_evidence=not citations,
    )
    session.add(row)
    session.commit()
    return {
        "id": row.id,
        "answer": answer,
        "source_ids": list(dict.fromkeys(c["source_id"] for c in citations)),
        "citations": citations,
        "version_id": version.id,
        "version": version.version,
        "insufficient_evidence": not citations,
        "entries": [],
    }
