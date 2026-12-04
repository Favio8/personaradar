"""Snapshot matching evidence and recheck current delivery restrictions."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import MemberProfile, Paper, PaperMatch
from app.db.models_research_directions import PaperMatchDirection, ResearchDirectionVersion
from app.services.profile_learning import build_context_keywords

RELEVANCE_POLICY_VERSION = "high-relevance-v1"


def relevance_threshold(settings: Settings, *, realtime: bool = False) -> int:
    if realtime:
        return max(80, settings.realtime_push_threshold)
    return max(65, settings.recommendation_threshold)


def raw_relevance_score(evidence: dict[str, Any] | None) -> int | None:
    if not evidence or "personal_score" not in evidence:
        return None
    return max(
        [int(evidence.get("personal_score") or 0)]
        + [int(hit.get("score") or 0) for hit in evidence.get("lab_hits") or []]
    )


def relevance_check(
    session: Session,
    settings: Settings,
    profile: MemberProfile,
    paper: Paper,
    evidence: list[dict[str, Any]] | None,
    combined_evidence: dict[str, Any] | None,
    threshold: int,
) -> tuple[bool, str, bool]:
    """Return eligibility, explanation and whether fresh relevance evidence is needed."""
    from app.services.combined_recommendations import delivery_check, fingerprint
    from app.services.pipeline import to_member_context

    threshold = max(65, threshold or relevance_threshold(settings))
    if not profile.enabled:
        return False, "账号停用", False
    if combined_evidence and combined_evidence.get("paper_input_hash"):
        from app.services.paper_reviews import paper_input_hash

        if combined_evidence["paper_input_hash"] != paper_input_hash(paper):
            return False, "论文内容已更新，原始相关性依据等待重新分析", True
    corpus = f"{paper.title}\n{paper.abstract}"
    _, _, negatives = build_context_keywords(profile)
    if any(term.strip() and term.casefold() in corpus.casefold() for term in negatives):
        return False, "命中个人排除", False
    if combined_evidence and "personal_score" in combined_evidence:
        if not combined_evidence.get("personal_hash") and not combined_evidence.get("lab_hits"):
            return False, "缺少可核对的原始相关性依据，等待重新分析", True
        score = raw_relevance_score(combined_evidence)
        if score is not None and score < threshold:
            context = to_member_context(profile, session, settings)
            if combined_evidence.get("context_hash") != fingerprint(context):
                return False, "原始相关性依据已过期，等待重新分析", True
            return False, f"原始相关性 {score} 低于门槛 {threshold}", False
        ok, reason = delivery_check(
            session, settings, profile, corpus, combined_evidence, threshold
        )
        return (
            (True, reason, False) if ok else (False, "原始相关性依据已过期或有效分支未达门槛", True)
        )
    # Older confirmed-direction snapshots can be verified against the owner's
    # current immutable version without trusting a boosted PaperMatch.score.
    context = to_member_context(profile, session, settings)
    known = {direction.direction_id: direction for direction in context.directions}
    for hit in evidence or []:
        direction = known.get(hit.get("direction_id", -1))
        if (
            direction is not None
            and hit.get("version_id") == direction.version_id
            and int(hit.get("score") or 0) >= threshold
            and not any(
                term.strip() and term.casefold() in corpus.casefold()
                for term in direction.excluded_topics
            )
        ):
            return True, str(hit.get("reason") or "与已确认方向高度相关"), False
    return False, "缺少可核对的原始相关性依据，等待重新分析", True


def has_relevant_member(session: Session, paper: Paper, settings: Settings) -> bool:
    session.flush()
    threshold = relevance_threshold(settings)
    if settings.realtime_push_enabled:
        threshold = min(threshold, relevance_threshold(settings, realtime=True))
    rows = session.execute(
        select(PaperMatch, MemberProfile)
        .join(MemberProfile, MemberProfile.id == PaperMatch.member_profile_id)
        .where(PaperMatch.paper_id == paper.id, MemberProfile.enabled.is_(True))
        .execution_options(populate_existing=True)
    ).all()
    snapshots = evidence_for_matches(session, [match for match, _ in rows])
    return any(
        delivery_allowed(
            session,
            settings,
            profile,
            paper,
            snapshots.get(match.id, []),
            combined_evidence=match.combined_evidence,
            chat_id=match.evidence_chat_id,
            require_review=False,
            threshold=threshold,
        )
        for match, profile in rows
        if match.match_type != "excluded"
    )


def evidence_for_matches(
    session: Session, matches: list[PaperMatch]
) -> dict[int, list[dict[str, Any]]]:
    if not matches:
        return {}
    rows = session.execute(
        select(PaperMatchDirection, ResearchDirectionVersion)
        .join(
            ResearchDirectionVersion,
            ResearchDirectionVersion.id == PaperMatchDirection.direction_version_id,
            isouter=True,
        )
        .where(PaperMatchDirection.match_id.in_([match.id for match in matches]))
    ).all()
    result: dict[int, list[dict[str, Any]]] = {}
    for hit, version in rows:
        result.setdefault(hit.match_id, []).append(
            {
                "direction_id": hit.direction_id,
                "version_id": hit.direction_version_id,
                "version_no": version.version_no if version is not None else None,
                "direction_name": hit.direction_name,
                "confirmed_at": version.confirmed_at.isoformat() if version is not None else None,
                "score": hit.score,
                "hit_concepts": list(hit.hit_concepts or []),
                "reason": hit.reason,
            }
        )
    return result


def delivery_allowed(
    session: Session,
    settings: Settings,
    profile: MemberProfile,
    paper: Paper,
    evidence: list[dict[str, Any]] | None,
    *,
    threshold: int = 0,
    combined_evidence: dict[str, Any] | None = None,
    chat_id: str | None = None,
    require_review: bool = True,
    explicit_request: bool = False,
) -> bool:
    from app.services.paper_reviews import review_allows_delivery

    snapshot = (combined_evidence or {}).get("decision_snapshot")
    if isinstance(snapshot, dict):
        decision = snapshot.get("decision")
        if (
            snapshot.get("deliverable") is not True
            or not isinstance(decision, dict)
            or decision.get("critic_passed") is not True
            or decision.get("tier") == "discard"
            or (decision.get("tier") == "must_read" and snapshot.get("policy_version") in {
                "minicpm-decision-v2", "minicpm-decision-v3",
            })
        ):
            return False

    if require_review and not review_allows_delivery(
        session,
        paper,
        settings,
        required=bool((combined_evidence or {}).get("classic_week")),
    ):
        return False
    if not profile.enabled:
        return False
    from app.services.material_candidates import paper_candidate_allowed

    if not paper_candidate_allowed(session, paper, profile, settings):
        return False
    if (combined_evidence or {}).get("classic_week"):
        from app.services.paper_classics import classic_delivery_allowed

        if not settings.paper_classics_enabled or not classic_delivery_allowed(
            session, profile, paper, chat_id, combined_evidence or {}
        ):
            return False
    if settings.member_source_prefs_enabled:
        from app.services.follow_service import paper_source_allowed, paper_source_prefs_by_open_id

        prefs = paper_source_prefs_by_open_id(session, [profile.open_id]).get(profile.open_id)
        metadata = (paper.raw or {}).get("providers")
        providers = (set(metadata) if isinstance(metadata, dict) else set()) | {paper.source}
        if not any(paper_source_allowed(prefs, source) for source in providers):
            return False
    if chat_id is not None:
        from app.services.member_chats import get_subscription

        subscription = get_subscription(session, profile.id, chat_id)
        if subscription is None or not subscription.enabled:
            return False
    _, _, negatives = build_context_keywords(profile)
    haystack = f"{paper.title}\n{paper.abstract}".casefold()
    if any(word.strip().casefold() in haystack for word in negatives if word.strip()):
        return False
    if (
        not explicit_request
        and not relevance_check(
            session, settings, profile, paper, evidence, combined_evidence, threshold
        )[0]
    ):
        return False
    follow_hits = (combined_evidence or {}).get("follow_hits") if combined_evidence else None
    if follow_hits and settings.member_follows_enabled:
        from app.services.follow_service import follow_delivery_allowed

        return follow_delivery_allowed(
            session,
            open_id=profile.open_id,
            paper=paper,
            combined_evidence=combined_evidence,
            threshold=threshold,
            chat_id=chat_id,
        )
    return True
