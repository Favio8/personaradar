"""Leased full-text review with grounded evidence and immutable result versions."""

from __future__ import annotations

import hashlib
import logging
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
from openai import APIConnectionError, APIStatusError, APITimeoutError
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import Paper
from app.db.models_paper_insights import PaperDocument, PaperReview, PaperReviewTask
from app.schemas.paper_review import DIMENSIONS, EvidenceQuote, PaperAsset, PaperReviewDraft
from app.services.llm_service import LlmService
from app.services.paper_budgets import PaperWorkPaused, fingerprint, reserve_request
from app.services.paper_documents import (
    DocumentLinks,
    FulltextUnavailable,
    fetch_bytes,
    fetch_fulltext,
    observed_urls,
    page_images,
    save_document,
)
from app.services.safe_http import safe_article_url

logger = logging.getLogger(__name__)


def paper_input_hash(paper: Paper) -> str:
    return fingerprint(
        {
            "title": paper.title,
            "abstract": paper.abstract,
            "url": paper.url,
            "pdf_url": paper.pdf_url,
            "doi": paper.doi,
            "comment": (paper.raw or {}).get("comment"),
            "journal_ref": (paper.raw or {}).get("journal_ref"),
        }
    )


def model_configuration(settings: Settings) -> str:
    return fingerprint(
        [
            settings.llm_provider,
            settings.openai_model,
            settings.openai_base_url,
            settings.ollama_base_url if settings.llm_provider == "ollama" else "",
            settings.minicpm_text_model if settings.llm_provider == "ollama" else "",
            settings.fallback_openai_model,
            settings.fallback_openai_base_url,
        ]
    )


def invalidate_changed_review(session: Session, paper: Paper) -> None:
    task = session.scalar(
        select(PaperReviewTask).where(PaperReviewTask.paper_id == paper.id).with_for_update()
    )
    digest = paper_input_hash(paper)
    if task is not None and task.input_hash != digest:
        task.input_hash = digest
        task.generation += 1
        task.status = "stale"
        task.celery_task_id = None
        task.review_id = None
        task.error = "论文信息已更新，等待新版本全文评审"
        task.error_code = "content_changed"


def current_review(session: Session, paper: Paper, settings: Settings) -> PaperReview | None:
    task = session.scalar(
        select(PaperReviewTask)
        .where(PaperReviewTask.paper_id == paper.id)
        .execution_options(populate_existing=True)
    )
    if task is None or task.status != "ready" or not task.review_id:
        return None
    review = session.get(PaperReview, task.review_id)
    allowed_models = {settings.openai_model, settings.fallback_openai_model}
    if settings.llm_provider == "ollama" and settings.minicpm_text_model:
        allowed_models.add(settings.minicpm_text_model)
    if (
        review is None
        or review.input_hash != paper_input_hash(paper)
        or review.rule_version != settings.paper_review_rule_version
        or review.model not in allowed_models
        or review.usage.get("model_configuration") != model_configuration(settings)
    ):
        return None
    from app.services.material_candidates import review_source_live

    if not review_source_live(session, review.usage):
        return None
    return review


def review_allows_delivery(
    session: Session,
    paper: Paper,
    settings: Settings,
    *,
    required: bool = False,
) -> bool:
    return (
        not (settings.paper_review_gate_enabled or required)
        or current_review(session, paper, settings) is not None
    )


def card_evidence(session: Session, paper: Paper, settings: Settings) -> dict[str, Any]:
    from app.services.paper_discovery import citations

    base = settings.admin_frontend_url.rstrip("/")
    result: dict[str, Any] = {}
    if settings.lab_directions_enabled:
        result["library_url"] = f"{base}/portal/papers?paper_id={paper.id}&action=add-to-direction"
    review = (
        current_review(session, paper, settings)
        if settings.paper_review_enabled or settings.paper_review_gate_enabled
        else None
    )
    if review is not None:
        labels = {
            "code": "代码",
            "training": "训练",
            "model": "模型",
            "dataset": "数据",
            "project": "项目",
        }
        result.update(
            {
                "quality_score": review.quality_score,
                "review_url": f"{base}/portal/papers?paper_id={paper.id}&action=review",
                "resource_links": [
                    (labels.get(item["kind"], item["kind"]), item["url"])
                    for item in review.result.get("assets", [])
                    if item.get("ownership") == "official"
                ],
            }
        )
    rows = citations(paper) if settings.paper_discovery_enabled else []
    if rows:
        row = rows[0]
        fetched_date = str(row.get("fetched_at") or "时间待补")[:10]
        result["citation_note"] = f"被引 {row['count']} · {row['provider']} · 统计于 {fetched_date}"
    return result


def request_review(
    session: Session,
    paper: Paper,
    settings: Settings,
    *,
    retry: bool = False,
    requested_by: str | None = None,
) -> PaperReviewTask:
    now = datetime.now(UTC)
    input_hash = paper_input_hash(paper)
    session.execute(
        insert(PaperReviewTask)
        .values(
            id=str(uuid4()),
            paper_id=paper.id,
            input_hash=input_hash,
            status="queued",
            generation=1,
            attempts=0,
            progress=0,
            requested_by=requested_by,
        )
        .on_conflict_do_nothing(constraint="uq_paper_review_task_paper")
    )
    task = session.scalar(
        select(PaperReviewTask)
        .where(PaperReviewTask.paper_id == paper.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert task is not None
    task.requested_by = requested_by or task.requested_by
    active = task.status in {"queued", "fetching", "reviewing"}
    recent = task.updated_at and task.updated_at > now - timedelta(
        seconds=settings.paper_review_timeout_seconds
    )
    valid = task.input_hash == input_hash and current_review(session, paper, settings) is not None
    from app.services.direction_evidence import has_relevant_member

    if task.requested_by is None and not has_relevant_member(session, paper, settings):
        task.status = "waiting_relevance"
        task.error_code = "relevance_not_qualified"
        task.error = "原始相关性未达到推荐门槛，等待匹配更新后继续评审"
        task.celery_task_id = None
        session.commit()
        return task
    if valid and not retry:
        session.commit()
        return task
    if active and recent and task.input_hash == input_hash:
        session.commit()
        return task
    if (
        retry
        or task.input_hash != input_hash
        or task.status in {"ready", "stale", "waiting_relevance"}
        or (active and not recent)
    ):
        task.generation += 1
        task.status = "queued"
        task.progress = 0
        task.error = None
        task.error_code = None
        task.input_hash = input_hash
        task.review_id = None
        task.started_at = None
        task.finished_at = None
        task.celery_task_id = None
        task.usage = {}
    session.commit()
    return task


def enqueue_review(
    session: Session,
    paper: Paper,
    settings: Settings,
    *,
    retry: bool = False,
    requested_by: str | None = None,
) -> PaperReviewTask:
    task = request_review(session, paper, settings, retry=retry, requested_by=requested_by)
    if task.status == "queued" and not task.celery_task_id:
        from app.workers.paper_tasks import run_paper_review

        try:
            queued = run_paper_review.delay(task.id, task.generation)
            task.celery_task_id = str(queued.id)
            session.commit()
        except Exception:
            # The periodic reconciler dispatches persisted queued work again.
            session.rollback()
    return task


def normalized_text(value: str) -> str:
    return re.sub(r"\s+", "", value)


def validate_quote(evidence: EvidenceQuote, segments: dict[str, str]) -> None:
    text = segments.get(evidence.locator)
    if text is None or normalized_text(evidence.quote) not in normalized_text(text):
        raise ValueError("评审依据未匹配到原文位置或摘录")


def validate_assets(assets: list[PaperAsset], segments: dict[str, str], observed: set[str]) -> None:
    for asset in assets:
        validate_quote(asset.evidence, segments)
        if asset.url not in observed or not safe_article_url(asset.url):
            raise ValueError("评审返回了原材料中没有的资源地址")


def validate_review(
    draft: PaperReviewDraft, segments: dict[str, str], observed: set[str]
) -> float | None:
    if set(draft.dimensions) != set(DIMENSIONS):
        raise ValueError("评审缺少规定的五个分项")
    scores: list[int] = []
    for dimension in draft.dimensions.values():
        if dimension.score is not None and not dimension.evidence:
            raise ValueError("有分数的评审分项必须有原文依据")
        if dimension.score is None and not dimension.gaps:
            raise ValueError("未知分项需要明确证据缺口")
        for evidence in dimension.evidence:
            validate_quote(evidence, segments)
        if dimension.score is not None:
            scores.append(dimension.score)
    validate_assets(draft.assets, segments, observed)
    return round(sum(scores) * 4, 2) if len(scores) == 5 else None


def supplementary_resources(
    links: list[dict[str, Any]], settings: Settings, deadline: float
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    import trafilatura

    segments: list[dict[str, Any]] = []
    statuses: dict[str, str] = {}
    candidates = list(dict.fromkeys(str(row["url"]) for row in links))
    candidates = [
        url
        for url in candidates
        if not re.search(r"doi\.org|arxiv\.org|semanticscholar\.org|openalex\.org", url)
    ]
    candidates.sort(
        key=lambda url: (
            not bool(
                re.search(
                    r"github\.com|gitlab\.com|huggingface\.co|zenodo\.org|figshare\.com|kaggle\.com",
                    url,
                )
            )
        )
    )
    for url in candidates[:4]:
        try:
            body, mime, final_url = fetch_bytes(url, settings, min(deadline, time.monotonic() + 15))
            normalized_mime = (mime or "").split(";", 1)[0].strip().casefold()
            is_text_like = normalized_mime.startswith("text/") or any(
                token in normalized_mime for token in ("html", "json", "xml", "markdown")
            )
            if not is_text_like:
                statuses[url] = "verified"
                continue
            raw_text = (
                str(trafilatura.extract(body, include_tables=True) or "")
                if "html" in normalized_mime
                else body.decode("utf-8", "replace")
            )
            text = raw_text.replace("\x00", "")
            locator = "resource:" + hashlib.sha256(url.encode()).hexdigest()[:12]
            segments.append({"locator": locator, "source_url": url, "text": text[:12000]})
            parser = DocumentLinks(final_url)
            if "html" in normalized_mime:
                parser.feed(body.decode("utf-8", "replace").replace("\x00", ""))
            links.extend(
                {"url": value, "locator": locator}
                for value in dict.fromkeys([*parser.links, *observed_urls(text)])
            )
            statuses[url] = "verified"
        except httpx.HTTPStatusError as exc:
            statuses[url] = "broken" if exc.response.status_code in (404, 410) else "unavailable"
        except FulltextUnavailable as exc:
            statuses[url] = "restricted" if exc.code == "access_restricted" else "unavailable"
        except Exception:
            statuses[url] = "unavailable"
    return segments, statuses


def perform_review(
    session: Session,
    settings: Settings,
    task_id: str,
    generation: int,
    *,
    llm: LlmService | None = None,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    claimed = session.scalar(
        update(PaperReviewTask)
        .where(
            PaperReviewTask.id == task_id,
            PaperReviewTask.generation == generation,
            PaperReviewTask.status == "queued",
        )
        .values(status="fetching", started_at=now, attempts=PaperReviewTask.attempts + 1)
        .returning(PaperReviewTask.paper_id)
    )
    session.commit()
    if claimed is None:
        return {"status": "already_claimed"}
    task = session.get(PaperReviewTask, task_id)
    paper = session.get(Paper, claimed)
    assert task is not None and paper is not None
    from app.services.direction_evidence import has_relevant_member

    if task.requested_by is None and not has_relevant_member(session, paper, settings):
        task.status = "waiting_relevance"
        task.error_code = "relevance_not_qualified"
        task.error = "原始相关性未达到推荐门槛，等待匹配更新后继续评审"
        task.celery_task_id = None
        session.commit()
        return {"status": "waiting_relevance", "error_code": task.error_code}
    input_hash = task.input_hash
    deadline = time.monotonic() + settings.paper_review_timeout_seconds
    usage: dict[str, Any] = {
        "calls": 0,
        "responses": [],
        "model_configuration": model_configuration(settings),
    }
    client = llm

    def touch(status: str, **values: Any) -> None:
        changed = session.scalar(
            update(PaperReviewTask)
            .where(
                PaperReviewTask.id == task_id,
                PaperReviewTask.generation == generation,
                PaperReviewTask.status.in_(["fetching", "reviewing"]),
            )
            .values(status=status, usage=usage, **values)
            .returning(PaperReviewTask.id)
        )
        session.commit()
        if changed is None:
            raise PaperWorkPaused("generation_mismatch", "评审版本已变化，旧任务结束")

    def guard() -> None:
        if time.monotonic() >= deadline:
            raise PaperWorkPaused("review_timeout", "本次评审执行超时，请重试")
        if (
            settings.paper_review_max_calls > 0
            and usage["calls"] >= settings.paper_review_max_calls
        ):
            raise PaperWorkPaused("review_call_limit", "本篇评审已达到配置的调用次数上限")
        usage["calls"] += 1
        touch("reviewing")

    try:
        reserve_request(session, "paper_review", settings.paper_review_daily_attempts)
        try:
            from app.services.material_candidates import material_fulltext

            if settings.material_candidates_enabled:
                try:
                    document = material_fulltext(session, paper, settings)
                except FulltextUnavailable:
                    document = fetch_fulltext(paper, settings, deadline)
            else:
                document = fetch_fulltext(paper, settings, deadline)
        except FulltextUnavailable:
            if not settings.paper_search_tencent_enabled:
                raise
            from app.services.paper_discovery import supplement_search

            hits = supplement_search(
                session,
                settings,
                "paper_review",
                task_id,
                generation,
                paper.title + " full text PDF",
            )
            usage["searches"] = [
                {
                    "receipt_id": hit.get("search_receipt_id"),
                    "cache_reused": hit.get("search_cache_reused"),
                    "url": hit.get("url"),
                }
                for hit in hits
            ]
            extra_urls = [
                str(item.get("url") or "")
                for item in hits
                if safe_article_url(str(item.get("url") or ""))
            ][:3]
            document = fetch_fulltext(paper, settings, deadline, extra_urls=extra_urls)
        for key in ("material_candidate_id", "material_content_hash"):
            if key in document.coverage:
                usage[key] = document.coverage[key]
        if usage.get("material_candidate_id"):
            usage["material_sources"] = [
                {
                    "id": usage["material_candidate_id"],
                    "content_hash": usage["material_content_hash"],
                }
            ]
        if "material_candidate_id" not in document.coverage:
            usage["public_source_verified"] = True
        digest = hashlib.sha256(document.body).hexdigest()
        if not document.coverage.get("complete"):
            raise FulltextUnavailable("incomplete_coverage", "全文覆盖未完成，等待补齐原文")
        links = list(document.links)
        metadata_segments = []
        for field in ("abstract", "comment", "journal_ref"):
            text = (
                paper.abstract if field == "abstract" else str((paper.raw or {}).get(field) or "")
            )
            locator = "meta:" + field
            metadata_segments.append({"locator": locator, "text": text})
            links.extend({"url": url, "locator": locator} for url in observed_urls(text))
        resource_segments, statuses = supplementary_resources(links, settings, deadline)
        segments = [*document.segments, *metadata_segments, *resource_segments]
        segment_map = {item["locator"]: item["text"] for item in segments}
        observed = {item["url"] for item in links}
        resource_hash = fingerprint({"segments": resource_segments, "statuses": statuses})
        version_key = fingerprint(
            [
                paper.id,
                digest,
                input_hash,
                settings.openai_model,
                settings.fallback_openai_model,
                model_configuration(settings),
                settings.paper_review_rule_version,
                resource_hash,
            ]
        )
        cached = session.scalar(
            select(PaperReview)
            .where(PaperReview.version_key == version_key)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if cached is not None:
            if usage.get("public_source_verified"):
                cached.usage = {**cached.usage, "public_source_verified": True}
            elif usage.get("material_sources"):
                sources = list(cached.usage.get("material_sources") or [])
                if cached.usage.get("material_candidate_id") and not sources:
                    sources.append(
                        {
                            "id": cached.usage["material_candidate_id"],
                            "content_hash": cached.usage.get("material_content_hash"),
                        }
                    )
                for source in usage["material_sources"]:
                    if source not in sources:
                        sources.append(source)
                cached.usage = {**cached.usage, "material_sources": sources}
            usage["cache_reused"] = True
            touch("ready", review_id=cached.id, progress=100, finished_at=datetime.now(UTC))
            return {"status": "ready", "review_id": cached.id, "reused": True}
        existing = session.scalar(
            select(PaperDocument).where(
                PaperDocument.paper_id == paper.id, PaperDocument.content_hash == digest
            )
        )
        if existing is None:
            existing = PaperDocument(
                paper_id=paper.id,
                content_hash=digest,
                source_url=document.url,
                mime=document.mime,
                storage_key=save_document(
                    document.body,
                    paper.id,
                    settings,
                    "pdf" if document.mime == "application/pdf" else "html",
                ),
                segments=document.segments,
                links=document.links,
                coverage=document.coverage,
            )
            session.add(existing)
            session.commit()
        client = llm or LlmService(
            settings.model_copy(update={"openai_max_retries": 0}), request_guard=guard
        )
        batches: list[list[dict[str, Any]]] = []
        batch: list[dict[str, Any]] = []
        size = 0
        # Page boundaries and every text character remain in the extraction manifest.
        for segment in segments:
            for offset in range(0, max(1, len(segment["text"])), settings.paper_review_chunk_chars):
                piece = {
                    **segment,
                    "text": segment["text"][offset : offset + settings.paper_review_chunk_chars],
                }
                if batch and (
                    size + len(piece["text"]) > settings.paper_review_chunk_chars
                    or len(batch) >= 8
                    or (
                        piece.get("page") in document.coverage.get("visual_pages", [])
                        and sum(
                            item.get("page") in document.coverage.get("visual_pages", [])
                            for item in batch
                        )
                        >= 2
                    )
                ):
                    batches.append(batch)
                    batch, size = [], 0
                batch.append(piece)
                size += len(piece["text"])
        if batch:
            batches.append(batch)
        notes = []
        for index, batch in enumerate(batches):
            if llm is not None:
                guard()
            visual_pages = [
                item["page"]
                for item in batch
                if item.get("page") in document.coverage.get("visual_pages", [])
            ]
            images = page_images(document.body, visual_pages) if visual_pages else None
            extracted = client.extract_paper_evidence(
                {
                    "title": paper.title,
                    "segments": batch,
                    "image_pages": visual_pages,
                    "observed_urls": sorted(observed),
                },
                images=images,
            )
            batch_segments = {item["locator"]: item["text"] for item in batch}
            for quote in extracted.evidence:
                validate_quote(quote, batch_segments)
            validate_assets(extracted.assets, batch_segments, observed)
            if any(item["text"].strip() for item in batch) and not extracted.evidence:
                raise ValueError("全文分段评审缺少可核查摘录")
            notes.append(extracted.model_dump())
            usage["responses"] = getattr(
                client,
                "paper_call_metadata",
                [
                    *usage["responses"],
                    getattr(client, "last_call_metadata", {}),
                ],
            )
            touch("reviewing", progress=int(80 * (index + 1) / len(batches)))
        if llm is not None:
            guard()
        draft = client.review_paper_evidence(
            {
                "title": paper.title,
                "notes": notes,
                "observed_urls": sorted(observed),
                "coverage": document.coverage,
            }
        )
        usage["responses"] = getattr(
            client,
            "paper_call_metadata",
            [
                *usage["responses"],
                getattr(client, "last_call_metadata", {}),
            ],
        )
        if llm is not None:
            guard()
        draft = client.audit_paper_review(
            {
                "title": paper.title,
                "draft": draft.model_dump(),
                "notes": notes,
                "observed_urls": sorted(observed),
                "coverage": document.coverage,
            }
        )
        if time.monotonic() >= deadline:
            raise PaperWorkPaused("review_call_limit", "评审超过完整执行时间上限")
        quality_score = validate_review(draft, segment_map, observed)
        for asset in draft.assets:
            asset.access_status = statuses.get(asset.url, "pending")
            asset.checked_at = datetime.now(UTC).isoformat() if asset.url in statuses else None
        usage["responses"] = getattr(
            client,
            "paper_call_metadata",
            [
                *usage["responses"],
                getattr(client, "last_call_metadata", {}),
            ],
        )
        session.refresh(paper)
        if paper_input_hash(paper) != input_hash:
            raise PaperWorkPaused("generation_mismatch", "论文元信息已更新，需要重新评审")
        review = PaperReview(
            paper_id=paper.id,
            document_id=existing.id,
            version_key=version_key,
            input_hash=input_hash,
            model=str(
                getattr(client, "last_call_metadata", {}).get("requested_model")
                or settings.openai_model
            ),
            rule_version=settings.paper_review_rule_version,
            resource_hash=resource_hash,
            quality_score=quality_score,
            result={
                **draft.model_dump(),
                "metadata_evidence": metadata_segments,
                "resource_evidence": resource_segments,
            },
            usage={
                **usage,
                "coverage": document.coverage,
                "duration_seconds": round(
                    time.monotonic() - (deadline - settings.paper_review_timeout_seconds), 2
                ),
            },
            created_at=datetime.now(UTC),
        )
        session.add(review)
        session.flush()
        touch(
            "ready",
            review_id=review.id,
            progress=100,
            finished_at=datetime.now(UTC),
            error=None,
            error_code=None,
        )
        return {"status": "ready", "review_id": review.id}
    except Exception as exc:
        session.rollback()
        usage["responses"] = getattr(client, "paper_call_metadata", usage["responses"])
        logger.exception("Paper review failed task=%s generation=%s", task_id, generation)
        status = "failed"
        code = "review_validation" if isinstance(exc, ValueError) else "review_failed"
        message = "评审处理或证据校验失败，请重试"
        if type(exc) is ValueError:
            message = str(exc)[:240]
        if isinstance(exc, APIStatusError):
            code = f"model_http_{exc.status_code}"
            message = f"模型服务返回 HTTP {exc.status_code}，请稍后重试"
        elif isinstance(exc, (APIConnectionError, APITimeoutError)):
            code, message = "model_unavailable", "模型服务连接中断或超时，请稍后重试"
        if isinstance(exc, FulltextUnavailable):
            status, code, message = "waiting_fulltext", exc.code, str(exc)
        elif isinstance(exc, PaperWorkPaused):
            if exc.code == "generation_mismatch":
                status = "stale"
            elif exc.code == "review_timeout":
                status = "failed"
            else:
                status = "budget_paused"
            code, message = exc.code, str(exc)
        session.execute(
            update(PaperReviewTask)
            .where(
                PaperReviewTask.id == task_id,
                PaperReviewTask.generation == generation,
                PaperReviewTask.status.in_(["fetching", "reviewing"]),
            )
            .values(
                status=status,
                error_code=code,
                error=message,
                usage=usage,
                finished_at=datetime.now(UTC),
            )
        )
        session.commit()
        return {"status": status, "error_code": code, "error": message}
