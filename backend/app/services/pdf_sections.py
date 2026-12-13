"""Deterministic full-PDF section and figure-caption extractor for local 2B reading notes."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

_SECTION_HEADING_RE = re.compile(
    r"^\s*(?:(?:\d+(?:\.\d+)?|[IVX]+)\.?\s+)?"
    r"(abstract|introduction|background|preliminar\w*|related\s+work|"
    r"problem\s+(?:statement|formulation|setup)|threat\s+model|"
    r"method(?:ology|s)?|approach|framework|architecture|system\s+design|proposed\s+\w+|"
    r"experiment(?:s|al)?(?:\s+(?:setup|settings|results|evaluation))?|"
    r"evaluation|results(?:\s+and\s+(?:discussion|analysis))?|ablation(?:\s+stud\w*)?|"
    r"discussion|limitation(?:s)?(?:\s+and\s+\w+)?|ethical\s+considerations|"
    r"conclusion(?:s)?(?:\s+and\s+future\s+work)?|references|acknowledg\w*|appendix)\s*$",
    re.I,
)
_FIGURE_CAPTION_RE = re.compile(
    r"(?:^|\n)\s*((?:Figure|Fig\.|Table)\s*\d+[a-z]?\s*[:.]\s*[^\n]{8,220}(?:\n(?![A-Z0-9\s]{0,6}(?:Figure|Fig\.|Table)\s*\d)[^\n]{8,160})?)",
    re.I,
)
_REFERENCES_STOP_RE = re.compile(r"^\s*(?:references|bibliography|acknowledg\w*)\s*$", re.I)

_BUCKET_MAP: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("introduction", re.compile(r"introduction|problem\s+(?:statement|formulation)", re.I)),
    (
        "method",
        re.compile(
            r"method|approach|framework|architecture|system\s+design|threat\s+model|proposed|preliminar",
            re.I,
        ),
    ),
    (
        "experiments",
        re.compile(r"experiment|evaluation|results|ablation", re.I),
    ),
    (
        "limitations",
        re.compile(r"limitation|discussion|conclusion|ethical", re.I),
    ),
)


def _clean_page_text(raw: str) -> str:
    # Fix soft hyphen line wraps and collapse noisy whitespace while keeping paragraph breaks.
    text = re.sub(r"([A-Za-z])-\s*\n\s*([a-z])", r"\1\2", raw or "")
    lines = []
    for line in text.splitlines():
        stripped = " ".join(line.split()).strip()
        if not stripped:
            continue
        # Drop bare page numbers or arXiv sidebar stamps.
        if re.fullmatch(r"\d{1,3}", stripped):
            continue
        if re.match(r"^arXiv:\d{4}\.\d{4,5}", stripped, re.I):
            continue
        lines.append(stripped)
    return "\n".join(lines)


def _classify_heading(heading_text: str) -> str | None:
    for bucket, pat in _BUCKET_MAP:
        if pat.search(heading_text):
            return bucket
    return None


def _trim_excerpt(chunks: list[tuple[int, str]], budget: int) -> str:
    if not chunks:
        return ""
    pages = sorted({p for p, _ in chunks})
    page_tag = f"[P.{pages[0]}]" if len(pages) == 1 else f"[P.{pages[0]}-{pages[-1]}]"
    joined = " ".join(text for _, text in chunks).strip()
    joined = re.sub(r"\s+", " ", joined)
    if len(joined) <= budget:
        return f"{page_tag} {joined}"
    cut = joined[:budget]
    for punct in (". ", "。", "; "):
        pos = cut.rfind(punct)
        if pos >= int(budget * 0.45):
            cut = cut[: pos + len(punct.strip())]
            break
    return f"{page_tag} {cut.strip()}"


def extract_pdf_sections(
    segments: Sequence[dict[str, Any]],
    *,
    max_intro: int = 420,
    max_method: int = 720,
    max_experiments: int = 560,
    max_limitations: int = 360,
) -> dict[str, Any]:
    """Deterministically extract compact, page-anchored academic sections for 2B synthesis.

    Returns a dictionary containing ``introduction``, ``method``, ``experiments``,
    ``limitations``, ``figure_captions`` (list[str]), ``page_count``, and ``full_corpus``
    (normalized text across extracted pages for deterministic anti-hallucination verification).
    """
    buckets: dict[str, list[tuple[int, str]]] = {
        "introduction": [],
        "method": [],
        "experiments": [],
        "limitations": [],
    }
    captions: list[str] = []
    seen_captions: set[str] = set()
    full_pages: list[tuple[int, str]] = []
    current_bucket: str | None = None
    stopped_at_refs = False
    page_count = 0

    for seg in segments:
        raw_text = str(seg.get("text") or "")
        page_num = seg.get("page")
        page = int(page_num) if isinstance(page_num, int) and page_num >= 1 else page_count + 1
        page_count = max(page_count, page)
        cleaned = _clean_page_text(raw_text)
        if not cleaned:
            continue
        full_pages.append((page, cleaned))

        for cap_match in _FIGURE_CAPTION_RE.finditer(cleaned):
            cap = " ".join(cap_match.group(1).split()).strip()
            # Keep up to the first complete sentence after the label colon/period (<=180 chars).
            colon = re.search(r"[:.]\s+", cap)
            if colon:
                sent_end = cap.find(". ", colon.end() + 12)
                if 0 < sent_end <= 180:
                    cap = cap[: sent_end + 1]
            if len(cap) > 180:
                cap = cap[:178].rsplit(" ", 1)[0].rstrip(",;:") + "…"
            cap_key = cap[:50].casefold()
            if cap_key not in seen_captions and len(captions) < 4:
                seen_captions.add(cap_key)
                captions.append(f"P.{page} {cap}")

        if stopped_at_refs:
            continue

        for line in cleaned.splitlines():
            if _REFERENCES_STOP_RE.match(line):
                stopped_at_refs = True
                break
            heading_match = _SECTION_HEADING_RE.match(line)
            if heading_match:
                mapped = _classify_heading(heading_match.group(1))
                current_bucket = mapped
                continue
            # Also catch numbered section headings like "3. Method: MIMPA" or "4 Experiments"
            numbered = re.match(
                r"^(?:\d+(?:\.\d+)?|[IVX]+)\.?\s+"
                r"(Introduction|Method\w*|Approach|Framework|Threat\s+Model|Attack\s+Design|"
                r"Experiment\w*|Evaluation|Results|Ablation\w*|Limitation\w*|Discussion|Conclusion\w*)\b",
                line,
                re.I,
            )
            if numbered and len(line) <= 90:
                current_bucket = _classify_heading(numbered.group(1))
                continue
            if current_bucket is None:
                continue
            # Skip short table/numeric fragments when collecting narrative section text.
            if len(line) < 28 or sum(ch.isalpha() for ch in line) < 16:
                continue
            # Keep bounded buffer per bucket to stay fast even on 40-page papers.
            if sum(len(t) for _, t in buckets[current_bucket]) < 2400:
                buckets[current_bucket].append((page, line))

    # Fallback: if a non-standard PDF lacked recognized headings, sample early/middle/late pages.
    if not any(buckets.values()) and full_pages:
        first_page, first_text = full_pages[0]
        buckets["introduction"].append((first_page, first_text[:800]))
        if len(full_pages) >= 3:
            mid = len(full_pages) // 2
            mid_page, mid_text = full_pages[mid]
            buckets["method"].append((mid_page, mid_text[:1000]))
        if len(full_pages) >= 4:
            late_page, late_text = full_pages[-2]
            buckets["experiments"].append((late_page, late_text[:900]))

    return {
        "introduction": _trim_excerpt(buckets["introduction"], max_intro),
        "method": _trim_excerpt(buckets["method"], max_method),
        "experiments": _trim_excerpt(buckets["experiments"], max_experiments),
        "limitations": _trim_excerpt(buckets["limitations"], max_limitations),
        "figure_captions": captions,
        "page_count": page_count,
        "full_corpus": "\n".join(text for _, text in full_pages)[:60000],
    }
