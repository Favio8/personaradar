"""Direction-driven catalog discovery with source provenance and venue checks."""

from __future__ import annotations

import calendar
import re
from dataclasses import asdict
from datetime import UTC, datetime
from itertools import zip_longest
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import JobRun, Paper
from app.schemas.llm import MemberContext
from app.services.discovery_ranking import cluster_member_contexts, select_lexical_shortlist
from app.services.follow_groups import group_follow_keys
from app.services.follow_service import follow_keys_by_open_id, normalize_venue
from app.services.llm_service import LlmService
from app.services.paper_budgets import cached_query, fingerprint, reserve_request
from app.services.sources.base import PaperCandidate
from app.services.sources.crossref import CrossrefSource
from app.services.sources.openalex import OpenAlexSource
from app.services.sources.semantic_scholar import SemanticScholarSource

CONFERENCES = frozenset(
    {
        "neurips",
        "cvpr",
        "iccv",
        "eccv",
        "iclr",
        "icml",
        "acl",
        "emnlp",
        "naacl",
        "aaai",
        "ijcai",
        "kdd",
        "sigir",
        "www",
        "mm",
    }
)


def catalog_analysis_key(paper: Paper, profile_signature: str, settings: Settings) -> str:
    from app.services.direction_evidence import RELEVANCE_POLICY_VERSION
    from app.services.paper_reviews import model_configuration, paper_input_hash

    return fingerprint(
        [
            paper_input_hash(paper),
            paper.authors,
            paper.venue_key,
            profile_signature,
            model_configuration(settings),
            RELEVANCE_POLICY_VERSION,
        ]
    )


def recent_cutoff(now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    return now.replace(
        year=now.year - 1, day=min(now.day, calendar.monthrange(now.year - 1, now.month)[1])
    )


def venue_evidence(candidate: PaperCandidate) -> dict[str, Any]:
    venue = str(candidate.raw.get("venue") or candidate.raw.get("journal_ref") or "").strip()
    key = normalize_venue(venue) if venue else ""
    acronyms = {name for name in CONFERENCES if re.search(r"\b" + name + r"\b", venue, re.I)}
    if key not in CONFERENCES and len(acronyms) == 1:
        key = next(iter(acronyms))
    precision = str(candidate.raw.get("date_precision") or "day")
    declared_years = {
        int(year)
        for year in re.findall(
            r"\b(?:19|20|21)\d{2}\b",
            venue + " " + str(candidate.raw.get("venue_year") or ""),
        )
    }
    publication_year = candidate.published_at.year if candidate.published_at else None
    year_matches = not declared_years or declared_years == {publication_year}
    verified = bool(
        venue
        and key in CONFERENCES
        and candidate.published_at
        and precision == "day"
        and year_matches
        and candidate.source != "arxiv"
        and not re.search(r"\bworkshops?\b|findings|研讨会", venue, re.I)
    )
    return {
        "key": key,
        "name": venue,
        "year": publication_year,
        "declared_years": sorted(declared_years),
        "year_matches_publication": year_matches,
        "status": "metadata_verified" if verified else "pending",
        "evidence_url": candidate.url,
        "provider": candidate.source,
        "venue_id": candidate.raw.get("venue_id"),
        "date_precision": precision,
        "label": "重点会议" if verified else "出处待核实",
    }


def candidate_payload(candidate: PaperCandidate) -> dict[str, Any]:
    result = asdict(candidate)
    result["published_at"] = candidate.published_at.isoformat() if candidate.published_at else None
    return result


def _cached_semantic(session: Session, settings: Settings, query: str) -> list[PaperCandidate]:
    def fetch() -> dict[str, Any]:
        reserve_request(session, "semantic_scholar", settings.openalex_daily_requests, utc=True)
        source = SemanticScholarSource(settings.semantic_scholar_api_key.get_secret_value())
        return {"papers": [candidate_payload(item) for item in source.search(query, 20)]}

    payload = cached_query(
        session,
        {"provider": "semantic_scholar", "query": query},
        fetch,
        hours=settings.paper_search_cache_hours,
    )
    results = []
    for data in payload.get("papers", []):
        data = dict(data)
        data["published_at"] = (
            datetime.fromisoformat(data["published_at"]) if data.get("published_at") else None
        )
        results.append(PaperCandidate(**data))
    return results


def plan_catalog_queries(
    session: Session,
    settings: Settings,
    contexts: list[MemberContext],
) -> tuple[dict[str, list[str]], list[MemberContext], list[dict[str, Any]]]:
    from app.services.paper_reviews import model_configuration
    from app.services.pipeline import terms_from_context

    plans: list[tuple[list[str], list[str]]] = []
    ranking_contexts: list[MemberContext] = []
    diagnostics: list[dict[str, Any]] = []
    clusters = cluster_member_contexts(
        contexts, max_clusters=settings.discovery_max_search_clusters
    )
    for cluster in clusters:
        members = list(cluster.members)
        fallback = [
            term
            for context in members
            for term in terms_from_context(context)
            if re.search(r"[A-Za-z]{3,}", term) and not re.search(r"[\u4e00-\u9fff]", term)
        ]

        def translate(cluster_members: list[MemberContext] = members) -> dict[str, Any]:
            return {"terms": LlmService(settings).generate_search_terms(cluster_members)}

        try:
            planned = cached_query(
                session,
                {
                    "provider": "catalog_query_plan",
                    "version": 1,
                    "profiles": [member.model_dump() for member in members],
                    "model": model_configuration(settings),
                },
                translate,
                hours=settings.paper_search_cache_hours,
            )
            terms = [
                str(term).strip()
                for term in planned.get("terms", [])
                if re.search(r"[A-Za-z]{3,}", str(term))
                and not re.search(r"[\u4e00-\u9fff]", str(term))
            ]
        except Exception as exc:
            terms = fallback
            diagnostics.append({"provider": "query_plan", "reason": type(exc).__name__})
        terms = list(dict.fromkeys(terms))[:3]
        if not terms:
            diagnostics.append({"provider": "query_plan", "reason": "no_english_query"})
            continue
        scope = [member.open_id for member in members]
        plans.append((terms, scope))
        ranking_contexts.append(
            members[0].model_copy(
                update={
                    "research_direction": " ".join(
                        member.research_direction or "" for member in members
                    ),
                    "keywords": list(
                        dict.fromkeys(
                            [*terms, *[word for member in members for word in member.keywords]]
                        )
                    ),
                }
            )
        )
    queries: dict[str, list[str]] = {}
    for position in range(3):
        for terms, scope in plans:
            if position < len(terms):
                query = terms[position][:250]
                queries[query] = list(dict.fromkeys([*queries.get(query, []), *scope]))
    return (
        dict(list(queries.items())[: settings.discovery_max_search_clusters]),
        ranking_contexts,
        diagnostics,
    )


def rank_catalog_candidates(
    papers: list[PaperCandidate],
    contexts: list[MemberContext],
    settings: Settings,
) -> list[PaperCandidate]:
    lanes: list[list[PaperCandidate]] = []
    for lane in ("recent", "classic"):
        selected, _, _ = select_lexical_shortlist(
            [paper for paper in papers if paper.raw.get("discovery_lane") == lane],
            contexts,
            min_per_member=settings.discovery_min_per_member,
            limit=settings.arxiv_rss_max_candidates,
        )
        lanes.append(selected)
    ranked: list[PaperCandidate] = []
    for pair in zip_longest(*lanes):
        ranked.extend(paper for paper in pair if paper is not None)
    return ranked[: settings.arxiv_rss_max_candidates]


def collect_catalog(
    session: Session, settings: Settings, job: JobRun
) -> tuple[list[PaperCandidate], list[dict[str, Any]]]:
    from app.services.member_chats import profiles_for_chat
    from app.services.pipeline import to_member_context

    profiles = profiles_for_chat(session, job.chat_id) if job.chat_id else []
    contexts = [to_member_context(profile, session, settings) for profile in profiles]
    queries, ranking_contexts, diagnostics = plan_catalog_queries(session, settings, contexts)
    venues: dict[str, str] = {}
    for keys in follow_keys_by_open_id(session, [context.open_id for context in contexts]).values():
        venues.update(keys.venue_names)
    if job.chat_id:
        venues.update(group_follow_keys(session, job.chat_id).venue_names)
    cutoff, now = recent_cutoff(), datetime.now(UTC)
    collected: dict[tuple[str, str], PaperCandidate] = {}

    def remember(items: list[PaperCandidate], scope: list[str]) -> None:
        for candidate in items:
            published = candidate.published_at
            if published is None or published > now:
                continue
            venue = venue_evidence(candidate)
            candidate.raw["venue_evidence"] = venue
            candidate.raw["discovery_lane"] = "classic" if published < cutoff else "recent"
            candidate.raw["discovery_scope"] = scope
            candidate.raw.setdefault("citation_provider", candidate.source)
            candidate.raw.setdefault("fetched_at", now.isoformat())
            if published < cutoff or venue["status"] == "metadata_verified":
                identity = (candidate.source, candidate.external_id)
                previous = collected.get(identity)
                if previous is not None:
                    previous_scope = previous.raw.get("discovery_scope")
                    candidate.raw["discovery_scope"] = list(
                        dict.fromkeys(
                            [
                                *(previous_scope if isinstance(previous_scope, list) else []),
                                *scope,
                            ]
                        )
                    )
                collected[identity] = candidate

    for query, scope in list(queries.items())[: settings.discovery_max_search_clusters]:
        session.refresh(job)
        if job.status not in {"pending", "running"}:
            from app.services.jobs import JobCancelledError

            raise JobCancelledError("Paper discovery was cancelled")
        for classic in (False, True):
            try:
                openalex_source = OpenAlexSource(session, settings)
                hits = openalex_source.query(
                    query,
                    since=None if classic else cutoff,
                    before=cutoff if classic else now,
                    classics=classic,
                )
                remember(hits, scope)
                diagnostics.append(
                    {"provider": "openalex", "query": query, "classic": classic, "count": len(hits)}
                )
            except Exception as exc:
                diagnostics.append(
                    {
                        "provider": "openalex",
                        "query": query,
                        "reason": getattr(exc, "code", type(exc).__name__),
                    }
                )
        try:
            hits = _cached_semantic(session, settings, query)
            remember(hits, scope)
        except Exception as exc:
            diagnostics.append(
                {"provider": "semantic_scholar", "reason": getattr(exc, "code", type(exc).__name__)}
            )
    crossref_source = CrossrefSource(settings.crossref_mailto)
    for venue in list(venues.values())[: settings.member_follow_max_venues_per_member]:

        def fetch_venue(name: str = venue) -> dict[str, Any]:
            reserve_request(
                session, "crossref_discovery", settings.openalex_daily_requests, utc=True
            )
            return {
                "papers": [
                    candidate_payload(item)
                    for item in crossref_source.search_venue(name, cutoff, max_results=20)
                ]
            }

        try:
            payload = cached_query(
                session,
                {"provider": "crossref", "venue": venue, "cutoff": cutoff.date().isoformat()},
                fetch_venue,
                hours=settings.paper_search_cache_hours,
            )
            for data in payload.get("papers", []):
                item = dict(data)
                item["published_at"] = (
                    datetime.fromisoformat(item["published_at"])
                    if item.get("published_at")
                    else None
                )
                candidate = PaperCandidate(**item)
                if normalize_venue(str(candidate.raw.get("venue") or "")) == normalize_venue(venue):
                    remember([candidate], [context.open_id for context in contexts])
        except Exception as exc:
            diagnostics.append({"provider": "crossref", "reason": type(exc).__name__})
    if settings.paper_search_tencent_enabled:
        search_limit = settings.paper_search_tencent_task_calls or None
        for query in list(queries)[:search_limit]:
            try:
                links = supplement_search(
                    session,
                    settings,
                    "paper_discovery",
                    job.id,
                    1,
                    query + " conference paper project code",
                )
                diagnostics.append({"provider": "tencent", "query": query, "results": links})
                for hit in links:
                    resolved_candidate = resolve_search_hit(session, settings, hit)
                    if resolved_candidate is not None:
                        remember([resolved_candidate], queries[query])
            except Exception as exc:
                diagnostics.append(
                    {"provider": "tencent", "reason": getattr(exc, "reason", type(exc).__name__)}
                )
    from app.services.paper_classics import curated_classic_ids

    for paper in session.scalars(select(Paper).where(Paper.id.in_(curated_classic_ids(session)))):
        remember(
            [
                PaperCandidate(
                    source=paper.source,
                    external_id=paper.external_id,
                    title=paper.title,
                    authors=paper.authors,
                    abstract=paper.abstract,
                    url=paper.url,
                    pdf_url=paper.pdf_url,
                    doi=paper.doi,
                    categories=paper.categories,
                    published_at=paper.published_at,
                    raw={**(paper.raw or {}), "classic_seed": True},
                )
            ],
            [context.open_id for context in contexts],
        )
    return rank_catalog_candidates(
        list(collected.values()), ranking_contexts, settings
    ), diagnostics


def resolve_search_hit(
    session: Session, settings: Settings, hit: dict[str, Any]
) -> PaperCandidate | None:
    from urllib.parse import unquote

    url = str(hit.get("url") or "")
    arxiv = re.search(r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5}(?:v\d+)?)", url)
    doi = re.search(r"doi\.org/(10\.[^?#\s]+)", unquote(url))
    identifier = "ARXIV:" + arxiv[1] if arxiv else "DOI:" + doi[1] if doi else None
    if identifier is None:
        return None

    def fetch() -> dict[str, Any]:
        reserve_request(session, "semantic_scholar", settings.openalex_daily_requests, utc=True)
        candidate = SemanticScholarSource(
            settings.semantic_scholar_api_key.get_secret_value()
        ).lookup(identifier)
        return {"paper": candidate_payload(candidate) if candidate else None}

    payload = cached_query(session, {"provider": "semantic_lookup", "id": identifier}, fetch)
    if not payload.get("paper"):
        return None
    data = dict(payload["paper"])
    data["published_at"] = (
        datetime.fromisoformat(data["published_at"]) if data.get("published_at") else None
    )
    result = PaperCandidate(**data)
    result.raw["search_evidence"] = {
        "provider": "tencent",
        "url": url,
        "checked_at": datetime.now(UTC).isoformat(),
    }
    return result


def supplement_search(
    session: Session,
    settings: Settings,
    scope_kind: str,
    scope_id: str,
    generation: int,
    query: str,
) -> list[dict[str, Any]]:
    from app.services.tencent_search import TencentSearchService
    from app.services.topic_search_runtime import SearchRuntime

    def fetch() -> dict[str, Any]:
        runtime = SearchRuntime()
        runtime.settings = settings
        return TencentSearchService(session, settings).search(
            scope_kind=scope_kind,
            scope_id=scope_id,
            generation=generation,
            query=query,
            topic=query,
            kind="web",
            runtime=runtime,
        )

    result = cached_query(
        session,
        {"provider": "tencent_paper", "query": query},
        fetch,
        hours=settings.paper_search_cache_hours,
    )
    return [
        {
            **hit,
            "search_receipt_id": result.get("receipt_id"),
            "search_cache_reused": bool(result.get("cache_reused") or result.get("reused")),
        }
        for hit in result.get("results") or []
    ]


def citations(paper: Paper) -> list[dict[str, Any]]:
    raw: dict[str, Any] = dict(paper.raw or {})
    by_provider: dict[str, dict[str, Any]] = {}
    providers = dict(raw.get("providers") or {})
    providers.setdefault(str(raw.get("citation_provider") or paper.source), raw)
    for provider, metadata in providers.items():
        value = metadata.get("citation_count")
        if isinstance(value, (int, float)) and value >= 0:
            actual_provider = str(metadata.get("citation_provider") or provider)
            row = {
                "provider": actual_provider,
                "count": int(value),
                "fetched_at": metadata.get("fetched_at"),
            }
            previous = by_provider.get(actual_provider)
            if previous is None or str(row["fetched_at"] or "") > str(previous["fetched_at"] or ""):
                by_provider[actual_provider] = row
    rows = list(by_provider.values())
    rows.sort(
        key=lambda row: (row["provider"] != "openalex", row["provider"] != "semantic_scholar")
    )
    return rows
