"""Sanitization and paper-first assembly for recommendation summaries and reasons."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from app.services.text_grounding import (
    fallback_untranslated_summary,
    find_shared_overlap_concepts,
    find_ungrounded_terms_in_text,
    is_invalid_chinese_summary,
    repair_duplicate_parallel_terms,
    repair_polarity_flips,
    sanitize_numeric_sentences,
    strip_unsupported_assertions,
    verify_grounded_hits,
)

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


def _norm_prose_key(text: str) -> str:
    return re.sub(r"[\s。！？!?.,，；;：:、\"'“”‘’()（）]+", "", text or "").casefold()


def _is_duplicate_of_summary(sentence: str, summary: str) -> bool:
    s_key = _norm_prose_key(sentence)
    sum_key = _norm_prose_key(summary)
    if not s_key or not sum_key:
        return False
    return s_key == sum_key or (len(s_key) >= 12 and s_key in sum_key)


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
        if re.search(r"[A-Za-z][A-Za-z0-9_-]{2,}\s*(?:研究|论文|探讨)", sentence):
            continue
        cleaned = _DIRECTION_PREFIX_STRIP_RE.sub("", sentence).strip()
        if cleaned:
            kept.append(cleaned)
    return truncate_at_sentence_boundary("".join(kept), max_chars)


def strip_ungrounded_sentences(
    text: str | None,
    *,
    title: str = "",
    abstract: str = "",
    direction_terms: Sequence[str] | None = None,
    term_aliases: Mapping[str, Sequence[str]] | None = None,
) -> str:
    """Drop sentences with leaky prose, ungrounded direction terms, or misbound numbers."""
    source_active = bool(title or abstract)
    prepared = text or ""
    if source_active and prepared:
        prepared = repair_duplicate_parallel_terms(prepared, title=title, abstract=abstract)
        prepared = strip_unsupported_assertions(prepared, title=title, abstract=abstract)
        prepared = sanitize_numeric_sentences(
            prepared, title=title, abstract=abstract, allow_verbatim_fallback=False
        )
        prepared = repair_polarity_flips(prepared, title=title, abstract=abstract)
    sentences = _split_sentences(prepared)
    if not sentences:
        return ""
    kept: list[str] = []
    check_terms = list(direction_terms or ()) if source_active and direction_terms else []
    for sentence in sentences:
        if _is_leaky_sentence(sentence):
            continue
        if check_terms and find_ungrounded_terms_in_text(
            sentence,
            title=title,
            abstract=abstract,
            direction_terms=check_terms,
            term_aliases=term_aliases,
        ):
            continue
        kept.append(sentence)
    return "".join(kept).strip()


def sanitize_core_method(
    text: str | None,
    *,
    max_chars: int = 220,
    title: str = "",
    abstract: str = "",
    direction_terms: Sequence[str] | None = None,
    term_aliases: Mapping[str, Sequence[str]] | None = None,
) -> str:
    """Remove match-label slugs, leaked direction/prompt echoes, and ungrounded claims."""
    clean = " ".join((text or "").split()).strip()
    if not clean or not re.search(r"[\u3400-\u9fffA-Za-z0-9]", clean):
        return ""
    if _MATCH_LABEL_RE.fullmatch(clean):
        return ""
    if title or abstract:
        clean = repair_duplicate_parallel_terms(clean, title=title, abstract=abstract)
        clean = strip_unsupported_assertions(clean, title=title, abstract=abstract)
        clean = sanitize_numeric_sentences(
            clean, title=title, abstract=abstract, allow_verbatim_fallback=False
        )
        clean = repair_polarity_flips(clean, title=title, abstract=abstract)
    if (
        _LEAKY_PROFILE_RE.search(clean)
        or _DIRECTION_OPENING_RE.search(clean)
        or (
            direction_terms
            and (title or abstract)
            and find_ungrounded_terms_in_text(
                clean,
                title=title,
                abstract=abstract,
                direction_terms=direction_terms,
                term_aliases=term_aliases,
            )
        )
    ):
        clean = strip_ungrounded_sentences(
            clean,
            title=title,
            abstract=abstract,
            direction_terms=direction_terms,
            term_aliases=term_aliases,
        )
        if not clean or _MATCH_LABEL_RE.fullmatch(clean):
            return ""
    return truncate_at_sentence_boundary(clean, max_chars)


def sanitize_paper_summary(
    summary: str | None,
    *,
    max_chars: int = 420,
    title: str = "",
    abstract: str = "",
    direction_terms: Sequence[str] | None = None,
    term_aliases: Mapping[str, Sequence[str]] | None = None,
) -> str:
    """Clean leaky prose, duplicate translations, unsupported assertions, and bad numbers."""
    if is_invalid_chinese_summary(summary, title=title, abstract=abstract):
        return ""
    prepared = summary or ""
    if title or abstract:
        prepared = repair_duplicate_parallel_terms(prepared, title=title, abstract=abstract)
        prepared = strip_unsupported_assertions(prepared, title=title, abstract=abstract)
        prepared = sanitize_numeric_sentences(
            prepared, title=title, abstract=abstract, allow_verbatim_fallback=True
        )
        prepared = repair_polarity_flips(prepared, title=title, abstract=abstract)
    sentences = _split_sentences(prepared)
    kept: list[str] = []
    check_terms = list(direction_terms or ()) if (title or abstract) and direction_terms else []
    for sentence in sentences:
        if _is_leaky_sentence(sentence):
            continue
        if check_terms and find_ungrounded_terms_in_text(
            sentence,
            title=title,
            abstract=abstract,
            direction_terms=check_terms,
            term_aliases=term_aliases,
        ):
            continue
        kept.append(sentence)
    cleaned = "".join(kept).strip()
    if not cleaned:
        return ""
    return truncate_at_sentence_boundary(cleaned, max_chars)


def ensure_paper_summary(
    summary: str | None,
    *,
    title: str = "",
    abstract: str = "",
    direction_terms: Sequence[str] | None = None,
    term_aliases: Mapping[str, Sequence[str]] | None = None,
    max_chars: int = 420,
) -> str:
    """Return a clean Chinese summary, or an honest untranslated abstract excerpt fallback."""
    cleaned = sanitize_paper_summary(
        summary,
        max_chars=max_chars,
        title=title,
        abstract=abstract,
        direction_terms=direction_terms,
        term_aliases=term_aliases,
    )
    if cleaned:
        return cleaned
    return fallback_untranslated_summary(abstract)


def _ensure_terminal_punct(text: str) -> str:
    clean = text.strip().rstrip("；;")
    if not clean:
        return ""
    if clean[-1] in "。！？!?.…":
        return clean
    return f"{clean}。"


def _format_evidence_clause(verified_quotes: Mapping[str, str] | None) -> str:
    if not verified_quotes:
        return ""
    for quote in verified_quotes.values():
        clean = " ".join((quote or "").split()).strip().strip('"“”')
        if 8 <= len(clean) <= 130:
            return f"（依据摘要：\"{clean}\"）"
        if len(clean) > 130:
            trimmed = truncate_at_sentence_boundary(clean, 120)
            return f"（依据摘要：\"{trimmed}\"）"
    return ""


def compose_recommendation_reason(
    *,
    paper_summary: str,
    match_detail: str,
    direction_name: str,
    hit_concepts: list[str] | None = None,
    direction_terms: list[str] | None = None,
    extra_direction_count: int = 0,
    limit: int = 420,
    title: str = "",
    abstract: str = "",
    direction_context_text: str = "",
    term_aliases: Mapping[str, Sequence[str]] | None = None,
    paper_method: str = "",
    verified_quotes: Mapping[str, str] | None = None,
) -> str:
    """Build a concise, non-duplicating reason focused on direction fit and evidence."""
    label = (direction_name or "已确认方向").strip()
    grounding_active = bool((title or abstract) and direction_terms)
    raw_concepts = [c.strip() for c in (hit_concepts or []) if c and c.strip()]
    if grounding_active:
        concepts, _ = verify_grounded_hits(
            raw_concepts,
            direction_terms or [],
            title,
            abstract,
            term_aliases=term_aliases,
        )
        concepts = concepts[:4]
    else:
        concepts = filter_direction_concepts(raw_concepts, direction_terms)[:4]

    cleaned_summary = sanitize_paper_summary(
        paper_summary,
        max_chars=260,
        title=title,
        abstract=abstract,
        direction_terms=direction_terms if grounding_active else None,
        term_aliases=term_aliases,
    )
    cleaned_method = sanitize_core_method(
        paper_method,
        max_chars=80,
        title=title,
        abstract=abstract,
        direction_terms=direction_terms if grounding_active else None,
        term_aliases=term_aliases,
    )
    raw_detail = _LEADING_DIRECTION_PREFIX_RE.sub("", (match_detail or "").strip())
    if title or abstract:
        raw_detail = repair_duplicate_parallel_terms(raw_detail, title=title, abstract=abstract)
        raw_detail = strip_unsupported_assertions(raw_detail, title=title, abstract=abstract)
        raw_detail = sanitize_numeric_sentences(
            raw_detail, title=title, abstract=abstract, allow_verbatim_fallback=False
        )
        raw_detail = repair_polarity_flips(raw_detail, title=title, abstract=abstract)
    detail_sentences: list[str] = []
    for s in _split_sentences(raw_detail):
        if _is_leaky_sentence(s):
            continue
        if grounding_active and find_ungrounded_terms_in_text(
            s,
            title=title,
            abstract=abstract,
            direction_terms=direction_terms or [],
            term_aliases=term_aliases,
        ):
            continue
        # Never repeat sentences already presented in summary_zh when grounding is active.
        if grounding_active and cleaned_summary and _is_duplicate_of_summary(s, cleaned_summary):
            continue
        detail_sentences.append(re.sub(r"与\s*d\d+\s*方向", f"与你的『{label}』方向", s))
    cleaned_detail = _TRAILING_DANGLING_RE.sub("", "".join(detail_sentences).strip()).strip()
    evidence_clause = _format_evidence_clause(verified_quotes)

    # When grounding is active and 0 core direction terms matched:
    # NEVER copy summary_zh verbatim; state only a brief distinct focus (if any) + verified overlap.
    if grounding_active and not concepts:
        overlaps = find_shared_overlap_concepts(
            title,
            abstract,
            direction_context_text or " ".join([label, *(direction_terms or [])]),
            term_aliases=term_aliases,
        )
        if overlaps:
            fit_clause = (
                f"与你的『{label}』方向仅在{'、'.join(overlaps[:3])}方面有交集，"
                "摘要未涉及该方向的核心术语。"
            )
        else:
            fit_clause = f"摘要未命中『{label}』方向的核心术语。"
        brief_lead = ""
        if (
            cleaned_method
            and re.search(r"[\u3400-\u9fff]", cleaned_method)
            and not _is_duplicate_of_summary(cleaned_method, cleaned_summary)
        ):
            brief_lead = f"该论文采用{cleaned_method}"
        elif cleaned_detail and not _NON_PAPER_LEAD_RE.match(cleaned_detail):
            brief_lead = truncate_at_sentence_boundary(cleaned_detail, 75)
        body = f"{_ensure_terminal_punct(brief_lead)}{fit_clause}" if brief_lead else fit_clause
    else:
        detail_leads_with_paper = bool(
            cleaned_detail and not _NON_PAPER_LEAD_RE.match(cleaned_detail)
        )
        if detail_leads_with_paper:
            body = cleaned_detail
            if label and label not in body:
                concept_part = f"中的{'、'.join(concepts)}" if concepts else ""
                body = (
                    f"{_ensure_terminal_punct(body)}"
                    f"与你的『{label}』方向{concept_part}直接相关{evidence_clause}。"
                )
        else:
            # Avoid duplicating summary_zh when grounding is active; keep lead concise.
            if grounding_active:
                has_distinct_method = bool(
                    cleaned_method
                    and not _is_duplicate_of_summary(cleaned_method, cleaned_summary)
                )
                lead = f"该论文采用{cleaned_method}" if has_distinct_method else ""
            else:
                lead = truncate_at_sentence_boundary(cleaned_summary, 180)
            fit_clause = ""
            if cleaned_detail:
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
                    fit_clause = (
                        f"与你的『{label}』方向中的{'、'.join(concepts)}直接相关"
                        f"{evidence_clause}。"
                    )
                else:
                    fit_clause = f"与你的『{label}』方向直接相关。"
            body = f"{_ensure_terminal_punct(lead)}{fit_clause}" if lead else fit_clause

    suffix = f"（同时命中 {extra_direction_count + 1} 个方向）" if extra_direction_count > 0 else ""
    budget = max(40, limit - len(suffix))
    bounded = truncate_at_sentence_boundary(body, budget)
    return f"{bounded}{suffix}"
