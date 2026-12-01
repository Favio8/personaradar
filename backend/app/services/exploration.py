"""Explore-recommendation rules and allocation helpers (sync, pure where possible)."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import and_, func, select

from app.db.models import MemberFeedback, MemberProfile, MemberRecommendation, Paper, PaperMatch
from app.services.profile_learning import build_context_keywords

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

EXPLORE_SCORE = 50
GROUP_POPULAR_SCORE = 45
EXPLORE_MIN_SCORE = 40
DEFAULT_EXPLORE_RATIO = 0.15
SPARSE_EXPLORE_RATIO = 0.33
MATCH_TYPE_PRECISE = "precise"
MATCH_TYPE_EXPLORE = "explore"
MATCH_TYPE_GROUP_POPULAR = "group_popular"
MATCH_TYPE_FOLLOW = "follow"
FOLLOW_MIN_SCORE = 55


# Explicitly blocked by a confirmed direction's excluded topics. Kept out of
# precise/explore/group_popular queries so neither allocation nor explore can
# rescue it (PRD 3.7).
MATCH_TYPE_EXCLUDED = "excluded"
EXPLORE_MATCH_TYPES = frozenset({MATCH_TYPE_EXPLORE, MATCH_TYPE_GROUP_POPULAR})

# Thresholds for adaptive explore boost based on interaction rate
_LOW_INTERACTION_THRESHOLD = 0.1
_HIGH_INTERACTION_THRESHOLD = 0.3
_BOOST_LOW = 0.5
_BOOST_HIGH = 2.0
_BOOST_DEFAULT = 1.0

_TOKEN_RE = re.compile(r"[\w\u4e00-\u9fff]{2,}", re.UNICODE)

# Generic tokens that must not alone justify an explore recommendation.
EXPLORE_STOPWORDS = frozenset(
    {
        "event",
        "camera",
        "cameras",
        "image",
        "images",
        "video",
        "videos",
        "model",
        "models",
        "data",
        "learning",
        "network",
        "networks",
        "3d",
        "4d",
        "reconstruction",
        "system",
        "systems",
        "method",
        "methods",
        "analysis",
        "based",
        "using",
        "deep",
        "neural",
        "study",
        "paper",
        "approach",
        "framework",
    }
)
_MIN_EXPLORE_TERM_LEN = 4


def is_sparse(profile: MemberProfile) -> bool:
    direction = (profile.research_direction or "").strip()
    return len(direction) < 5


def explore_ratio_for(profile: MemberProfile) -> float:
    return 0.0


def _is_usable_explore_term(term: str) -> bool:
    key = term.strip().casefold()
    if len(key) < _MIN_EXPLORE_TERM_LEN:
        return False
    # Multi-word / multi-token phrases are kept even if individual words are generic.
    if " " in key or "/" in key or "-" in key:
        return True
    return key not in EXPLORE_STOPWORDS


def _profile_terms(profile: MemberProfile) -> list[str]:
    terms: list[str] = []
    for keyword in profile.keywords or []:
        cleaned = keyword.strip()
        if cleaned:
            terms.append(cleaned)
    direction = (profile.research_direction or "").strip()
    if direction:
        terms.append(direction)
        # Only emit direction tokens that are specific enough to avoid false explores.
        for token in _TOKEN_RE.findall(direction):
            if _is_usable_explore_term(token):
                terms.append(token)
    # de-dupe preserving order (case-insensitive)
    seen: set[str] = set()
    result: list[str] = []
    for term in terms:
        key = term.casefold()
        if key in seen or not _is_usable_explore_term(term):
            continue
        seen.add(key)
        result.append(term)
    return result


def _paper_corpus(
    paper: Paper,
    summary_keywords: Sequence[str] | None = None,
) -> str:
    parts: list[str] = [
        paper.title or "",
        (paper.abstract or "")[:500],
        " ".join(paper.categories or []),
    ]
    if summary_keywords:
        parts.append(" ".join(summary_keywords))
    return "\n".join(parts).casefold()


def find_explore_signals(
    paper: Paper,
    profile: MemberProfile,
    summary_keywords: Sequence[str] | None = None,
) -> list[str]:
    """Return overlapping terms that justify an explore match (empty = no explore)."""
    _, _, negatives = build_context_keywords(profile)
    corpus = _paper_corpus(paper, summary_keywords)
    for negative in negatives:
        token = negative.strip().casefold()
        if token and token in corpus:
            return []

    hits: list[str] = []
    seen: set[str] = set()
    for term in _profile_terms(profile):
        key = term.casefold()
        if key in corpus:
            if key not in seen:
                seen.add(key)
                hits.append(term)
            continue
        # category exact match (e.g. cs.LG)
        for category in paper.categories or []:
            if category.casefold() == key or key in category.casefold():
                if key not in seen:
                    seen.add(key)
                    hits.append(term)
                break
    return hits


def compute_explore_boost(session: Session, chat_id: str, days: int = 14) -> float:
    """Return an explore slot multiplier based on recent explore interaction rate."""
    cutoff = datetime.now(UTC) - timedelta(days=days)
    row = session.execute(
        select(
            func.count(MemberRecommendation.id),
            func.count(MemberFeedback.id),
        )
        .outerjoin(
            MemberFeedback,
            and_(
                MemberFeedback.member_profile_id == MemberRecommendation.member_profile_id,
                MemberFeedback.paper_id == MemberRecommendation.paper_id,
                MemberFeedback.created_at >= cutoff,
            ),
        )
        .join(
            PaperMatch,
            and_(
                PaperMatch.member_profile_id == MemberRecommendation.member_profile_id,
                PaperMatch.paper_id == MemberRecommendation.paper_id,
            ),
        )
        .where(
            MemberRecommendation.chat_id == chat_id,
            MemberRecommendation.recommended_at >= cutoff,
            MemberRecommendation.pushed_at.is_not(None),
            PaperMatch.match_type.in_(["explore", "group_popular"]),
        )
    ).one()
    impressions, interactions = int(row[0]), int(row[1])
    if impressions == 0:
        return _BOOST_DEFAULT
    rate = interactions / impressions
    if rate < _LOW_INTERACTION_THRESHOLD:
        return _BOOST_LOW
    if rate > _HIGH_INTERACTION_THRESHOLD:
        return _BOOST_HIGH
    return _BOOST_DEFAULT


def explore_slots_for(
    *, limit: int, is_sparse_profile: bool, has_explore: bool, boost: float = 1.0
) -> int:
    """Automatic delivery reserves no slots for lower-relevance papers."""
    return 0


def select_with_explore_slots(
    precise: list[PaperMatch],
    explore: list[PaperMatch],
    *,
    limit: int,
    is_sparse_profile: bool,
    boost: float = 1.0,
    prefer_joint: bool = True,
    quality_scores: dict[int, float | None] | None = None,
) -> list[PaperMatch]:
    """Rank qualified matches by joint relevance and current review quality."""
    if limit <= 0:
        return []

    from app.services.combined_recommendations import priority

    def ranking(match: PaperMatch) -> tuple[float, ...]:
        joint = -priority(match) if prefer_joint else 0
        if quality_scores is None:
            return (joint, -match.score, match.paper_id)
        score = quality_scores.get(match.paper_id)
        return (
            joint,
            -(match.score // 5),
            -(score if score is not None else -1),
            -match.score,
            match.paper_id,
        )

    return sorted(precise, key=ranking)[:limit]


def evidence_score_threshold(match_type: str, precise_threshold: int) -> int:
    """All automatic match types must satisfy the unboosted relevance floor."""
    return max(65, precise_threshold)


def partition_matches(
    matches: list[PaperMatch],
    *,
    precise_threshold: int,
    explore_min_score: int = EXPLORE_MIN_SCORE,
) -> tuple[list[PaperMatch], list[PaperMatch]]:
    from app.services.direction_evidence import raw_relevance_score

    threshold = max(65, precise_threshold)
    precise: list[PaperMatch] = []
    for match in matches:
        if match.match_type in {MATCH_TYPE_EXCLUDED, MATCH_TYPE_EXPLORE, MATCH_TYPE_GROUP_POPULAR}:
            continue
        raw = raw_relevance_score(match.combined_evidence)
        if (raw if raw is not None else match.score) >= threshold:
            precise.append(match)
    return precise, []
