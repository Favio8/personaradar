"""Cheap recall helpers: cluster members, lexical prefilter, merge screen scores."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.schemas.llm import MemberContext
from app.services.sources.base import PaperCandidate

_TOKEN_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+\-]{1,}|[\u4e00-\u9fff]{2,}")
_STOP = {
    "the",
    "and",
    "for",
    "with",
    "from",
    "this",
    "that",
    "into",
    "using",
    "based",
    "model",
    "models",
    "learning",
    "network",
}


def tokenize_profile(context: MemberContext) -> set[str]:
    parts: list[str] = [context.research_direction or "", *list(context.keywords or [])]
    for direction in (*(context.directions or []), *(context.lab_directions or [])):
        parts.append(direction.name)
        parts.append(direction.overview)
        parts.extend(direction.methods or [])
        parts.extend(direction.tasks or [])
        parts.extend(direction.keywords or [])
    tokens: set[str] = set()
    for part in parts:
        lowered = part.casefold().strip()
        if not lowered:
            continue
        if len(lowered) >= 2:
            tokens.add(lowered)
        for match in _TOKEN_RE.findall(lowered):
            token = match.casefold()
            if token in _STOP or len(token) < 2:
                continue
            tokens.add(token)
    return tokens


def lexical_score(paper: PaperCandidate, context: MemberContext) -> int:
    """High-recall overlap score in 0-100. A single real token hit is enough."""
    tokens = tokenize_profile(context)
    if not tokens:
        return 0
    haystack = f"{paper.title}\n{paper.abstract}".casefold()
    hits = 0
    weighted = 0
    for token in tokens:
        if token in haystack:
            hits += 1
            weighted += min(len(token), 12)
    if hits == 0:
        return 0
    return min(100, 20 + hits * 15 + weighted)


@dataclass(frozen=True, slots=True)
class MemberCluster:
    members: tuple[MemberContext, ...]
    tokens: frozenset[str]


def cluster_member_contexts(
    contexts: list[MemberContext],
    *,
    max_clusters: int,
) -> list[MemberCluster]:
    """Union-find clusters that share a token; then merge down to max_clusters."""
    if not contexts:
        return []
    parent = list(range(len(contexts)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        root_l, root_r = find(left), find(right)
        if root_l != root_r:
            parent[root_r] = root_l

    token_sets = [tokenize_profile(context) for context in contexts]
    for i, left in enumerate(token_sets):
        if not left:
            continue
        for j in range(i + 1, len(token_sets)):
            if left & token_sets[j]:
                union(i, j)

    grouped: dict[int, list[int]] = {}
    for index in range(len(contexts)):
        grouped.setdefault(find(index), []).append(index)
    clusters = [
        MemberCluster(
            members=tuple(contexts[i] for i in indexes),
            tokens=frozenset().union(*(token_sets[i] for i in indexes)),
        )
        for indexes in grouped.values()
    ]
    clusters.sort(key=lambda item: len(item.members), reverse=True)
    limit = max(1, max_clusters)
    while len(clusters) > limit:
        smallest = clusters.pop()
        host = clusters[-1]
        clusters[-1] = MemberCluster(
            members=host.members + smallest.members,
            tokens=host.tokens | smallest.tokens,
        )
        clusters.sort(key=lambda item: len(item.members), reverse=True)
    return clusters


def select_lexical_shortlist(
    papers: list[PaperCandidate],
    contexts: list[MemberContext],
    *,
    min_per_member: int,
    limit: int,
) -> tuple[list[PaperCandidate], dict[str, dict[int, int]], list[int]]:
    """Keep a high-recall shortlist. Returns papers, scores, and zero-hit member ids."""
    if not papers:
        return [], {}, [context.member_profile_id for context in contexts]
    scores: dict[str, dict[int, int]] = {}
    per_member_ranked: dict[int, list[tuple[int, PaperCandidate]]] = {
        context.member_profile_id: [] for context in contexts
    }
    for paper in papers:
        member_scores: dict[int, int] = {}
        for context in contexts:
            value = lexical_score(paper, context)
            if value > 0:
                member_scores[context.member_profile_id] = value
                per_member_ranked[context.member_profile_id].append((value, paper))
        if member_scores:
            scores[paper.external_id] = member_scores

    selected: list[PaperCandidate] = []
    selected_keys: set[tuple[str, str]] = set()

    def _add(paper: PaperCandidate) -> bool:
        key = (paper.source, paper.external_id)
        if key in selected_keys:
            return False
        selected_keys.add(key)
        selected.append(paper)
        return True

    zero_hit: list[int] = []
    # Followed-author candidates must survive lexical shortlisting even when the
    # author's paper has no keyword overlap with the member's profile.
    for paper in papers:
        if isinstance(paper.raw, dict) and (
            paper.raw.get("followed_author") or paper.raw.get("followed_venue")
        ):
            if len(selected) >= limit:
                break
            _add(paper)
    for context in contexts:
        ranked = sorted(
            per_member_ranked[context.member_profile_id],
            key=lambda item: (-item[0], item[1].external_id),
        )
        taken = 0
        for _score, paper in ranked:
            if taken >= min_per_member or len(selected) >= limit:
                break
            if _add(paper):
                taken += 1
        if taken == 0:
            zero_hit.append(context.member_profile_id)

    leftovers = sorted(
        papers,
        key=lambda paper: (
            -max(scores.get(paper.external_id, {}).values(), default=0),
            paper.external_id,
        ),
    )
    for paper in leftovers:
        if len(selected) >= limit:
            break
        _add(paper)

    return selected[:limit], scores, zero_hit


def merge_screen_with_lexical(
    llm_per_member: dict[str, dict[int, int]] | None,
    lexical: dict[str, dict[int, int]],
) -> dict[str, dict[int, int]]:
    """LLM scores win; lexical fills gaps when a slice failed."""
    merged: dict[str, dict[int, int]] = {key: dict(value) for key, value in lexical.items()}
    for external_id, member_scores in (llm_per_member or {}).items():
        bucket = merged.setdefault(external_id, {})
        bucket.update(member_scores)
    return merged


def ranked_from_scores(
    papers: list[PaperCandidate],
    per_member: dict[str, dict[int, int]],
) -> list[tuple[PaperCandidate, int, str]]:
    ranked: list[tuple[PaperCandidate, int, str]] = []
    for paper in papers:
        scores = per_member.get(paper.external_id) or {}
        global_score = max(scores.values(), default=0)
        ranked.append((paper, global_score, "lexical" if global_score else "unscored"))
    ranked.sort(key=lambda item: item[1], reverse=True)
    return ranked


def eligible_member_ids_for_analysis(
    member_ids: list[int],
    paper_scores: dict[int, int],
    *,
    floor: int,
    max_members: int = 8,
) -> list[int]:
    """Keep members who cleared screening (or the best lexical fallback)."""
    if not member_ids or max_members <= 0:
        return []
    above = [member_id for member_id in member_ids if paper_scores.get(member_id, 0) >= floor]
    above.sort(key=lambda member_id: (-paper_scores.get(member_id, 0), member_id))
    if above:
        return above[:max_members]
    fallback = [member_id for member_id in member_ids if paper_scores.get(member_id, 0) > 0]
    fallback.sort(key=lambda member_id: (-paper_scores.get(member_id, 0), member_id))
    return fallback[:max_members]


def parse_paper_screen_scores(raw: object, paper_id: int) -> dict[int, int]:
    if not isinstance(raw, dict):
        return {}
    paper_raw = raw.get(str(paper_id), raw.get(paper_id))
    if not isinstance(paper_raw, dict):
        return {}
    scores: dict[int, int] = {}
    for key, value in paper_raw.items():
        try:
            scores[int(key)] = int(value)
        except (TypeError, ValueError):
            continue
    return scores
