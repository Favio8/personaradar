from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    JobRun,
    MemberDigestRun,
    MemberProfile,
    MemberRecommendation,
    Paper,
    PaperMatch,
)
from app.services.direction_evidence import delivery_allowed, relevance_threshold
from app.services.exploration import (
    MATCH_TYPE_FOLLOW,
    explore_ratio_for,
    is_sparse,
    partition_matches,
    select_with_explore_slots,
)

CHANNEL_DIGEST = "digest"
CHANNEL_REALTIME = "realtime"


@dataclass(frozen=True, slots=True)
class AllocationResult:
    paper_ids: list[int]
    eligible_members: int
    covered_members: int
    no_match_members: int
    failed_members: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "eligible_members": self.eligible_members,
            "covered_members": self.covered_members,
            "no_match_members": self.no_match_members,
            "failed_members": self.failed_members,
            "unique_papers": len(self.paper_ids),
        }


def select_member_matches(
    matches: list[PaperMatch],
    pushed_paper_ids: set[int],
    limit: int,
) -> list[PaperMatch]:
    available = [match for match in matches if match.paper_id not in pushed_paper_ids]
    return sorted(available, key=lambda match: (-match.score, match.paper_id))[:limit]


def local_day_bounds(local_date: date, timezone_name: str) -> tuple[datetime, datetime]:
    """UTC half-open bounds [start, end) for a calendar day in the chat timezone."""
    try:
        zone = ZoneInfo(timezone_name)
    except Exception:
        zone = ZoneInfo("Asia/Shanghai")
    start_local = datetime.combine(local_date, time.min, tzinfo=zone)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def count_realtime_pushes_today(
    session: Session,
    member_profile_id: int,
    *,
    chat_id: str,
    local_date: date,
    timezone_name: str,
) -> int:
    start, end = local_day_bounds(local_date, timezone_name)
    return (
        session.scalar(
            select(func.count(MemberRecommendation.id)).where(
                MemberRecommendation.chat_id == chat_id,
                MemberRecommendation.member_profile_id == member_profile_id,
                MemberRecommendation.channel == CHANNEL_REALTIME,
                MemberRecommendation.status == "pushed",
                MemberRecommendation.pushed_at.is_not(None),
                MemberRecommendation.pushed_at >= start,
                MemberRecommendation.pushed_at < end,
            )
        )
        or 0
    )


def member_realtime_quota_remaining(
    session: Session,
    settings: Settings,
    member_profile_id: int,
    *,
    chat_id: str,
    local_date: date,
    timezone_name: str,
) -> int:
    limit = settings.realtime_max_per_member_per_day
    if limit <= 0:
        return 0
    used = count_realtime_pushes_today(
        session,
        member_profile_id,
        chat_id=chat_id,
        local_date=local_date,
        timezone_name=timezone_name,
    )
    return max(0, limit - used)


def _snapshot(profile: MemberProfile) -> dict[str, object]:
    return {
        "open_id": profile.open_id,
        "name": profile.name,
        "research_direction": profile.research_direction,
        "keywords": profile.keywords,
        "negative_keywords": profile.negative_keywords,
        "is_sparse": is_sparse(profile),
        "explore_ratio": explore_ratio_for(profile),
    }


def _digest_run(
    session: Session,
    job: JobRun,
    profile: MemberProfile,
    digest_date: date,
    settings: Settings | None = None,
) -> MemberDigestRun:
    run = session.scalar(
        select(MemberDigestRun).where(
            MemberDigestRun.job_id == job.id,
            MemberDigestRun.member_profile_id == profile.id,
        )
    )
    if run is None:
        snapshot = _snapshot(profile)
        if settings is not None and settings.research_direction_recommendations_enabled:
            from app.services.pipeline import to_member_context

            snapshot["member_context"] = to_member_context(profile, session, settings).model_dump()
        run = MemberDigestRun(
            job_id=job.id,
            member_profile_id=profile.id,
            digest_date=digest_date,
            profile_snapshot=snapshot,
        )
        session.add(run)
        session.flush()
    return run


def initialize_digest_runs(
    session: Session,
    job: JobRun,
    profiles: list[MemberProfile],
    digest_date: date,
    settings: Settings | None = None,
) -> list[MemberDigestRun]:
    runs = [_digest_run(session, job, profile, digest_date, settings) for profile in profiles]
    session.flush()
    return runs


def allocate_member_recommendations(
    session: Session,
    settings: Settings,
    job: JobRun,
    chat_id: str,
    profiles: list[MemberProfile],
    paper_ids: list[int],
    digest_date: date,
    explore_boost: float = 1.0,
    *,
    classic_only: bool = False,
) -> AllocationResult:
    if (
        settings.paper_discovery_enabled
        or settings.paper_review_gate_enabled
        or (settings.paper_classics_enabled and digest_date.weekday() == 0)
    ):
        from app.services.paper_classics import catalog_paper_ids

        paper_ids = list(
            dict.fromkeys(
                [
                    *paper_ids,
                    *catalog_paper_ids(
                        session,
                        profiles,
                        include_recent=settings.paper_discovery_enabled
                        or settings.paper_review_gate_enabled,
                        include_classic=settings.paper_classics_enabled
                        and digest_date.weekday() == 0,
                        lookback_days=settings.arxiv_lookback_days,
                    ),
                ]
            )
        )
    if not profiles or not paper_ids:
        return AllocationResult(
            paper_ids=[],
            eligible_members=len(profiles),
            covered_members=0,
            no_match_members=len(profiles),
        )

    selected_paper_ids: list[int] = []
    covered_members = 0
    no_match_members = 0
    now = datetime.now(UTC)

    profile_ids = [p.id for p in profiles]
    profiles_by_id = {p.id: p for p in profiles}

    # Batch 1: ensure digest runs for all profiles
    runs_by_profile: dict[int, MemberDigestRun] = {}
    for profile in profiles:
        runs_by_profile[profile.id] = _digest_run(session, job, profile, digest_date, settings)
    session.flush()

    # Boosted ranking scores are only a coarse query filter; raw evidence is
    # independently verified before review admission and member allocation.
    qualified = and_(
        PaperMatch.match_type.in_(("precise", MATCH_TYPE_FOLLOW)),
        PaperMatch.score >= relevance_threshold(settings),
    )
    all_matches = list(
        session.scalars(
            select(PaperMatch)
            .where(
                PaperMatch.member_profile_id.in_(profile_ids),
                PaperMatch.paper_id.in_(paper_ids),
                qualified,
            )
            .order_by(PaperMatch.member_profile_id, PaperMatch.score.desc(), PaperMatch.paper_id)
        )
    )
    from app.services.paper_discovery import recent_cutoff
    from app.services.paper_reviews import current_review

    papers = {
        paper.id: paper for paper in session.scalars(select(Paper).where(Paper.id.in_(paper_ids)))
    }
    reviews = (
        {paper.id: current_review(session, paper, settings) for paper in papers.values()}
        if settings.paper_review_enabled or settings.paper_review_gate_enabled
        else {}
    )
    evidence = {}
    if settings.research_direction_recommendations_enabled:
        from app.services.direction_evidence import evidence_for_matches

        evidence = evidence_for_matches(session, all_matches)
    all_matches = [
        match
        for match in all_matches
        if delivery_allowed(
            session,
            settings,
            profiles_by_id[match.member_profile_id],
            papers[match.paper_id],
            evidence.get(match.id, []),
            threshold=relevance_threshold(settings),
            combined_evidence=match.combined_evidence,
            chat_id=chat_id,
            require_review=False,
        )
    ]
    if settings.paper_review_enabled:
        from app.services.paper_reviews import enqueue_review

        requested: set[int] = set()
        for match in sorted(all_matches, key=lambda row: -row.score):
            if match.paper_id not in requested and reviews.get(match.paper_id) is None:
                enqueue_review(session, papers[match.paper_id], settings)
                requested.add(match.paper_id)
    if settings.paper_review_gate_enabled:
        all_matches = [match for match in all_matches if reviews.get(match.paper_id) is not None]
    matches_by_profile: dict[int, list[PaperMatch]] = {pid: [] for pid in profile_ids}
    for match in all_matches:
        matches_by_profile.setdefault(match.member_profile_id, []).append(match)

    # Seed papers the member explicitly provided are not "new discoveries"
    # (PRD 3.7). Search results / library views are unaffected.
    if settings.research_direction_recommendations_enabled:
        from app.services.research_directions import seed_paper_ids_by_open_id

        seeds = seed_paper_ids_by_open_id(
            session, {profile.open_id for profile in profiles}, paper_ids
        )
        for profile_id, profile_matches in matches_by_profile.items():
            open_id = profiles_by_id[profile_id].open_id
            blocked = seeds.get(open_id)
            if blocked:
                matches_by_profile[profile_id] = [
                    match for match in profile_matches if match.paper_id not in blocked
                ]

    # Batch 3: fetch all existing MemberRecommendations at once
    all_recommendations = list(
        session.scalars(
            select(MemberRecommendation).where(
                MemberRecommendation.chat_id == chat_id,
                MemberRecommendation.member_profile_id.in_(profile_ids),
                MemberRecommendation.paper_id.in_(paper_ids),
            )
        )
    )
    recs_by_key: dict[tuple[int, int], MemberRecommendation] = {}
    for rec in all_recommendations:
        recs_by_key[(rec.member_profile_id, rec.paper_id)] = rec

    # Process each profile using in-memory data
    for profile in profiles:
        matches = matches_by_profile.get(profile.id, [])
        pushed_paper_ids: set[int] = set()
        for match in matches:
            existing_rec = recs_by_key.get((profile.id, match.paper_id))
            if existing_rec is not None and existing_rec.status == "pushed":
                pushed_paper_ids.add(match.paper_id)

        available = [m for m in matches if m.paper_id not in pushed_paper_ids]
        classic_matches = []
        if settings.paper_classics_enabled:
            classic_matches = [
                match
                for match in available
                if match.paper_id in papers
                and papers[match.paper_id].published_at < recent_cutoff()
            ]
            available = [match for match in available if match not in classic_matches]
        if classic_only:
            available = []
        precise, explore = partition_matches(
            available,
            precise_threshold=settings.recommendation_threshold,
        )
        run = runs_by_profile[profile.id]
        snapshot = run.profile_snapshot or {}
        sparse = bool(snapshot.get("is_sparse", is_sparse(profiles_by_id[profile.id])))
        chosen = select_with_explore_slots(
            precise,
            explore,
            limit=min(3, settings.daily_max_papers_per_member),
            is_sparse_profile=sparse,
            boost=explore_boost,
            prefer_joint=settings.lab_recommendations_enabled,
            quality_scores={
                paper_id: review.quality_score if review is not None else None
                for paper_id, review in reviews.items()
            }
            if settings.paper_review_enabled
            else None,
        )
        chosen_ids = {match.paper_id for match in [*chosen, *classic_matches]}
        for (member_id, paper_id), previous in recs_by_key.items():
            if (
                member_id == profile.id
                and previous.job_id == job.id
                and previous.status == "selected"
                and paper_id not in chosen_ids
            ):
                previous.status = "skipped"
                if previous.content_lane == "classic":
                    from app.services.paper_classics import release_classic

                    release_classic(session, previous)
                previous.combined_evidence = {
                    **(previous.combined_evidence or {}),
                    "delivery_blocked_reason": "重新分配后原始相关性或推荐资格未通过",
                }
        run.candidate_count = len(matches)
        run.selected_count = len(chosen)
        run.status = "ready" if chosen else "no_match"
        run.finished_at = now
        if chosen:
            covered_members += 1
        else:
            no_match_members += 1

        for rank, match in enumerate(chosen, start=1):
            existing = recs_by_key.get((profile.id, match.paper_id))
            if existing is None:
                rec = MemberRecommendation(
                    digest_run_id=run.id,
                    job_id=job.id,
                    chat_id=chat_id,
                    member_profile_id=profile.id,
                    paper_id=match.paper_id,
                    score=match.score,
                    reason=match.reason,
                    direction_evidence=evidence.get(match.id, []),
                    combined_evidence=dict(match.combined_evidence or {}),
                    rank=rank,
                    channel=CHANNEL_DIGEST,
                )
                session.add(rec)
                recs_by_key[(profile.id, match.paper_id)] = rec
            else:
                existing.digest_run_id = run.id
                existing.job_id = job.id
                existing.chat_id = chat_id
                existing.score = match.score
                existing.reason = match.reason
                existing.direction_evidence = evidence.get(match.id, [])
                existing.combined_evidence = dict(match.combined_evidence or {})
                existing.rank = rank
                existing.channel = CHANNEL_DIGEST
                existing.status = "selected"
                existing.pushed_at = None
            if match.paper_id not in selected_paper_ids:
                selected_paper_ids.append(match.paper_id)
            recommendation = recs_by_key[(profile.id, match.paper_id)]
            recommendation.content_lane = "recent"
            if settings.paper_review_enabled or settings.paper_classics_enabled:
                recommendation.combined_evidence = {
                    **(recommendation.combined_evidence or {}),
                    "recommendation_match_type": match.match_type,
                }
            review = reviews.get(match.paper_id)
            recommendation.review_id = review.id if review is not None else None
        if settings.paper_classics_enabled:
            from app.services.paper_classics import reserve_classic

            classic_id = reserve_classic(
                session, settings, job, profile, chat_id, digest_date, classic_matches
            )
            classic_status = "selected" if classic_id is not None else "week_slot_unavailable"
            if not profile.classic_enabled:
                classic_status = "disabled"
            elif digest_date.weekday() != 0:
                classic_status = "not_monday"
            elif not classic_matches:
                classic_status = "no_eligible_ready_candidate"
            run.profile_snapshot = {
                **run.profile_snapshot,
                "classic": {
                    "status": classic_status,
                    "paper_id": classic_id,
                    "eligible_candidates": len(classic_matches),
                },
            }
            if classic_id is not None and classic_id not in selected_paper_ids:
                selected_paper_ids.append(classic_id)
            if classic_id is not None:
                run.selected_count += 1
                if not chosen:
                    run.status = "ready"
                    covered_members += 1
                    no_match_members -= 1

    session.flush()
    return AllocationResult(
        paper_ids=selected_paper_ids,
        eligible_members=len(profiles),
        covered_members=covered_members,
        no_match_members=no_match_members,
    )
