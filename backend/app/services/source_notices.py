"""Record and apply known source corrections and withdrawals."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.db.models import HotObservation, NewsItem, NewsMatch, SourceNotice


def record_source_notice(
    session: Session,
    *,
    provider: str,
    external_kind: str,
    external_id: str,
    action: str,
    reason: str,
    reference_url: str | None,
    actor_key: str,
    content_hash: str | None = None,
) -> SourceNotice:
    if action not in {"corrected", "withdrawn"}:
        raise ValueError("action must be corrected or withdrawn")
    if external_kind not in {"item", "story"}:
        raise ValueError("external_kind must be item or story")
    existing = session.scalar(
        select(SourceNotice).where(
            SourceNotice.provider == provider,
            SourceNotice.external_kind == external_kind,
            SourceNotice.external_id == external_id,
        )
    )
    if existing is None:
        existing = SourceNotice(
            provider=provider,
            external_kind=external_kind,
            external_id=external_id,
            action=action,
            reason=reason,
            reference_url=reference_url,
            actor_key=actor_key,
            content_hash=content_hash,
        )
        session.add(existing)
    else:
        existing.action = action
        existing.reason = reason
        existing.reference_url = reference_url
        existing.actor_key = actor_key
        existing.content_hash = content_hash
        existing.updated_at = datetime.now(UTC)
    session.flush()
    if provider == "aihot" and external_kind == "item":
        apply_news_notice(session, existing)
    return existing


def apply_news_notice(session: Session, notice: SourceNotice) -> int:
    rows = list(
        session.scalars(
            select(NewsItem).where(
                NewsItem.raw["provider_item_id"].astext == notice.external_id,
                NewsItem.raw["provider"].astext == notice.provider,
            )
        )
    )
    changed = 0
    for item in rows:
        raw = dict(item.raw or {})
        raw["evidence_status"] = "withdrawn" if notice.action == "withdrawn" else "changed"
        raw["correction_pending"] = notice.action == "corrected"
        if notice.action == "withdrawn":
            item.summary = ""
            item.summary_zh = ""
            item.hot_processed_hash = None
            raw["withdrawn"] = True
        elif notice.action == "corrected":
            item.summary_zh = ""
            item.hot_processed_hash = None
        item.raw = raw
        session.execute(delete(NewsMatch).where(NewsMatch.news_item_id == item.id))
        session.execute(
            update(HotObservation)
            .where(HotObservation.news_item_id == item.id)
            .values(eligible=False)
        )
        changed += 1
    return changed


def apply_ingested_notice(session: Session, item: NewsItem, fetched_at: datetime | None) -> None:
    """A refresh cannot revive withdrawn evidence or validate a pre-correction cache."""
    raw = dict(item.raw or {})
    if raw.get("provider") != "aihot":
        return
    notice = notice_for(session, "aihot", "item", str(raw.get("provider_item_id") or ""))
    status = evidence_status(notice, content_hash=item.content_hash, fetched_at=fetched_at)
    raw.update(
        evidence_status=status,
        withdrawn=status == "withdrawn",
        correction_pending=status == "changed",
    )
    if fetched_at is not None:
        raw["fetched_at"] = fetched_at.isoformat()
    item.raw = raw
    if status != "valid":
        item.summary_zh = ""
        if status == "withdrawn":
            item.summary = ""


def notice_for(
    session: Session, provider: str, external_kind: str, external_id: str
) -> SourceNotice | None:
    if not external_id:
        return None
    return session.scalar(
        select(SourceNotice).where(
            SourceNotice.provider == provider,
            SourceNotice.external_kind == external_kind,
            SourceNotice.external_id == external_id,
        )
    )


def evidence_status(
    notice: SourceNotice | None,
    *,
    content_hash: str | None,
    fetched_at: datetime | None,
) -> str:
    if notice is None:
        return "valid"
    if notice.action == "withdrawn":
        return "withdrawn"
    if notice.content_hash and content_hash and notice.content_hash == content_hash:
        return "valid"
    if notice.content_hash and content_hash and notice.content_hash != content_hash:
        return "changed"
    if fetched_at is not None and notice.updated_at is not None and fetched_at >= notice.updated_at:
        return "valid"
    return "changed"


def project_sources(session: Session, sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from app.services.aihot import _parse_dt

    identities = [
        (
            str(s.get("provider") or ""),
            "story" if s.get("provider_story_id") else "item",
            str(s.get("provider_story_id") or s.get("provider_item_id") or ""),
        )
        for s in sources
    ]
    ids = {identity[2] for identity in identities if identity[2]}
    notices: list[SourceNotice] = (
        list(session.scalars(select(SourceNotice).where(SourceNotice.external_id.in_(ids))))
        if ids
        else []
    )
    by_key = {(n.provider, n.external_kind, n.external_id): n for n in notices}
    projected = []
    for source, identity in zip(sources, identities, strict=True):
        row = dict(source)
        status = evidence_status(
            by_key.get(identity),
            content_hash=row.get("content_hash"),
            fetched_at=_parse_dt(str(row.get("fetched_at") or "")),
        )
        row["evidence_status"] = status
        if status != "valid":
            row.update(citable=False, content="", recommendation_reason="", related_reports=[])
        projected.append(row)
    return projected
