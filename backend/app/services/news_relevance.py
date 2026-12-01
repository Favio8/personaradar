"""One unboosted relevance policy for news selection and delivery."""

import hashlib
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import MemberProfile, NewsItem
from app.services.combined_recommendations import delivery_result

POLICY_VERSION = "news-relevance-v1"


def news_input_hash(item: NewsItem) -> str:
    return hashlib.sha256(f"{item.title}\n{item.summary}\n{item.url}".encode()).hexdigest()


def raw_score(evidence: dict[str, Any], fallback: int = 0) -> int:
    if "personal_score" in evidence:
        return max(
            [int(evidence.get("personal_score") or 0)]
            + [int(hit.get("score") or 0) for hit in evidence.get("lab_hits") or []]
        )
    return int(evidence.get("follow_base_score", fallback))


def qualify_news(
    session: Session,
    settings: Settings,
    profile: MemberProfile,
    item: NewsItem,
    evidence: dict[str, Any],
) -> tuple[bool, str, bool, int]:
    from app.services.material_candidates import news_candidate_allowed

    if not profile.enabled or not news_candidate_allowed(session, item, profile, settings):
        return False, "资料范围或账号资格已变化", False, 0
    snapshot = evidence.get("relevance_check") or {}
    if snapshot.get("policy") != POLICY_VERSION or snapshot.get("content_hash") != news_input_hash(
        item
    ):
        return False, "相关性依据缺失或内容已更新，等待重评", True, 0
    allowed, reason, score = delivery_result(
        session,
        settings,
        profile,
        f"{item.title}\n{item.summary}".casefold(),
        evidence,
        settings.news_threshold,
    )
    if allowed:
        return True, reason, False, score
    from app.services.combined_recommendations import fingerprint
    from app.services.pipeline import to_member_context

    stale = evidence.get("context_hash") != fingerprint(
        to_member_context(profile, session, settings)
    )
    return False, ("画像依据已过期，等待重评" if stale else "原始相关性未达到资讯门槛"), stale, 0
