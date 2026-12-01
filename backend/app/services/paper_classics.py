"""Independent, transactionally reserved member-by-chat weekly classic slots."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import FeishuChat, JobRun, MemberProfile, MemberRecommendation, Paper, PaperMatch
from app.db.models_lab_directions import LabDirection, LabDirectionMaterial
from app.db.models_paper_insights import PaperClassicSlot, PaperReviewTask
from app.services.paper_discovery import citations, recent_cutoff
from app.services.paper_reviews import current_review


def curated_classic_ids(session: Session) -> set[int]:
    return set(
        session.scalars(
            select(LabDirectionMaterial.paper_id)
            .join(
                LabDirection,
                LabDirection.id == LabDirectionMaterial.direction_id,
            )
            .where(
                LabDirection.status == "active",
                LabDirectionMaterial.removed_at.is_(None),
                LabDirectionMaterial.paper_id.is_not(None),
                or_(
                    LabDirectionMaterial.tags.contains(["经典"]),
                    LabDirectionMaterial.tags.contains(["代表论文"]),
                ),
            )
        )
    )


def catalog_paper_ids(
    session: Session,
    profiles: list[MemberProfile],
    *,
    include_recent: bool = False,
    include_classic: bool = True,
    lookback_days: int = 7,
) -> list[int]:
    conditions = []
    if include_classic:
        conditions.append(Paper.published_at < recent_cutoff())
    if include_recent:
        conditions.append(
            or_(
                and_(
                    Paper.raw["discovery_lane"].astext == "recent",
                    Paper.published_at >= recent_cutoff(),
                ),
                and_(
                    Paper.published_at >= datetime.now(UTC) - timedelta(days=lookback_days),
                    PaperReviewTask.status == "ready",
                ),
            )
        )
    return list(
        session.scalars(
            select(PaperMatch.paper_id)
            .join(Paper, Paper.id == PaperMatch.paper_id)
            .outerjoin(PaperReviewTask, PaperReviewTask.paper_id == Paper.id)
            .where(
                PaperMatch.member_profile_id.in_([profile.id for profile in profiles]),
                or_(*conditions),
            )
            .distinct()
            .limit(200)
        )
    )


def reserve_classic(
    session: Session,
    settings: Settings,
    job: JobRun,
    profile: MemberProfile,
    chat_id: str,
    digest_date: date,
    matches: list[PaperMatch],
) -> int | None:
    if (
        not settings.paper_classics_enabled
        or digest_date.weekday() != 0
        or not profile.classic_enabled
    ):
        return None
    week = digest_date - timedelta(days=digest_date.weekday())
    session.execute(
        insert(PaperClassicSlot)
        .values(
            chat_id=chat_id,
            member_profile_id=profile.id,
            week=week,
            status="reserved",
        )
        .on_conflict_do_nothing(constraint="uq_paper_classic_week")
    )
    slot = session.scalar(
        select(PaperClassicSlot)
        .where(
            PaperClassicSlot.chat_id == chat_id,
            PaperClassicSlot.member_profile_id == profile.id,
            PaperClassicSlot.week == week,
        )
        .with_for_update()
    )
    assert slot is not None
    previous = (
        session.get(MemberRecommendation, slot.recommendation_id)
        if slot.recommendation_id
        else None
    )
    if previous is not None and previous.status == "pushed":
        slot.status = "sent"
        return None
    if previous is not None and previous.job_id != job.id:
        owner = session.get(JobRun, previous.job_id) if previous.job_id else None
        if (
            slot.status != "released"
            and owner is not None
            and owner.status not in {"failed", "cancelled"}
        ):
            return None
        previous.status = "skipped"
    papers = {
        paper.id: paper
        for paper in session.scalars(
            select(Paper).where(Paper.id.in_([match.paper_id for match in matches]))
        )
    }
    existing = {
        rec.paper_id: rec
        for rec in session.scalars(
            select(MemberRecommendation).where(
                MemberRecommendation.chat_id == chat_id,
                MemberRecommendation.member_profile_id == profile.id,
                MemberRecommendation.paper_id.in_(list(papers)),
            )
        )
    }
    choices: list[tuple[PaperMatch, Any, float]] = []
    from app.services.direction_evidence import delivery_allowed, evidence_for_matches

    snapshots = evidence_for_matches(session, matches)
    curated = curated_classic_ids(session)
    for match in matches:
        paper = papers.get(match.paper_id)
        rec = existing.get(match.paper_id)
        if (
            paper is None
            or paper.published_at >= recent_cutoff()
            or (rec is not None and rec.status == "pushed")
        ):
            continue
        review = current_review(session, paper, settings)
        if review is None or not delivery_allowed(
            session,
            settings,
            profile,
            paper,
            snapshots.get(match.id, []),
            combined_evidence=match.combined_evidence,
            chat_id=chat_id,
        ):
            continue
        rows = citations(paper)
        count = rows[0]["count"] if rows else 0
        if count <= 0 and paper.id not in curated:
            continue
        age = max(1, (datetime.now(UTC) - paper.published_at).days / 365.25)
        choices.append((match, review, count / age))
    choices.sort(
        key=lambda pair: (
            -int((pair[0].combined_evidence or {}).get("match_class") == "joint"),
            -(pair[0].score // 5),
            -(
                pair[1].quality_score
                if pair[1] is not None and pair[1].quality_score is not None
                else -1
            ),
            -pair[2],
            -pair[0].score,
            pair[0].paper_id,
        )
    )
    if previous is not None and previous.job_id == job.id:
        choices.sort(key=lambda pair: pair[0].paper_id != previous.paper_id)
    if not choices:
        slot.status = "released"
        return None
    match, review, _ = choices[0]
    rec = existing.get(match.paper_id)
    if rec is None:
        rec = MemberRecommendation(
            chat_id=chat_id,
            member_profile_id=profile.id,
            paper_id=match.paper_id,
            score=match.score,
            reason=match.reason,
            rank=1,
            channel="digest",
        )
        session.add(rec)
    rec.job_id = job.id
    rec.content_lane = "classic"
    rec.classic_week = week
    rec.review_id = review.id if review is not None else None
    rec.status = "selected"
    rec.combined_evidence = {
        **(match.combined_evidence or {}),
        "classic_week": week.isoformat(),
        "classic_job_id": job.id,
        "recommendation_match_type": match.match_type,
    }
    session.flush()
    slot.recommendation_id = rec.id
    slot.status = "reserved"
    return match.paper_id


def classic_delivery_allowed(
    session: Session,
    profile: MemberProfile,
    paper: Paper,
    chat_id: str | None,
    evidence: dict[str, Any],
    *,
    now: datetime | None = None,
) -> bool:
    if not profile.classic_enabled or not chat_id:
        return False
    if paper.published_at >= recent_cutoff():
        return False
    try:
        week = date.fromisoformat(str(evidence["classic_week"]))
    except (ValueError, KeyError):
        return False
    chat = session.scalar(select(FeishuChat).where(FeishuChat.chat_id == chat_id))
    if chat is None:
        return False
    local_now = (now or datetime.now(UTC)).astimezone(ZoneInfo(chat.timezone))
    if local_now.date() != week or local_now.time().replace(tzinfo=None) < chat.push_time:
        return False
    return (
        session.scalar(
            select(PaperClassicSlot.id)
            .join(
                MemberRecommendation,
                MemberRecommendation.id == PaperClassicSlot.recommendation_id,
            )
            .where(
                PaperClassicSlot.chat_id == chat_id,
                PaperClassicSlot.member_profile_id == profile.id,
                PaperClassicSlot.week == week,
                PaperClassicSlot.status == "reserved",
                MemberRecommendation.paper_id == paper.id,
                MemberRecommendation.job_id == evidence.get("classic_job_id"),
                MemberRecommendation.status == "selected",
            )
        )
        is not None
    )


def mark_classic_sent(session: Session, recommendation: MemberRecommendation) -> None:
    if recommendation.content_lane == "classic":
        session.execute(
            update(PaperClassicSlot)
            .where(PaperClassicSlot.recommendation_id == recommendation.id)
            .values(status="sent")
        )


def release_classic(session: Session, recommendation: MemberRecommendation) -> None:
    session.execute(
        update(PaperClassicSlot)
        .where(
            PaperClassicSlot.recommendation_id == recommendation.id,
            PaperClassicSlot.status == "reserved",
        )
        .values(status="released")
    )
    recommendation.status = "skipped"
