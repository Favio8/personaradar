"""Owned asynchronous keyword searches over the library and existing academic sources."""

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import JobRun, MemberProfile, Paper
from app.services.follow_service import PAPER_SOURCES, paper_sources_payload
from app.services.jobs import create_job
from app.services.material_candidates import paper_readable
from app.services.paper_budgets import cached_query
from app.services.paper_discovery import candidate_payload
from app.services.paper_ingestion import PaperIdentityConflict, persist_candidate
from app.services.profile_learning import record_search_event, update_inferred_profile
from app.services.sources.base import PaperCandidate, from_arxiv_paper

SEARCH_KIND = "member_paper_search"


@dataclass
class ProviderSearchResult:
    papers: list[PaperCandidate]
    complete: bool = True
    errors: list[str] = field(default_factory=list)


def owned_search(session: Session, job_id: str, account_id: int) -> JobRun:
    job = session.get(JobRun, job_id)
    if (
        job is None
        or job.kind != SEARCH_KIND
        or job.parameters.get("owner_account_id") != account_id
    ):
        raise HTTPException(404, "检索任务不存在")
    return job


def create_search(
    session: Session,
    settings: Settings,
    account_id: int,
    open_id: str,
    values: dict[str, Any],
    request_key: str,
) -> JobRun:
    keywords = list(dict.fromkeys(word.strip() for word in values["keywords"] if word.strip()))
    if not keywords:
        raise HTTPException(422, "请选择或填写检索关键词")
    prefs = paper_sources_payload(session, open_id)["items"]
    selected = values.get("sources") or [source for source in PAPER_SOURCES if prefs.get(source)]
    if any(source not in PAPER_SOURCES or not prefs.get(source) for source in selected):
        raise HTTPException(422, "所选来源未启用，请先更新论文源偏好")
    if values.get("mode") == "online" and not selected:
        raise HTTPException(422, "请先在我的画像中启用至少一个论文来源")
    parameters = {
        **values,
        "keywords": keywords,
        "sources": selected,
        "owner_account_id": account_id,
        "owner_open_id": open_id,
    }
    key = f"member-search:{account_id}:{request_key}"
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
    existing = session.scalar(select(JobRun).where(JobRun.dedupe_key == key))
    if existing:
        if existing.parameters != parameters:
            raise HTTPException(409, "重复请求的检索条件不同")
        return existing
    if settings.single_user_mode:
        profile = session.scalar(
            select(MemberProfile).where(MemberProfile.open_id == open_id).with_for_update()
        )
        if profile is not None:
            record_search_event(session, profile.id, ", ".join(keywords))
            session.flush()
            update_inferred_profile(session, profile.id)
    return create_job(session, SEARCH_KIND, parameters=parameters, dedupe_key=key)


def _keyword_hit(text: str, word: str) -> bool:
    word = word.casefold().strip()
    if not word:
        return False
    if re.fullmatch(r"[a-z0-9 -]+", word):
        return (
            re.search(r"(?<!\w)" + re.escape(word).replace(r"\ ", r"\s+") + r"(?!\w)", text)
            is not None
        )
    return word in text


def keywords_match(candidate: PaperCandidate, groups: list[list[str]], mode: str) -> bool:
    text = f"{candidate.title}\n{candidate.abstract}\n{candidate.doi or ''}".casefold()
    hits = [any(_keyword_hit(text, word) for word in group) for group in groups]
    return all(hits) if mode == "all" else any(hits)


def normalize_keywords(keywords: list[str], settings: Settings) -> list[list[str]]:
    from app.services.llm_service import LlmService

    llm = LlmService(settings)
    groups = []
    for keyword in keywords:
        if re.search(r"[\u4e00-\u9fff]", keyword):
            translated = llm.normalize_search_query(keyword)
            groups.append(list(dict.fromkeys([keyword, *translated])))
        else:
            groups.append([keyword])
    return groups


def search_provider(
    session: Session,
    settings: Settings,
    source: str,
    groups: list[list[str]],
    mode: str,
    *,
    year: int | None = None,
) -> ProviderSearchResult:
    from app.services.arxiv_service import ArxivService
    from app.services.sources.openalex import OpenAlexSource
    from app.services.sources.pubmed import PubMedSource
    from app.services.sources.semantic_scholar import SemanticScholarSource

    boolean_query = (" AND " if mode == "all" else " OR ").join(
        "(" + " OR ".join('"' + word.replace('"', "") + '"' for word in group) + ")"
        for group in groups
    )
    primary_terms = [
        next((word for word in group if not re.search(r"[\u4e00-\u9fff]", word)), group[0])
        for group in groups
    ]
    queries = [boolean_query]
    semantic = SemanticScholarSource(settings.semantic_scholar_api_key.get_secret_value())
    pubmed = PubMedSource()
    if source == "semantic_scholar":
        # This endpoint accepts plain text, with no Boolean syntax.
        queries = [" ".join(primary_terms)] if mode == "all" else list(dict.fromkeys(primary_terms))
        queries = [query.replace("-", " ") for query in queries]
    papers: list[PaperCandidate] = []
    errors: list[str] = []
    for query in queries:

        def fetch(query_value: str = query) -> dict[str, Any]:
            maximum = settings.arxiv_max_candidates
            if source == "arxiv":
                values = [
                    from_arxiv_paper(paper)
                    for paper in ArxivService(user_agent=settings.arxiv_user_agent).search_catalog(
                        groups, maximum, match_all=mode == "all", year=year
                    )
                ]
            elif source == "openalex":
                values = OpenAlexSource(session, settings).query(
                    query_value,
                    since=datetime(year, 1, 1, tzinfo=UTC) if year else None,
                    before=datetime(year, 12, 31, tzinfo=UTC) if year else None,
                )[:maximum]
            elif source == "pubmed":
                dated_query = (
                    f'({query_value}) AND ("{year}/01/01"[Date - Publication] : '
                    f'"{year}/12/31"[Date - Publication])'
                    if year
                    else query_value
                )
                values = pubmed.search(dated_query, maximum)
            elif source == "semantic_scholar":
                values = semantic.search(query_value, maximum, year=year)
            else:
                raise ValueError("Unknown paper search source")
            return {"papers": [candidate_payload(value) for value in values]}

        try:
            data = cached_query(
                session,
                {"provider": "member-search:" + source, "query": query, "year": year},
                fetch,
                hours=settings.paper_search_cache_hours,
            )
            for item in data.get("papers", []):
                item = dict(item)
                if item.get("published_at"):
                    item["published_at"] = datetime.fromisoformat(item["published_at"])
                papers.append(PaperCandidate(**item))
        except Exception as exc:
            session.rollback()
            errors.append(type(exc).__name__)
    return ProviderSearchResult(papers=papers, complete=not errors, errors=errors)


def run_search(session: Session, settings: Settings, job: JobRun) -> dict[str, Any]:
    values = cast(dict[str, Any], job.parameters)
    keywords = [str(word) for word in values["keywords"]]
    mode = str(values.get("match_mode", "all"))
    account_id = int(str(values["owner_account_id"]))
    year = values.get("year")
    groups = [[word] for word in keywords]
    diagnostics: list[dict[str, Any]] = list(
        cast(list[dict[str, Any]], job.result.get("diagnostics") or [])
    )
    ids: list[int] = []
    if values.get("mode") == "online":
        try:
            groups = cast(list[list[str]], job.result.get("groups")) or normalize_keywords(
                keywords, settings
            )
        except Exception as exc:
            diagnostics.append(
                {"source": "query_plan", "status": "original_terms", "reason": type(exc).__name__}
            )
        sources = [str(source) for source in values.get("sources", [])]
        done_sources = set(cast(list[str], job.result.get("completed_sources") or []))
        ids = [int(value) for value in cast(list[int], job.result.get("paper_ids") or [])]
        for index, source in enumerate(sources):
            if source in done_sources:
                continue
            diagnostics = [row for row in diagnostics if row.get("source") != source]
            try:
                provider_result = search_provider(
                    session, settings, source, groups, mode, year=year
                )
                candidates = provider_result.papers
                kept = 0
                for candidate in candidates:
                    if candidate.published_at is None:
                        diagnostics.append({"source": source, "status": "missing_publication_date"})
                        continue
                    if not keywords_match(candidate, groups, mode):
                        continue
                    if year and (
                        candidate.published_at is None or candidate.published_at.year != year
                    ):
                        continue
                    try:
                        with session.begin_nested():
                            paper = persist_candidate(session, candidate)
                            paper_id = paper.id
                        if paper_id not in ids:
                            ids.append(paper_id)
                        kept += 1
                    except (PaperIdentityConflict, SQLAlchemyError, ValueError) as exc:
                        diagnostics.append(
                            {
                                "source": source,
                                "status": "invalid_record",
                                "reason": type(exc).__name__,
                            }
                        )
                diagnostics.append(
                    {
                        "source": source,
                        "status": "completed" if provider_result.complete else "partial",
                        "fetched": len(candidates),
                        "matched": kept,
                    }
                )
                if provider_result.complete:
                    done_sources.add(source)
            except Exception as exc:
                session.rollback()
                diagnostics.append(
                    {"source": source, "status": "failed", "reason": type(exc).__name__}
                )
            current = session.get(JobRun, job.id, populate_existing=True)
            assert current is not None
            job = current
            job.progress = min(95, int((index + 1) * 95 / max(1, len(sources))))
            job.result = {
                "paper_ids": ids,
                "groups": groups,
                "diagnostics": diagnostics,
                "completed_sources": sorted(done_sources),
            }
            session.commit()
        if sources and not done_sources and not ids:
            raise ValueError("所有检索来源暂不可用，请查看来源状态后重试")
    else:
        conditions = []
        for word in keywords:
            pattern = "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            conditions.append(
                or_(
                    Paper.title.ilike(pattern, escape="\\"),
                    Paper.abstract.ilike(pattern, escape="\\"),
                    Paper.doi.ilike(pattern, escape="\\"),
                )
            )
        query = select(Paper).where(and_(*conditions) if mode == "all" else or_(*conditions))
        if year:
            query = query.where(func.extract("year", Paper.published_at) == year)
        ids = [
            paper.id
            for paper in session.scalars(query.order_by(Paper.published_at.desc(), Paper.id))
            if paper_readable(session, paper, account_id)
        ]
    return {
        "paper_ids": list(dict.fromkeys(ids)),
        "groups": groups,
        "diagnostics": diagnostics,
        "completed_sources": sorted(done_sources) if values.get("mode") == "online" else [],
    }


def search_results(
    session: Session, settings: Settings, job: JobRun, account_id: int, page: int, page_size: int
) -> dict[str, Any]:
    from app.services.material_candidates import review_source_visible
    from app.services.paper_views import detail_query, paper_payload

    ids = [int(value) for value in cast(list[int], job.result.get("paper_ids") or [])]
    visible = (
        {
            paper.id
            for paper in session.scalars(select(Paper).where(Paper.id.in_(ids)))
            if paper_readable(session, paper, account_id)
        }
        if ids
        else set()
    )
    ids = [value for value in ids if value in visible]
    chosen = ids[(page - 1) * page_size : page * page_size]
    rows = session.execute(detail_query().where(Paper.id.in_(chosen))).all() if chosen else []
    payloads = {
        paper.id: paper_payload(
            paper,
            summary,
            task,
            review
            if review is None or review_source_visible(session, review.usage, account_id)
            else None,
            settings,
            include_review_result=False,
        )
        for paper, summary, task, review in rows
    }
    return {
        "id": job.id,
        "status": job.status,
        "progress": job.progress,
        "error": job.error,
        "groups": job.result.get("groups", []),
        "diagnostics": job.result.get("diagnostics", []),
        "items": [payloads[paper_id] for paper_id in chosen if paper_id in payloads],
        "total": len(ids),
        "page": page,
        "page_size": page_size,
    }


def search_paper_visible(session: Session, account_id: int, paper_id: int) -> bool:
    jobs = session.scalars(
        select(JobRun).where(
            JobRun.kind == SEARCH_KIND,
            JobRun.parameters["owner_account_id"].as_integer() == account_id,
            JobRun.result["paper_ids"].contains([paper_id]),
        )
    )
    paper = session.get(Paper, paper_id)
    return (
        paper is not None and any(True for _ in jobs) and paper_readable(session, paper, account_id)
    )
