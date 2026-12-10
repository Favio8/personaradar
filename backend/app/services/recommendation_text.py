"""Sanitization and paper-first assembly for recommendation summaries and reasons."""

from __future__ import annotations

import re

_MATCH_LABEL_RE = re.compile(r"^[a-z]+(?:[_-][a-z]+)*$")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?；;])\s*|(?<=\.)\s+(?=[A-Z0-9\u4e00-\u9fff])")
_LEAKY_PROFILE_RE = re.compile(
    r"(?:学生需求|学生描述|所给(?:的)?(?:这|几|两|三|多)?篇论文|"
    r"(?:这|该|两|三|四|五|几)篇论文(?:均|都)?围绕|"
    r"理解该方向需要用到|与\s*d\d+\s*方向)",
    re.I,
)
_DIRECTION_OPENING_RE = re.compile(
    r"^(?:d\d+\s*方向|该方向|本方向|此方向|研究方向|你的研究方向)\s*(?:聚焦|关注|强调|主要|旨在|围绕|涵盖)",
    re.I,
)
_DIRECTION_PREFIX_STRIP_RE = re.compile(
    r"^(?:d\d+\s*方向|该方向|本方向|此方向|研究方向|你的研究方向)\s*"
    r"(?:聚焦(?:于)?|关注|强调|主要(?:研究|关注|聚焦)?|旨在|围绕|涵盖)\s*",
    re.I,
)
# A model reply cut at a direction id leaves a CJK sentence ending in one or two Latin letters.
_CUT_AT_ID_RE = re.compile(r"[\u4e00-\u9fff][A-Za-z]{1,2}[。.]?$")
_LEADING_DIRECTION_PREFIX_RE = re.compile(r"^与你的[『「\"“][^』」\"”]+[』」\"”]相关[：:]\s*")
_NON_PAPER_LEAD_RE = re.compile(
    r"^(?:与你的|与[『「\"“]|和你的|和你[『「\"“]|关键词|命中|覆盖了|高度匹配|高度相关|直接相关|该方向|本方向|此方向)"
)
_TRAILING_DANGLING_RE = re.compile(r"[\s,，、:：;；\-—–'\"“‘(（\[]+$")


def truncate_at_sentence_boundary(text: str, limit: int) -> str:
    """Truncate text cleanly at a sentence or clause boundary, never mid-word."""
    clean = " ".join((text or "").split()).strip()
    if not clean or limit <= 0:
        return ""
    if len(clean) <= limit:
        return clean
    window = clean[:limit]
    min_sentence = max(6, int(limit * 0.25))
    best_sentence = -1
    for punct in ("。", "！", "？", "；", ";"):
        pos = window.rfind(punct)
        if pos >= min_sentence and pos > best_sentence:
            best_sentence = pos
    for punct in (". ", "! ", "? "):
        pos = window.rfind(punct)
        if pos >= min_sentence and pos > best_sentence:
            best_sentence = pos
    if best_sentence >= min_sentence:
        return window[: best_sentence + 1].strip()

    min_clause = max(12, int(limit * 0.5))
    best_clause = -1
    for sep in ("，", "、", ", ", " "):
        pos = window.rfind(sep)
        if pos >= min_clause and pos > best_clause:
            best_clause = pos
    cut = window[:best_clause] if best_clause >= min_clause else window[: max(1, limit - 1)]
    cut = _TRAILING_DANGLING_RE.sub("", cut).strip()
    if not cut:
        cut = window[: max(1, limit - 1)].strip()
    return cut if cut[-1] in "。！？!?…" else f"{cut}…"


def _split_sentences(text: str) -> list[str]:
    clean = " ".join((text or "").split()).strip()
    if not clean:
        return []
    return [part.strip() for part in _SENTENCE_SPLIT_RE.split(clean) if part.strip()]


def _is_leaky_sentence(sentence: str) -> bool:
    return bool(
        _LEAKY_PROFILE_RE.search(sentence)
        or _DIRECTION_OPENING_RE.search(sentence)
        or _CUT_AT_ID_RE.search(sentence)
    )


def filter_direction_concepts(
    concepts: list[str], direction_terms: list[str] | None
) -> list[str]:
    """Keep only hits that name a term of the direction itself, never paper phrases."""
    if direction_terms is None:
        return concepts
    terms = [t.strip().casefold() for t in direction_terms if t and t.strip()]
    kept: list[str] = []
    for concept in concepts:
        folded = concept.casefold()
        match = next((t for t in terms if t == folded or (len(folded) <= 24 and t in folded)), None)
        if match is None:
            continue
        label = next(t.strip() for t in direction_terms if t.strip().casefold() == match)
        if label not in kept:
            kept.append(label)
    return kept


def sanitize_direction_focus(
    text: str | None, *, seed_titles: list[str] | None = None, max_chars: int = 120
) -> str:
    """Keep concise domain criteria for matching while stripping seed-paper/student meta prose."""
    if not text:
        return ""
    seed_tokens = [t.strip().casefold() for t in (seed_titles or []) if len(t.strip()) >= 4]
    kept: list[str] = []
    for sentence in _split_sentences(text):
        if _LEAKY_PROFILE_RE.search(sentence):
            continue
        lowered = sentence.casefold()
        if seed_tokens and any(token in lowered for token in seed_tokens):
            continue
        # Strip references to named example/seed papers like "LightMem研究..." / "OBLIVION研究...".
        if re.search(r"[A-Za-z][A-Za-z0-9_-]{2,}\s*(?:研究|论文|探讨)", sentence):
            continue
        cleaned = _DIRECTION_PREFIX_STRIP_RE.sub("", sentence).strip()
        if cleaned:
            kept.append(cleaned)
    return truncate_at_sentence_boundary("".join(kept), max_chars)


def sanitize_core_method(text: str | None, *, max_chars: int = 220) -> str:
    """Remove match-label slugs and leaked direction/prompt echoes from core_method."""
    clean = " ".join((text or "").split()).strip()
    if not clean:
        return ""
    if _MATCH_LABEL_RE.fullmatch(clean):
        return ""
    if _LEAKY_PROFILE_RE.search(clean) or _DIRECTION_OPENING_RE.search(clean):
        kept = [s for s in _split_sentences(clean) if not _is_leaky_sentence(s)]
        clean = "".join(kept).strip()
        if not clean or _MATCH_LABEL_RE.fullmatch(clean):
            return ""
    return truncate_at_sentence_boundary(clean, max_chars)


def sanitize_paper_summary(summary: str | None, *, max_chars: int = 360) -> str:
    """Strip leaked direction/student/seed-paper sentences from a paper summary."""
    sentences = _split_sentences(summary or "")
    kept = [s for s in sentences if not _is_leaky_sentence(s)]
    if not kept:
        return ""
    return truncate_at_sentence_boundary("".join(kept), max_chars)


def _ensure_terminal_punct(text: str) -> str:
    clean = text.strip()
    if not clean:
        return ""
    if clean[-1] in "。！？!?.…":
        return clean
    return f"{clean}。"


def compose_recommendation_reason(
    *,
    paper_summary: str,
    match_detail: str,
    direction_name: str,
    hit_concepts: list[str] | None = None,
    direction_terms: list[str] | None = None,
    extra_direction_count: int = 0,
    limit: int = 420,
) -> str:
    """Build a paper-first recommendation reason: what the paper does -> how it matches."""
    label = (direction_name or "已确认方向").strip()
    concepts = filter_direction_concepts(
        [c.strip() for c in (hit_concepts or []) if c and c.strip()], direction_terms
    )[:4]

    cleaned_summary = sanitize_paper_summary(paper_summary, max_chars=220)
    raw_detail = _LEADING_DIRECTION_PREFIX_RE.sub("", (match_detail or "").strip())
    detail_sentences = [
        re.sub(r"与\s*d\d+\s*方向", f"与你的『{label}』方向", s)
        for s in _split_sentences(raw_detail)
        if not _is_leaky_sentence(s)
    ]
    cleaned_detail = "".join(detail_sentences).strip()
    cleaned_detail = _TRAILING_DANGLING_RE.sub("", cleaned_detail).strip()

    detail_leads_with_paper = bool(cleaned_detail and not _NON_PAPER_LEAD_RE.match(cleaned_detail))

    if detail_leads_with_paper:
        body = cleaned_detail
        if label and label not in body:
            concept_part = f"中的{'、'.join(concepts)}" if concepts else ""
            body = f"{_ensure_terminal_punct(body)}与你的『{label}』方向{concept_part}直接相关。"
    else:
        lead = truncate_at_sentence_boundary(cleaned_summary, 180)
        fit_clause = ""
        if cleaned_detail:
            # Remove redundant leading "与你的『...』" if we're adding our own direction frame.
            trimmed = re.sub(
                r"^[与和](?:你的)?[『「\"“]?[^』」\"”，。]*[』」\"”]?方向?",
                "",
                cleaned_detail,
            ).lstrip("：:，, ")
            if label in cleaned_detail:
                fit_clause = cleaned_detail
            elif trimmed:
                fit_clause = f"与你的『{label}』方向相关：{trimmed}"
        if not fit_clause:
            if concepts:
                fit_clause = f"与你的『{label}』方向中的{'、'.join(concepts)}直接相关。"
            else:
                fit_clause = f"与你的『{label}』方向直接相关。"
        body = f"{_ensure_terminal_punct(lead)}{fit_clause}" if lead else fit_clause

    suffix = f"（同时命中 {extra_direction_count + 1} 个方向）" if extra_direction_count > 0 else ""
    budget = max(40, limit - len(suffix))
    bounded = truncate_at_sentence_boundary(body, budget)
    return f"{bounded}{suffix}"
