"""Member-safe paper catalog and evidence serialization shared by both UIs."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import MemberProfile, Paper, PaperMatch, PaperSummary
from app.db.models_lab_directions import LabDirection, LabDirectionMaterial
from app.db.models_paper_insights import PaperReview, PaperReviewTask
from app.db.models_research_directions import ResearchDirection
from app.services.paper_discovery import citations, recent_cutoff
from app.services.paper_reviews import model_configuration, paper_input_hash


def paper_payload(
    paper: Paper,
    summary: PaperSummary | None,
    task: PaperReviewTask | None,
    review: PaperReview | None,
    settings: Settings,
    *,
    include_review_result: bool = True,
    include_usage: bool = False,
) -> dict[str, Any]:
    state = task.status if task else "not_requested"
    valid = bool(
        review
        and task
        and task.status == "ready"
        and review.input_hash == paper_input_hash(paper)
        and review.rule_version == settings.paper_review_rule_version
        and review.model in {settings.openai_model, settings.fallback_openai_model}
        and review.usage.get("model_configuration") == model_configuration(settings)
    )
    if state == "ready" and not valid:
        state = "stale"
    citation_rows = citations(paper)
    classic_reason = None
    if paper.published_at < recent_cutoff():
        if (paper.raw or {}).get("classic_seed"):
            classic_reason = "课题组资料中人工标记为经典或代表论文"
        elif citation_rows:
            signal = citation_rows[0]
            age = max(1, (datetime.now(UTC) - paper.published_at).days / 365.25)
            classic_reason = (
                f"{paper.published_at.year} 年发表，{signal['provider']} 被引 {signal['count']}，"
                f"年均引用约 {signal['count'] / age:.1f}，结合相关性与全文评审筛选"
            )
        else:
            classic_reason = "历史回溯候选，引用影响力待补充"
    review_body = None
    if valid and review is not None and include_review_result:
        review_body = {
            key: review.result.get(key)
            for key in [
                "paper_type",
                "dimensions",
                "strengths",
                "concerns",
                "severity",
                "reading_advice",
                "assets",
            ]
        }
        review_body["sources"] = [
            {"locator": row["locator"], "url": row["source_url"]}
            for row in review.result.get("resource_evidence", [])
            if row.get("source_url")
        ]
    return {
        "id": paper.id,
        "title": paper.title,
        "authors": list(paper.authors or []),
        "abstract": paper.abstract,
        "summary_zh": summary.summary_zh if summary else None,
        "url": paper.url,
        "pdf_url": paper.pdf_url,
        "doi": paper.doi,
        "source": paper.source,
        "published_at": paper.published_at,
        "year": paper.published_at.year,
        "preprint_published_at": (paper.raw or {}).get("preprint_published_at"),
        "venue_published_at": (paper.raw or {}).get("venue_published_at"),
        "lane": "classic" if paper.published_at < recent_cutoff() else "recent",
        "venue": (paper.raw or {}).get("venue") or (paper.raw or {}).get("journal_ref"),
        "venue_evidence": (paper.raw or {}).get("venue_evidence"),
        "citations": citation_rows,
        "review_status": state,
        "review_error": task.error if task else None,
        "review_error_code": task.error_code if task else None,
        "review_progress": task.progress if task else 0,
        "review_id": review.id if valid and review else None,
        "quality_score": review.quality_score if valid and review else None,
        "review": review_body,
        "review_usage": task.usage if task and include_usage else None,
        "review_snapshot_usage": review.usage if valid and review and include_usage else None,
        "review_model": review.model if valid and review else None,
        "review_rule_version": review.rule_version if valid and review else None,
        "review_created_at": review.created_at if valid and review else None,
        "document_url": f"/api/member/papers/{paper.id}/review/document" if valid else None,
        "classic_reason": classic_reason,
        "features": {
            "review": settings.paper_review_enabled,
            "library": settings.lab_directions_enabled,
        },
    }


def detail_query() -> Any:
    return (
        select(Paper, PaperSummary, PaperReviewTask, PaperReview)
        .outerjoin(
            PaperSummary,
            PaperSummary.paper_id == Paper.id,
        )
        .outerjoin(PaperReviewTask, PaperReviewTask.paper_id == Paper.id)
        .outerjoin(
            PaperReview,
            PaperReview.id == PaperReviewTask.review_id,
        )
    )


def paper_detail(
    session: Session,
    paper_id: int,
    settings: Settings,
    *,
    include_usage: bool = False,
    viewer_account_id: int | None = None,
) -> dict[str, Any]:
    row = session.execute(detail_query().where(Paper.id == paper_id)).first()
    if row is None:
        raise HTTPException(404, "论文不存在")
    paper, summary, task, review = row
    from app.services.material_candidates import paper_readable, review_source_visible

    if not paper_readable(session, paper, viewer_account_id):
        raise HTTPException(404, "论文来源当前不可访问")
    if review is not None and not review_source_visible(session, review.usage, viewer_account_id):
        review = None
    result = paper_payload(paper, summary, task, review, settings, include_usage=include_usage)
    bindings = session.execute(
        select(LabDirectionMaterial, LabDirection)
        .join(
            LabDirection,
            LabDirection.id == LabDirectionMaterial.direction_id,
        )
        .where(
            LabDirectionMaterial.paper_id == paper_id,
            LabDirectionMaterial.removed_at.is_(None),
            LabDirection.status == "active",
        )
    ).all()
    result["library_directions"] = [
        {"direction_id": direction.id, "name": direction.name, "material_id": material.id}
        for material, direction in bindings
    ]
    return result


def discovery_list(
    session: Session,
    settings: Settings,
    *,
    account_id: int | None = None,
    open_id: str | None = None,
    lane: str = "recent",
    q: str = "",
    direction_kind: str | None = None,
    direction_id: int | None = None,
    year: int | None = None,
    review_status: str | None = None,
    sort: str = "relevance",
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    filters = []
    from app.services.material_candidates import readable_papers_filter, review_source_visible

    if account_id is not None:
        filters.append(readable_papers_filter(account_id))
    if lane == "classic":
        filters.append(Paper.published_at < recent_cutoff())
    else:
        filters.append(Paper.published_at >= recent_cutoff())
        filters.append(Paper.raw["venue_evidence"]["status"].astext == "metadata_verified")
    terms: list[str] = []
    if direction_id is not None:
        if direction_kind == "personal":
            direction = session.scalar(
                select(ResearchDirection).where(
                    ResearchDirection.id == direction_id,
                    ResearchDirection.owner_account_id == account_id,
                    ResearchDirection.archived_at.is_(None),
                )
            )
            if direction is None:
                raise HTTPException(404, "个人方向不存在")
            from app.services.research_directions import direction_contexts_for_open_id

            context = next(
                (
                    item
                    for item in direction_contexts_for_open_id(session, open_id or "")
                    if item.get("direction_id") == direction_id
                ),
                None,
            )
            text = (
                str(context.get("name") or "")
                + " "
                + str(context.get("matching_summary") or "")
                + " "
                + str(context.get("keywords") or [])
                if context
                else str(direction.draft_payload.get("name") or "")
                + " "
                + str(direction.draft_payload.get("description") or "")
            )
        elif direction_kind == "lab":
            lab = session.get(LabDirection, direction_id)
            if lab is None or lab.status != "active":
                raise HTTPException(404, "进行中的课题组方向不存在")
            text = lab.name + " " + lab.description
            try:
                from app.services.lab_memberships import effective_profile

                profile = effective_profile(session, lab, settings)
                text += " " + str(profile.get("payload") or {})
            except ValueError:
                pass
        else:
            raise HTTPException(422, "请选择方向类型")
        terms = list(
            dict.fromkeys(re.findall(r"[A-Za-z][A-Za-z0-9-]{2,}|[\u4e00-\u9fff]{2,8}", text))
        )[:12]
        if terms:
            filters.append(
                or_(
                    *[
                        or_(Paper.title.ilike(f"%{term}%"), Paper.abstract.ilike(f"%{term}%"))
                        for term in terms
                    ]
                )
            )
    if q.strip():
        pattern = f"%{q.strip()}%"
        filters.append(
            or_(Paper.title.ilike(pattern), Paper.abstract.ilike(pattern), Paper.doi.ilike(pattern))
        )
    if year:
        filters.append(func.extract("year", Paper.published_at) == year)
    if review_status:
        filters.append(PaperReviewTask.status == review_status)
    profile_id = (
        session.scalar(select(MemberProfile.id).where(MemberProfile.open_id == open_id))
        if open_id
        else None
    )
    query = (
        detail_query()
        .outerjoin(
            PaperMatch,
            and_(PaperMatch.paper_id == Paper.id, PaperMatch.member_profile_id == profile_id),
        )
        .where(*filters)
    )
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    order = [
        func.floor(PaperMatch.score / 5).desc().nullslast(),
        case((PaperReviewTask.status == "ready", PaperReview.quality_score), else_=None)
        .desc()
        .nullslast(),
        PaperMatch.score.desc().nullslast(),
        Paper.published_at.desc(),
        Paper.id,
    ]
    if sort in {"year_asc", "year_desc"}:
        chronology = Paper.published_at.asc() if sort == "year_asc" else Paper.published_at.desc()
        order = [chronology, Paper.id]
    rows = session.execute(
        query.add_columns(PaperMatch.score, PaperMatch.reason)
        .order_by(*order)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    items = []
    for paper, summary, task, review, score, reason in rows:
        if review is not None and not review_source_visible(session, review.usage, account_id):
            review = None
        item = paper_payload(paper, summary, task, review, settings, include_review_result=False)
        item.update(
            {"relevance_score": score, "relevance_reason": reason, "direction_terms": terms}
        )
        items.append(item)
    return {"items": items, "total": total, "page": page, "page_size": page_size}
