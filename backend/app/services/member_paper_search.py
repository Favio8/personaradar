"""Owned asynchronous keyword searches over the library and existing academic sources."""

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import JobRun, MemberProfile, Paper
from app.schemas.llm import DirectionContext
from app.services.follow_service import PAPER_SOURCES, paper_sources_payload
from app.services.jobs import create_job
from app.services.material_candidates import paper_readable, readable_papers_filter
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


class SearchProfile(BaseModel):
    directions: list[DirectionContext] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)

    def query_context(self) -> dict[str, object]:
        return {
            "keywords": self.keywords[:12],
            "directions": [
                {
                    "name": direction.name,
                    "keywords": direction.keywords[:10],
                    "methods": direction.methods[:4],
                    "overview": direction.matching_summary[:220],
                    "excluded_topics": direction.excluded_topics[:6],
                }
                for direction in self.directions[:4]
            ],
        }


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
    personalized = values.get("search_strategy") == "profile"
    if personalized and not settings.single_user_mode:
        raise HTTPException(422, "结合科研画像的检索适用于个人工作台")
    parameters = {
        **{key: value for key, value in values.items() if key != "search_strategy"},
        "keywords": keywords,
        "sources": selected,
        "owner_account_id": account_id,
        "owner_open_id": open_id,
    }
    if personalized:
        parameters["search_strategy"] = "profile"
    key = f"member-search:{account_id}:{request_key}"
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
    existing = session.scalar(select(JobRun).where(JobRun.dedupe_key == key))
    if existing:
        prior = {k: val for k, val in existing.parameters.items() if k != "search_profile"}
        if prior != parameters:
            raise HTTPException(409, "重复请求的检索条件不同")
        return existing
    if settings.single_user_mode:
        profile = session.scalar(
            select(MemberProfile).where(MemberProfile.open_id == open_id).with_for_update()
        )
        if profile is not None:
            if personalized:
                from app.services.pipeline import to_member_context

                context = to_member_context(profile, session, settings)
                parameters["search_profile"] = SearchProfile(
                    directions=context.directions,
                    keywords=list(profile.keywords or []),
                    exclusions=list(profile.negative_keywords or []),
                ).model_dump()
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


def rank_profile_papers(
    session: Session, ids: list[int], profile: SearchProfile,
    exclusion_aliases: dict[str, list[str]] | None = None,
) -> tuple[list[int], dict[str, str]]:
    if not ids:
        return [], {}
    papers = {p.id: p for p in session.scalars(select(Paper).where(Paper.id.in_(ids)))}
    ranked: list[tuple[int, int]] = []
    reasons: dict[str, str] = {}
    aliases = exclusion_aliases or {}

    def excluded(text: str, terms: list[str]) -> bool:
        return any(
            _keyword_hit(text, value)
            for term in terms
            for value in (term, *aliases.get(term, []))
        )

    for paper_id in ids:
        paper = papers.get(paper_id)
        if paper is None:
            continue
        text = f"{paper.title}\n{paper.abstract}".casefold()
        if excluded(text, profile.exclusions):
            continue
        directions = [
            direction for direction in profile.directions
            if not excluded(text, direction.excluded_topics)
        ]
        if profile.directions and not directions:
            continue
        hits = [word for word in profile.keywords if _keyword_hit(text, word)]
        score = len(hits)
        reason = "匹配已设置关键词 · " + "、".join(hits[:3]) if hits else ""
        for direction in directions:
            terms = list(dict.fromkeys([direction.name, *direction.keywords, *direction.methods]))
            found = [word for word in terms if _keyword_hit(text, word)]
            fit = len(found) * 4 + (2 if direction.relation_type == "primary" else 0)
            if found and fit > score:
                score = fit
                reason = f"匹配「{direction.name}」 · " + "、".join(found[:3])
        if reason:
            reasons[str(paper_id)] = reason
        ranked.append((paper_id, score))
    ranked.sort(key=lambda item: -item[1])
    return [paper for paper, _score in ranked], reasons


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
    profile_expansion: bool = False,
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
    pubmed = PubMedSource(
        api_key=settings.pubmed_api_key.get_secret_value(),
        email=settings.crossref_mailto,
    )
    if source == "semantic_scholar":
        # This endpoint accepts plain text, with no Boolean syntax.
        queries = [" ".join(primary_terms)] if mode == "all" else list(dict.fromkeys(primary_terms))
        if profile_expansion:
            extra = [
                next((word for word in group[1:] if word.isascii()), term)
                for group, term in zip(groups, primary_terms, strict=True)
            ]
            queries = list(dict.fromkeys([*queries, " ".join(extra)]))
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
            cache_key: dict[str, Any] = {
                "provider": "member-search:" + source,
                "query": query,
                "year": year,
            }
            if source == "openalex":
                cache_key["mode"] = (
                    "keyed" if settings.openalex_api_key.get_secret_value().strip() else "anonymous"
                )
            data = cached_query(
                session,
                cache_key,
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
    personalized = values.get("search_strategy") == "profile"
    profile = SearchProfile.model_validate(values.get("search_profile") or {})
    diagnostics: list[dict[str, Any]] = list(
        cast(list[dict[str, Any]], job.result.get("diagnostics") or [])
    )
    ids: list[int] = []
    online = values.get("mode") == "online"
    if online or personalized:
        try:
            if cached := cast(list[list[str]], job.result.get("groups")):
                groups = cached
            elif personalized and (profile.directions or profile.keywords):
                from app.services.llm_service import LlmService

                groups = LlmService(settings).profile_search_aliases(
                    keywords, profile.query_context()
                )
            else:
                groups = normalize_keywords(keywords, settings)
        except Exception as exc:
            diagnostics.append(
                {"source": "query_plan", "status": "original_terms", "reason": type(exc).__name__}
            )
    if online:
        sources = [str(source) for source in values.get("sources", [])]
        done_sources = set(cast(list[str], job.result.get("completed_sources") or []))
        ids = [int(value) for value in cast(list[int], job.result.get("paper_ids") or [])]
        for index, source in enumerate(sources):
            if source in done_sources:
                continue
            diagnostics = [row for row in diagnostics if row.get("source") != source]
            try:
                provider_result = search_provider(
                    session, settings, source, groups, mode, year=year,
                    **({"profile_expansion": True} if personalized else {}),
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
        for group in groups:
            alternatives: list[ColumnElement[bool]] = []
            for word in group:
                escaped = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                pattern = f"%{escaped}%"
                alternatives.extend((
                    Paper.title.ilike(pattern, escape="\\"),
                    Paper.abstract.ilike(pattern, escape="\\"),
                    Paper.doi.ilike(pattern, escape="\\"),
                ))
            conditions.append(or_(*alternatives))
        query = select(Paper.id).where(and_(*conditions) if mode == "all" else or_(*conditions))
        if year:
            query = query.where(func.extract("year", Paper.published_at) == year)
        if account_id is not None:
            query = query.where(readable_papers_filter(account_id))
        ids = list(
            session.scalars(query.order_by(Paper.published_at.desc(), Paper.id).limit(500))
        )
    reasons: dict[str, str] = {}
    if personalized:
        exclusions = list(dict.fromkeys([
            *profile.exclusions,
            *(word for direction in profile.directions for word in direction.excluded_topics),
        ]))
        translatable = [word for word in exclusions if re.search(r"[\u4e00-\u9fff]", word)][:24]
        aliases: dict[str, list[str]] = {}
        if ids and translatable:
            try:
                from app.services.llm_service import LlmService

                equivalents = LlmService(settings).profile_search_aliases(translatable, {})
                aliases = dict(zip(translatable, equivalents, strict=True))
            except Exception as exc:
                diagnostics.append({
                    "source": "profile_exclusions", "status": "original_terms",
                    "reason": type(exc).__name__,
                })
        ids, reasons = rank_profile_papers(session, ids, profile, aliases)
    return {
        "paper_ids": list(dict.fromkeys(ids)),
        "groups": groups,
        "diagnostics": diagnostics,
        "profile_matches": reasons,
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
    profile_matches = cast(dict[str, str], job.result.get("profile_matches") or {})
    for paper_id, payload in payloads.items():
        if reason := profile_matches.get(str(paper_id)):
            payload["profile_match_reason"] = reason
    return {
        "id": job.id,
        "status": job.status,
        "progress": job.progress,
        "error": job.error,
        "groups": job.result.get("groups", []),
        "diagnostics": job.result.get("diagnostics", []),
        "search_strategy": job.parameters.get("search_strategy", "keyword"),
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
