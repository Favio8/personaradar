"""Normalisation, ranking and coverage helpers for academic topic research."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from app.schemas.topics import AcademicConfig, KbDraft

MAX_SOURCE_ABSTRACT_CHARS = 1200


class AcademicPipelineError(RuntimeError):
    pass


def merge_and_rank(
    imported: list[dict[str, Any]],
    crossref: list[dict[str, Any]],
    *,
    topic: str,
    config: AcademicConfig,
) -> list[dict[str, Any]]:
    keywords = [
        item.strip().lower() for item in [*config.keywords_zh, *config.keywords_en] if item.strip()
    ]
    current_year = datetime.now(UTC).year
    merged: dict[str, dict[str, Any]] = {}
    for raw in [*imported, *crossref]:
        title = str(raw.get("title") or "").strip()
        if not title:
            continue
        year = raw.get("year")
        if isinstance(year, int) and (
            (config.year_from and year < config.year_from)
            or (config.year_to and year > config.year_to)
        ):
            continue
        doi = str(raw.get("doi") or "").strip().lower() or None
        author_key = _title_key(str((raw.get("authors") or [""])[0]))
        key = doi or f"{_title_key(title)}:{year or ''}:{author_key}"
        if key in merged:
            existing = merged[key]
            if not existing.get("abstract") and raw.get("abstract"):
                existing["abstract"] = raw["abstract"]
            continue
        merged[key] = {
            "title": title[:500],
            "authors": list(raw.get("authors") or [])[:30],
            "year": year if isinstance(year, int) and 1900 <= year <= 2100 else None,
            "venue": str(raw.get("venue") or "").strip()[:300] or None,
            "doi": doi,
            "abstract": str(raw.get("abstract") or "").strip()[:8000] or None,
            "url": str(raw.get("url") or "").strip()[:1000] or None,
            "keywords": list(raw.get("keywords") or [])[:20],
            "doc_type": str(raw.get("doc_type") or "").strip()[:30] or None,
            "source": str(raw.get("source") or "manual")[:30],
            "provider": str(raw.get("provider") or raw.get("source") or "manual")[:30],
            "citation_count": int(raw.get("citation_count") or 0),
        }
    scored: list[tuple[float, dict[str, Any]]] = []
    for document in merged.values():
        score = _score(document, keywords, current_year)
        scored.append((score, document))
    scored.sort(
        key=lambda item: (
            -item[0],
            -(item[1].get("year") or 0),
            str(item[1].get("title") or ""),
        )
    )
    limit = min(config.max_documents, len(scored))
    result: list[dict[str, Any]] = []
    for score, document in scored[:limit]:
        result.append({**document, "relevance_score": round(score, 1)})
    return result


def _score(document: dict[str, Any], keywords: list[str], current_year: int) -> float:
    text = f"{document.get('title') or ''} {document.get('abstract') or ''}".lower()
    hits = sum(1 for keyword in keywords if keyword and keyword in text)
    score = min(40.0, hits * 10.0)
    year = document.get("year")
    if isinstance(year, int):
        age = current_year - year
        if age <= 5:
            score += 20
        elif age <= 10:
            score += 10
        elif age <= 20:
            score += 5
    if document.get("venue"):
        score += 10
    abstract = document.get("abstract") or ""
    if len(abstract) >= 200:
        score += 10
    elif abstract:
        score += 5
    score += min(10.0, float(document.get("citation_count") or 0) / 50.0)
    if document.get("source") in {"manual", "cnki_export"}:
        score += 5
    return score


def to_sources(documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    fetched_at = datetime.now(UTC).isoformat()
    for index, document in enumerate(documents, 1):
        abstract = document.get("abstract") or ""
        doi = document.get("doi")
        url = document.get("url") or (f"https://doi.org/{doi}" if doi else "")
        citation_count = int(document.get("citation_count") or 0)
        sources.append(
            {
                "id": index,
                "candidate_key": doi or f"academic:{_title_key(str(document.get('title') or ''))}",
                "title": document.get("title") or "",
                "url": url,
                "content": abstract or "仅有题录，未提供摘要。",
                "kind": "paper",
                "provider": document.get("provider") or document.get("source") or "manual",
                "source_layer": "academic",
                "evidence": "abstract" if abstract else "metadata",
                "evidence_level": "abstract" if abstract else "metadata",
                "evidence_note": "用户导入/开放元数据摘要，出版状态需核对"
                if abstract
                else "仅有题录，未获取摘要",
                "citable": bool(abstract),
                "authors": list(document.get("authors") or []),
                "venue": document.get("venue"),
                "year": document.get("year"),
                "doi": doi,
                "document_type": document.get("doc_type"),
                "citation_count": citation_count,
                "relevance_score": document.get("relevance_score"),
                "fetched_at": fetched_at,
                "quality": {
                    "rule_score": document.get("relevance_score"),
                    "decision": "unreviewed",
                    "reason": "规则预排序，尚未进行独立语义筛选",
                },
            }
        )
    return sources


def coverage(documents: list[dict[str, Any]], config: AcademicConfig) -> dict[str, Any]:
    years = [item["year"] for item in documents if isinstance(item.get("year"), int)]
    by_year: dict[str, int] = {}
    by_type: dict[str, int] = {}
    by_provider: dict[str, int] = {}
    for document in documents:
        year = document.get("year")
        if isinstance(year, int):
            by_year[str(year)] = by_year.get(str(year), 0) + 1
        doc_type = str(document.get("doc_type") or "unknown")
        by_type[doc_type] = by_type.get(doc_type, 0) + 1
        provider = str(document.get("provider") or "unknown")
        by_provider[provider] = by_provider.get(provider, 0) + 1
    with_abstract = sum(1 for item in documents if item.get("abstract"))
    imported = sum(1 for item in documents if item.get("source") in {"manual", "cnki_export"})
    gaps: list[str] = []
    if not documents:
        gaps.append("未获得任何学术文献")
    if with_abstract < len(documents):
        gaps.append(f"{len(documents) - with_abstract} 篇仅有题录，核心结论需谨慎")
    if len(documents) < 5:
        gaps.append(f"文献量偏少（{len(documents)} 篇），覆盖有限")
    if config.year_from and years and min(years) > config.year_from:
        gaps.append(f"最早文献为 {min(years)}，早于 {config.year_from} 的文献缺失")
    return {
        "total": len(documents),
        "with_abstract": with_abstract,
        "imported": imported,
        "open_metadata": len(documents) - imported,
        "by_year": dict(sorted(by_year.items())),
        "by_type": by_type,
        "by_provider": by_provider,
        "year_min": min(years) if years else None,
        "year_max": max(years) if years else None,
        "gaps": gaps,
    }


def prompt_documents(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": source["id"],
            "title": source.get("title"),
            "authors": source.get("authors"),
            "venue": source.get("venue"),
            "year": source.get("year"),
            "doi": source.get("doi"),
            "document_type": source.get("document_type"),
            "citation_count": source.get("citation_count"),
            "evidence": source.get("evidence"),
            "abstract": (source.get("content") or "")[:MAX_SOURCE_ABSTRACT_CHARS],
        }
        for source in sources
    ]


def validate_survey_citations(body: Any, sources: list[dict[str, Any]]) -> None:
    valid = {int(source["id"]) for source in sources}
    for section in body.sections:
        if any(int(item) not in valid for item in section.source_ids):
            raise AcademicPipelineError(f"综述章节「{section.title}」包含无效引用")
        if not section.source_ids:
            raise AcademicPipelineError(f"综述章节「{section.title}」没有有效引用")


def sanitize_kb_entries(draft: KbDraft, sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    valid = {int(source["id"]) for source in sources}
    entries: list[dict[str, Any]] = []
    for entry in draft.entries:
        citations = [int(item) for item in entry.source_ids if int(item) in valid]
        if not citations:
            continue
        entries.append(
            {
                "category": entry.category,
                "question": entry.question,
                "short_answer": entry.short_answer,
                "answer_md": entry.answer,
                "citations": citations,
                "confidence": entry.confidence,
            }
        )
        if len(entries) >= 60:
            break
    return entries


def retrieve_entries(
    entries: list[dict[str, Any]], question: str, *, limit: int = 8
) -> list[dict[str, Any]]:
    terms = _terms(question)
    if not terms:
        return entries[:limit]
    scored: list[tuple[int, str, dict[str, Any]]] = []
    for entry in entries:
        text = " ".join(
            str(entry.get(key) or "")
            for key in ("question", "short_answer", "answer_md", "category")
        ).lower()
        score = sum(1 for term in terms if term in text)
        if entry.get("category") in terms:
            score += 2
        if score > 0 and entry.get("confidence") == "high":
            score += 1
        scored.append((score, str(entry.get("question") or ""), entry))
    scored.sort(key=lambda item: (-item[0], item[1]))
    matched = [item[2] for item in scored if item[0] > 0][:limit]
    return matched


def _terms(value: str) -> list[str]:
    text = value.lower()
    terms = {term for term in re.split(r"[^\w\u4e00-\u9fff]+", text) if len(term) >= 2}
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
        for index in range(len(run) - 1):
            terms.add(run[index : index + 2])
    return [term for term in terms if term]


def _title_key(title: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", title.lower())[:160]
