"""Canonical paper ingestion with retained source metadata and transaction locks."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote

from sqlalchemy import ColumnElement, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import Paper
from app.db.models_paper_insights import PaperIdentifier
from app.services.follow_service import extract_venue_key, normalize_authors
from app.services.lab_materials import arxiv_id_from_url, normalize_arxiv
from app.services.sources.base import PaperCandidate


class PaperIdentityConflict(ValueError):
    pass


def normalized_doi(value: str | None) -> str | None:
    value = unquote(value or "")
    value = re.sub(
        r"^(?:https?://(?:dx\.)?doi\.org/|doi:)\s*", "", (value or "").strip(), flags=re.I
    )
    return value.rstrip(".").casefold() or None


def candidate_identifiers(candidate: PaperCandidate) -> list[tuple[str, str]]:
    keys = {(candidate.source, candidate.external_id.strip())}
    doi = normalized_doi(candidate.doi)
    if doi:
        keys.add(("doi", doi))
    arxiv_values = [candidate.external_id] if candidate.source == "arxiv" else []
    external_ids = candidate.raw.get("external_ids")
    if isinstance(external_ids, dict) and external_ids.get("ArXiv"):
        arxiv_values.append(str(external_ids["ArXiv"]))
    for url in (candidate.url, candidate.pdf_url or ""):
        arxiv = arxiv_id_from_url(url)
        if arxiv:
            arxiv_values.append(arxiv)
    arxiv_ids = {normalize_arxiv(value) for value in arxiv_values}
    arxiv_ids.discard(None)
    if len(arxiv_ids) > 1:
        raise PaperIdentityConflict("identity_conflict，论文元数据包含不同 arXiv 标识")
    keys.update(("arxiv", value) for value in arxiv_ids if value is not None)
    return sorted((kind, value) for kind, value in keys if value)


def persist_candidate(
    session: Session, candidate: PaperCandidate, *, manual_origin: bool = False
) -> Paper:
    if len(candidate.external_id) > 128 or len(normalized_doi(candidate.doi) or "") > 128:
        raise PaperIdentityConflict("论文标识超出当前存储范围，需要核对")
    if candidate.published_at is not None and candidate.published_at.tzinfo is None:
        candidate = replace(candidate, published_at=candidate.published_at.replace(tzinfo=UTC))
    keys = candidate_identifiers(candidate)
    for kind, value in keys:
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"paper:{kind}:{value}"},
        )
    conditions = [
        (PaperIdentifier.kind == kind) & (PaperIdentifier.value == value) for kind, value in keys
    ]
    owners = set(session.scalars(select(PaperIdentifier.paper_id).where(or_(*conditions))))
    legacy: list[ColumnElement[bool]] = [
        (Paper.source == candidate.source) & (Paper.external_id == candidate.external_id)
    ]
    doi = normalized_doi(candidate.doi)
    if doi:
        legacy.append(
            func.lower(
                func.regexp_replace(Paper.doi, r"^(https?://(dx\.)?doi\.org/|doi:)", "", "i")
            )
            == doi
        )
    arxiv_keys = [value for kind, value in keys if kind == "arxiv"]
    if arxiv_keys:
        legacy.append(
            (Paper.source == "arxiv")
            & func.regexp_replace(Paper.external_id, r"v[0-9]+$", "").in_(arxiv_keys)
        )
    owners.update(session.scalars(select(Paper.id).where(or_(*legacy))))
    if len(owners) > 1:
        raise PaperIdentityConflict("identity_conflict，既有论文身份对应多行，需要核对")
    paper = session.get(Paper, next(iter(owners))) if owners else None
    created = paper is None
    now = datetime.now(UTC)
    if paper is None:
        paper = Paper(
            source=candidate.source,
            external_id=candidate.external_id,
            title=candidate.title,
            authors=candidate.authors,
            abstract=candidate.abstract,
            url=candidate.url,
            pdf_url=candidate.pdf_url,
            doi=doi,
            categories=candidate.categories,
            published_at=candidate.published_at or now,
            raw={},
        )
        session.add(paper)
        session.flush()
    raw: dict[str, Any] = dict(paper.raw or {})
    if not manual_origin:
        raw["manual_only"] = False
    elif created:
        raw["manual_only"] = True
    incoming_version = (
        re.search(r"v(\d+)$", candidate.external_id) if candidate.source == "arxiv" else None
    )
    old_version = re.search(r"v(\d+)$", paper.external_id) if paper.source == "arxiv" else None
    current_version = int(raw.get("arxiv_version") or (old_version[1] if old_version else 0))
    older_version = incoming_version is not None and int(incoming_version[1]) < current_version
    providers = dict(raw.get("providers") or {})
    provider_data = {
        "external_id": candidate.external_id,
        "fetched_at": now.isoformat(),
        "published_at": candidate.published_at.isoformat() if candidate.published_at else None,
        "url": candidate.url,
        "doi": doi,
        **{key: value for key, value in candidate.raw.items() if key != "providers"},
    }
    # A provider can enrich citations or venue while still linking an older preprint.
    providers[candidate.source] = provider_data
    updates = {key: value for key, value in candidate.raw.items() if value is not None}
    if older_version:
        for field in (
            "arxiv_version",
            "id",
            "updated",
            "published",
            "title",
            "summary",
            "comment",
            "journal_ref",
        ):
            updates.pop(field, None)
    previous_venue = raw.get("venue_evidence")
    incoming_venue = updates.get("venue_evidence")
    if (
        isinstance(previous_venue, dict)
        and previous_venue.get("status") == "metadata_verified"
        and not (
            isinstance(incoming_venue, dict) and incoming_venue.get("status") == "metadata_verified"
        )
    ):
        for field in ("venue_evidence", "venue", "journal_ref", "discovery_lane"):
            updates.pop(field, None)
    raw.update(updates)
    raw["providers"] = providers
    if candidate.published_at is not None:
        venue_data = candidate.raw.get("venue_evidence")
        if isinstance(venue_data, dict) and venue_data.get("status") == "metadata_verified":
            if paper.source == "arxiv" and not raw.get("venue_published_at"):
                raw["preprint_published_at"] = paper.published_at.isoformat()
            raw["venue_published_at"] = candidate.published_at.isoformat()
            paper.published_at = candidate.published_at
        elif not raw.get("venue_published_at") and not older_version:
            paper.published_at = candidate.published_at
        raw["publication_date_unknown"] = False
    elif not owners:
        raw["publication_date_unknown"] = True
    paper.raw = raw
    paper.doi = paper.doi or doi
    preferred = not older_version and (
        candidate.source == paper.source or candidate.source == "arxiv"
    )
    paper.pdf_url = (candidate.pdf_url if preferred else None) or paper.pdf_url or candidate.pdf_url
    paper.abstract = (
        (candidate.abstract if preferred else "") or paper.abstract or candidate.abstract
    )
    if preferred and candidate.title:
        paper.title = candidate.title
        paper.url = candidate.url
        if candidate.source == "arxiv":
            raw["arxiv_version"] = int(incoming_version[1]) if incoming_version else current_version
            if paper.source == "arxiv":
                paper.external_id = candidate.external_id
        paper.raw = dict(raw)
    paper.authors = paper.authors or candidate.authors
    paper.authors_norm = normalize_authors(paper.authors)
    paper.venue_key = extract_venue_key(raw) or paper.venue_key
    for kind, value in keys:
        session.execute(
            insert(PaperIdentifier)
            .values(paper_id=paper.id, kind=kind, value=value)
            .on_conflict_do_nothing(constraint="uq_paper_identifier")
        )
    session.flush()
    from app.services.paper_reviews import invalidate_changed_review

    invalidate_changed_review(session, paper)
    return paper
