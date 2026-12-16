"""Independent personal/lab signals; OR eligibility, joint-hit priority."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import MemberProfile
from app.schemas.llm import MatchAssessment, MemberContext
from app.services.profile_learning import build_context_keywords
from app.services.recommendation_text import truncate_at_sentence_boundary


def fingerprint(context: MemberContext, *, personal: bool = False) -> str:
    data = context.model_dump()
    if personal:
        data.pop("lab_directions", None)
        data.pop("soft_negative_topics", None)
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def explicit_constraints_fingerprint(context: MemberContext) -> str:
    """Stable hash of explicit direction definitions (unaffected by transient feedback)."""
    payload = {
        "member_profile_id": context.member_profile_id,
        "research_direction": context.research_direction,
        "directions": [d.model_dump() for d in context.directions],
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def combine(
    context: MemberContext,
    assessment: MatchAssessment | None,
    corpus: str,
    threshold: int,
    *,
    personal_score: int | None = None,
    personal_reason: str = "",
) -> tuple[int, str, dict[str, Any]]:
    pscore = int(
        personal_score
        if personal_score is not None
        else (
            assessment.personal_score if assessment and assessment.personal_score is not None else 0
        )
    )
    preason = personal_reason or (assessment.personal_reason if assessment else "")
    if not preason:
        preason = (
            ("与你的个人画像相关" if context.lab_directions else assessment.reason)
            if assessment
            else "个人画像未命中"
        )
    known = {d.direction_id: d for d in context.lab_directions}
    hits: list[dict[str, Any]] = []
    for hit in assessment.lab_direction_hits if assessment else []:
        direction = known.get(hit.direction_id)
        if direction is None or hit.direction_version_id != direction.version_id:
            continue
        if any(
            term.strip() and term.casefold() in corpus.casefold()
            for term in direction.excluded_topics
        ):
            continue
        hits.append(
            {
                "direction_id": direction.direction_id,
                "version_id": direction.version_id,
                "version_no": direction.version_no,
                "name": direction.name,
                "source_hash": direction.source_hash,
                "membership_revision": direction.membership_revision,
                "score": hit.score,
                "reason": hit.reason,
                "hit_concepts": hit.hit_concepts,
            }
        )
    best = max(hits, key=lambda h: int(h["score"]), default=None)
    lscore = int(best["score"]) if best else 0
    joint = pscore >= threshold and lscore >= threshold
    kind = (
        "joint"
        if joint
        else "lab"
        if lscore >= threshold
        else "personal"
        if pscore >= threshold
        else "none"
    )
    if kind == "joint" and best:
        left = truncate_at_sentence_boundary(preason, 170)
        right = truncate_at_sentence_boundary(str(best["reason"]), 170)
        reason = f"个人画像与方向『{best['name']}』均相关：{left}；{right}"
    elif kind == "lab" and best:
        reason = f"已加入方向『{best['name']}』相关：{best['reason']}"
    else:
        reason = preason
    evidence = {
        "context_hash": fingerprint(context),
        "personal_hash": fingerprint(context, personal=True),
        "constraints_hash": explicit_constraints_fingerprint(context),
        **(
            {"delivery_direction_ids": [d.direction_id for d in context.directions]}
            if context.directions
            else {}
        ),
        "personal_score": pscore,
        "personal_reason": preason,
        "lab_hits": hits,
        "match_class": kind,
    }
    return max(pscore, lscore), truncate_at_sentence_boundary(reason, 500), evidence


def priority(value: Any) -> int:
    evidence = getattr(value, "combined_evidence", None) or {}
    return int(evidence.get("match_class") == "joint")


def delivery_result(
    session: Session,
    settings: Settings,
    profile: MemberProfile,
    corpus: str,
    evidence: dict[str, Any],
    threshold: int,
) -> tuple[bool, str, int]:
    threshold = max(1, threshold)
    if not profile.enabled:
        return False, "账号停用", 0
    _, _, negatives = build_context_keywords(profile)
    if any(term.strip() and term.casefold() in corpus.casefold() for term in negatives):
        return False, "命中个人排除", 0
    from app.services.pipeline import scan_direction_context, to_member_context

    context = to_member_context(profile, session, settings)
    scoped_ids = evidence.get("delivery_direction_ids")
    scoped_context = (
        scan_direction_context(context, set(scoped_ids))
        if isinstance(scoped_ids, list) and scoped_ids and context.directions
        else context
    )
    personal_hash_ok = evidence.get("personal_hash") == fingerprint(scoped_context, personal=True)
    constraints_hash_ok = bool(
        evidence.get("constraints_hash")
        and evidence.get("constraints_hash") == explicit_constraints_fingerprint(scoped_context)
    )
    personal_ok = int(evidence.get("personal_score") or 0) >= threshold and (
        personal_hash_ok or constraints_hash_ok
    )
    known = {d.direction_id: d for d in context.lab_directions}
    valid: list[dict[str, Any]] = []
    for hit in evidence.get("lab_hits") or []:
        direction = known.get(hit.get("direction_id"))
        if (
            direction is not None
            and hit.get("version_id") == direction.version_id
            and hit.get("source_hash") == direction.source_hash
            and hit.get("membership_revision") == direction.membership_revision
            and int(hit.get("score") or 0) >= threshold
            and not any(
                t.strip() and t.casefold() in corpus.casefold() for t in direction.excluded_topics
            )
        ):
            valid.append(hit)
    best = max(valid, key=lambda h: int(h["score"]), default=None)
    if personal_ok and best:
        personal_detail = truncate_at_sentence_boundary(
            str(evidence.get("personal_reason", "")), 180
        )
        lab_detail = truncate_at_sentence_boundary(str(best.get("reason", "")), 180)
        return (
            True,
            f"个人画像与方向『{best['name']}』均相关：{personal_detail}；{lab_detail}",
            max(int(evidence.get("personal_score") or 0), int(best["score"])),
        )
    if best:
        return (
            True,
            truncate_at_sentence_boundary(
                f"已加入方向『{best['name']}』相关：{best.get('reason', '')}", 500
            ),
            int(best["score"]),
        )
    return (
        personal_ok,
        str(evidence.get("personal_reason") or "个人画像相关"),
        int(evidence.get("personal_score") or 0) if personal_ok else 0,
    )


def delivery_check(
    session: Session,
    settings: Settings,
    profile: MemberProfile,
    corpus: str,
    evidence: dict[str, Any],
    threshold: int,
) -> tuple[bool, str]:
    allowed, reason, _score = delivery_result(
        session, settings, profile, corpus, evidence, threshold
    )
    return allowed, reason


def current_reason(
    session: Session,
    settings: Settings,
    profile: MemberProfile,
    corpus: str,
    evidence: dict[str, Any] | None,
    fallback: str,
    threshold: int,
) -> str:
    if evidence and evidence.get("personal_hash"):
        return delivery_check(session, settings, profile, corpus, evidence, threshold)[1]
    if evidence:
        return str(evidence.get("personal_reason") or "个人画像相关")
    return fallback
