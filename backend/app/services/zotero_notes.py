"""Prepare unified, clean 5-section Zotero reading notes and recommendation notes."""

from __future__ import annotations

import hashlib
import html
import json
import logging
import re
from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import MemberAccount, MemberProfile, MemberRecommendation, Paper, PaperSummary
from app.db.models_paper_insights import PaperDocument, PaperReview
from app.services.cards import venue_from_raw
from app.services.llm_service import LlmConfigurationError, LlmService, check_llm_config
from app.services.material_candidates import review_source_visible
from app.services.paper_decision import _sanitize_deep_note
from app.services.pdf_sections import extract_pdf_sections
from app.services.safe_http import safe_article_url
from app.services.zotero_client import _merge_findings_and_results, _render_comparisons_table

logger = logging.getLogger(__name__)
TEMPLATE_VERSION = "reading-v3"

_INTERNAL = re.compile(
    r"\b(?:exact_match|direct_match|semantic_match|keyword_match|profile_match|"
    r"(?:text|vision|critic)_model|policy_version|raw_relevance|"
    r"source_id|locator|document[-_]\d+|minicpm-decision-v[\w.-]+)\b|openbmb/minicpm|"
    r"(?:^|[·;；])\s*(?:来源|页码|位置|观察)\s*[:： ]|"
    r"\bemotion\s+threshold\s*=|\bAAS\([^)]*\)\s*=",
    re.IGNORECASE,
)
_INTERNAL_METHOD_ONLY = frozenset(
    {"exact_match", "direct_match", "semantic_match", "keyword_match", "profile_match"}
)
_CHINESE = re.compile(r"[\u3400-\u9fff]")
_CODE_LINK = re.compile(
    r"(?:source code|(?:our |the )?code|implementation|代码)"
    r"\s*(?:(?:is|will be)\s+)?(?:available|released|开源|公开|见|在)?"
    r"\s*(?:at|from|on|于|[:：])?\s*(https?://[^\s<>]+)",
    re.IGNORECASE,
)


def _clean(value: Any, *, chinese: bool = False) -> str:
    if not isinstance(value, str):
        return ""
    stripped = value.strip()
    if not stripped or stripped.casefold() in _INTERNAL_METHOD_ONLY:
        return ""
    sentences = re.split(r"(?<=[。！？])|\n+", stripped)
    clean: list[str] = []
    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence or _INTERNAL.search(sentence):
            continue
        if "=" in sentence and " · " in sentence and not _CHINESE.search(sentence):
            continue
        fragments = [fragment.strip() for fragment in sentence.split(" · ")]
        sentence = " · ".join(
            fragment
            for fragment in fragments
            if fragment and ("=" not in fragment or _CHINESE.search(fragment))
        )
        if sentence and (not chinese or _CHINESE.search(sentence)):
            clean.append(sentence)
    return " ".join(clean)[:2400]


def _clean_list(values: Any, *, limit: int = 6) -> list[str]:
    if not isinstance(values, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in values:
        text = _clean(raw)
        if not text:
            continue
        key = text.casefold()
        if key not in seen:
            seen.add(key)
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _safe_url(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    try:
        return safe_article_url(value) or ""
    except ValueError:
        return ""


def _link(url: str) -> str:
    escaped = html.escape(url, quote=True)
    return f'<a href="{escaped}">{escaped}</a>' if escaped else ""


def latest_paper_pdf_document(session: Session, paper_id: Any) -> PaperDocument | None:
    if not isinstance(paper_id, int):
        return None
    bind = getattr(session, "get_bind", lambda: None)()
    if (
        bind is not None
        and getattr(getattr(bind, "dialect", None), "name", "") == "sqlite"
        and not inspect(session.connection()).has_table("paper_documents")
    ):
        return None
    latest = session.scalar(
        select(PaperDocument)
        .where(PaperDocument.paper_id == paper_id, PaperDocument.mime == "application/pdf")
        .order_by(PaperDocument.created_at.desc())
        .limit(1)
    )
    return latest if isinstance(latest, PaperDocument) and latest.paper_id == paper_id else None


def recommendation_material(
    session: Session,
    paper: Paper,
    rec: MemberRecommendation | None,
    snapshot: dict[str, Any],
) -> tuple[PaperDocument | None, dict[str, Any]]:
    if rec is not None and rec.review_id:
        review = session.get(PaperReview, rec.review_id)
        account_id = session.scalar(
            select(MemberAccount.id)
            .join(MemberProfile, MemberProfile.open_id == MemberAccount.open_id)
            .where(MemberProfile.id == rec.member_profile_id)
        )
        if (
            isinstance(review, PaperReview)
            and review.paper_id == paper.id
            and account_id is not None
            and review_source_visible(session, review.usage, account_id)
        ):
            document = session.get(PaperDocument, review.document_id)
            if isinstance(document, PaperDocument) and document.paper_id == paper.id:
                return document, review.result
    document_id = snapshot.get("document_id")
    if isinstance(document_id, str) and document_id:
        document = session.get(PaperDocument, document_id)
        if isinstance(document, PaperDocument) and document.paper_id == paper.id:
            return document, {}
    # Fallback: reuse any verified PDF already persisted for this paper (e.g. downloaded
    # during Zotero export or on-demand inspection even when snapshot.document_id was null).
    latest = latest_paper_pdf_document(session, paper.id)
    if latest is not None:
        return latest, {}
    return None, {}


def _extract_declared_code(document: PaperDocument | None) -> str:
    if document is None or not isinstance(document.segments, list):
        return ""
    for segment in document.segments:
        text = str(segment.get("text") or "") if isinstance(segment, dict) else ""
        match = _CODE_LINK.search(text)
        if match and (url := _safe_url(match.group(1).rstrip(".,;。)"))):
            return url
    return ""


def _compact_pdf_sections(document: PaperDocument | None) -> dict[str, Any]:
    if document is None or not isinstance(document.segments, list) or not document.segments:
        return {
            "introduction": "",
            "method": "",
            "experiments": "",
            "limitations": "",
            "figure_captions": [],
            "page_count": 0,
        }
    extracted = extract_pdf_sections(document.segments)
    return {
        "introduction": str(extracted.get("introduction") or ""),
        "method": str(extracted.get("method") or ""),
        "experiments": str(extracted.get("experiments") or ""),
        "limitations": str(extracted.get("limitations") or ""),
        "figure_captions": list(extracted.get("figure_captions") or [])[:4],
        "page_count": int(extracted.get("page_count") or 0),
    }


def _clean_deep_note_dict(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    cleaned = {
        "one_liner": _clean(raw.get("one_liner")),
        "problem_statement": _clean(raw.get("problem_statement")),
        "method_breakdown": _clean_list(raw.get("method_breakdown"), limit=4),
        "experimental_setup": _clean(raw.get("experimental_setup")),
        "main_findings": _clean_list(raw.get("main_findings"), limit=4),
        "limitations": _clean_list(raw.get("limitations"), limit=3),
        "direction_takeaways": _clean_list(raw.get("direction_takeaways"), limit=3),
    }
    if not (
        cleaned["one_liner"]
        or cleaned["problem_statement"]
        or cleaned["method_breakdown"]
        or cleaned["main_findings"]
    ):
        return None
    return cleaned


def _clean_table_comparisons(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw[:6]:
        if not isinstance(item, dict):
            continue
        metric = str(item.get("metric") or "").strip()
        ours_val = str(item.get("ours_value") or "").strip()
        if not metric or not ours_val:
            continue
        out.append(
            {
                "page": item.get("page"),
                "locator": str(item.get("locator") or "").strip(),
                "metric": metric,
                "ours_row": str(item.get("ours_row") or "").strip(),
                "ours_value": ours_val,
                "baseline_row": str(item.get("baseline_row") or "").strip(),
                "baseline_value": str(item.get("baseline_value") or "").strip(),
                "delta": str(item.get("delta") or "—").strip(),
                "summary": str(item.get("summary") or "").strip(),
            }
        )
    return out


def build_note_context(
    session: Session,
    paper: Paper,
    rec: MemberRecommendation | None,
    snapshot: dict[str, Any],
    *,
    summary: PaperSummary | None = None,
) -> dict[str, Any]:
    document, review = recommendation_material(session, paper, rec, snapshot)
    sections = _compact_pdf_sections(document)
    declared_code = _extract_declared_code(document)
    code = next(
        (
            url
            for asset in review.get("assets", [])
            if asset.get("kind") == "code" and asset.get("ownership") == "official"
            if (url := _safe_url(asset.get("url")))
        ),
        declared_code,
    )
    abstract = (paper.abstract or "").strip()
    if not code and (match := _CODE_LINK.search(abstract)):
        code = _safe_url(match.group(1).rstrip(".,;。)"))
    directions = list(
        dict.fromkeys(
            name
            for hit in (rec.direction_evidence or [] if rec else [])
            if isinstance(hit, dict) and (name := _clean(hit.get("direction_name")))
        )
    )[:4]
    raw_decision = snapshot.get("decision")
    decision: dict[str, Any] = raw_decision if isinstance(raw_decision, dict) else {}
    summary_zh = _clean(
        decision.get("summary_zh") or (summary.summary_zh if summary else "") or ""
    )
    core_method = _clean(
        decision.get("core_method") or (summary.method if summary else "") or ""
    )
    must_read_reason = _clean(
        decision.get("must_read_reason") or (rec.reason if rec else "") or ""
    )
    key_results = _clean_list(
        list(decision.get("key_results") or (summary.contributions if summary else []) or []),
        limit=5,
    )
    topic_fit = _clean_list(list(decision.get("topic_fit") or []), limit=6)
    summary_limits = _clean(summary.limitations if summary else "")
    deep_note = _clean_deep_note_dict(snapshot.get("deep_note"))
    comparisons = _clean_table_comparisons(snapshot.get("table_comparisons"))
    has_fulltext = bool(
        sections["introduction"]
        or sections["method"]
        or sections["experiments"]
        or sections["limitations"]
        or sections["page_count"] > 0
    )
    return {
        "title": paper.title,
        "authors": ", ".join(paper.authors or []),
        "venue": venue_from_raw(paper.raw) or ("arXiv 预印本" if paper.source == "arxiv" else ""),
        "year": str(paper.published_at.year) if paper.published_at else "",
        "paper_url": _safe_url(paper.url),
        "code_url": code,
        "abstract": abstract[:2200],
        "document_id": document.id if document is not None else None,
        "has_fulltext": has_fulltext,
        "pdf_sections": sections,
        "directions": directions,
        "deep_note": deep_note,
        "table_comparisons": comparisons,
        "summary_zh": summary_zh,
        "core_method": core_method,
        "must_read_reason": must_read_reason,
        "key_results": key_results,
        "topic_fit": topic_fit,
        "summary_limitations": summary_limits,
    }


def reading_version(context: dict[str, Any]) -> str:
    payload = json.dumps(context, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return TEMPLATE_VERSION + "-" + hashlib.sha256(payload.encode()).hexdigest()[:48]


def recommendation_note(rec: MemberRecommendation | None, snapshot: dict[str, Any]) -> str:
    decision = snapshot.get("decision") or {}
    parts = ["<h1>推荐理由</h1>"]
    distinct = list(
        dict.fromkeys(
            filter(
                None,
                (
                    _clean(rec.reason) if rec else "",
                    _clean(decision.get("must_read_reason")),
                ),
            )
        )
    )
    parts.extend(f"<p>{html.escape(reason)}</p>" for reason in distinct)
    if not distinct:
        parts.append("<p>该次推荐暂无可用理由。</p>")
    topics = list(dict.fromkeys(filter(None, map(_clean, decision.get("topic_fit") or []))))
    if topics:
        parts.append("<h2>课题结合点</h2><ul>")
        parts.extend(f"<li>{html.escape(topic)}</li>" for topic in topics)
        parts.append("</ul>")
    return "".join(parts)


def render_reading_note(
    context: dict[str, Any], deep_note: dict[str, Any] | None = None
) -> str:
    """Render a clean 5-section Chinese deep reading note with zero placeholder walls."""
    note_data = (
        _clean_deep_note_dict(deep_note)
        if deep_note is not None
        else _clean_deep_note_dict(context.get("deep_note"))
    )
    comparisons = _clean_table_comparisons(context.get("table_comparisons"))
    summary_zh = _clean(context.get("summary_zh"))
    core_method = _clean(context.get("core_method"))
    must_read_reason = _clean(context.get("must_read_reason"))
    key_results = _clean_list(context.get("key_results"), limit=5)
    topic_fit = _clean_list(context.get("topic_fit"), limit=6)
    directions = _clean_list(context.get("directions"), limit=4)
    summary_limits = _clean(context.get("summary_limitations"))
    abstract = str(context.get("abstract") or "").strip()

    parts = ["<h1>阅读笔记</h1><ul>"]
    parts.append(f"<li><strong>题目：</strong>{html.escape(str(context.get('title') or ''))}</li>")
    bib = " / ".join(
        html.escape(str(context.get(k)))
        for k in ("authors", "venue", "year")
        if str(context.get(k) or "").strip()
    )
    if bib:
        parts.append(f"<li><strong>作者 / 来源 / 年份：</strong>{bib}</li>")
    link_bits = []
    if paper_link := _link(str(context.get("paper_url") or "")):
        link_bits.append(paper_link)
    if code_link := _link(str(context.get("code_url") or "")):
        link_bits.append(f"代码：{code_link}")
    if link_bits:
        parts.append(f"<li><strong>链接：</strong>{' · '.join(link_bits)}</li>")
    parts.append("</ul>")

    def _add_list(items: list[str]) -> None:
        if items:
            parts.append("<ul>" + "".join(f"<li>{html.escape(v)}</li>" for v in items) + "</ul>")

    body_added = False
    if note_data:
        one_liner = note_data["one_liner"]
        problem = note_data["problem_statement"]
        if one_liner or problem or summary_zh:
            body_added = True
            parts.append("<h2>一、一句话定位与核心痛点</h2>")
            if one_liner:
                parts.append(f"<blockquote>{html.escape(one_liner)}</blockquote>")
            if problem:
                parts.append(f"<p>{html.escape(problem)}</p>")
            if summary_zh and summary_zh not in (one_liner, problem):
                parts.append(f"<p>{html.escape(summary_zh)}</p>")

        method_breakdown = note_data["method_breakdown"]
        if core_method or method_breakdown:
            body_added = True
            parts.append("<h2>二、方法框架拆解</h2>")
            if core_method:
                parts.append(f"<p><strong>核心方法：</strong>{html.escape(core_method)}</p>")
            _add_list(method_breakdown)

        setup = note_data["experimental_setup"]
        table_html = _render_comparisons_table(comparisons)
        findings = _merge_findings_and_results(
            note_data["main_findings"], key_results, comparisons
        )
        if setup or table_html or findings:
            body_added = True
            parts.append("<h2>三、实验设置与已核验核心结果</h2>")
            if setup:
                parts.append(f"<p><strong>实验设置：</strong>{html.escape(setup)}</p>")
            if table_html:
                parts.append(table_html)
            _add_list(findings)

        takeaways = note_data["direction_takeaways"]
        tags = topic_fit or directions
        if must_read_reason or takeaways or tags:
            body_added = True
            parts.append("<h2>四、与你课题的结合点与可借鉴之处</h2>")
            if must_read_reason:
                parts.append(f"<p>{html.escape(must_read_reason)}</p>")
            _add_list(takeaways)
            if tags:
                parts.append(
                    f"<p><strong>关联方向术语：</strong>{html.escape(' · '.join(tags))}</p>"
                )

        lims = note_data["limitations"] or ([summary_limits] if summary_limits else [])
        if lims:
            body_added = True
            parts.append("<h2>五、局限性与风险边界</h2>")
            _add_list(lims)
    else:
        if summary_zh:
            body_added = True
            parts.append("<h2>一、一句话定位与核心痛点</h2>")
            parts.append(f"<p>{html.escape(summary_zh)}</p>")
        if core_method:
            body_added = True
            parts.append("<h2>二、方法框架拆解</h2>")
            parts.append(f"<p>{html.escape(core_method)}</p>")
        table_html = _render_comparisons_table(comparisons)
        findings = _merge_findings_and_results([], key_results, comparisons)
        if table_html or findings:
            body_added = True
            parts.append("<h2>三、实验设置与已核验核心结果</h2>")
            if table_html:
                parts.append(table_html)
            _add_list(findings)
        tags = topic_fit or directions
        if must_read_reason or tags:
            body_added = True
            parts.append("<h2>四、与你课题的结合点与可借鉴之处</h2>")
            if must_read_reason:
                parts.append(f"<p>{html.escape(must_read_reason)}</p>")
            if tags:
                parts.append(
                    f"<p><strong>关联方向术语：</strong>{html.escape(' · '.join(tags))}</p>"
                )
        if summary_limits:
            body_added = True
            parts.append("<h2>五、局限性与风险边界</h2>")
            parts.append(f"<p>{html.escape(summary_limits)}</p>")

    if not body_added and abstract:
        parts.append("<h2>一、论文摘要</h2>")
        parts.append(f"<p>{html.escape(abstract)}</p>")

    return "".join(parts)


def prepare_reading_note_with_artifact(
    context: dict[str, Any], settings: Settings
) -> tuple[str, dict[str, Any] | None]:
    """Synthesize or reuse a clean 5-section deep reading note and return (html, deep_note)."""
    existing_deep = _clean_deep_note_dict(context.get("deep_note"))
    if existing_deep is not None:
        return render_reading_note(context, deep_note=existing_deep), existing_deep

    sections = context.get("pdf_sections")
    sections = sections if isinstance(sections, dict) else {}
    abstract = str(context.get("abstract") or "").strip()
    has_material = bool(
        abstract
        or sections.get("introduction")
        or sections.get("method")
        or sections.get("experiments")
        or sections.get("limitations")
    )
    synthesized: dict[str, Any] | None = None
    if has_material:
        try:
            check_llm_config(settings)
        except LlmConfigurationError:
            logger.warning("Zotero reading note skipped LLM synthesis: model config unavailable")
        else:
            limits = settings.model_copy(
                update={
                    field: min(getattr(settings, field), 120)
                    for field in (
                        "ollama_timeout_seconds",
                        "openai_timeout_seconds",
                        "fallback_llm_timeout_seconds",
                    )
                }
            )
            model = LlmService(limits, priority="interactive")
            comparisons = _clean_table_comparisons(context.get("table_comparisons"))
            directions = _clean_list(context.get("directions"), limit=4)
            topic_fit = _clean_list(context.get("topic_fit"), limit=6)
            try:
                raw_note = model.synthesize_deep_reading_note(
                    title=str(context.get("title") or ""),
                    abstract=abstract,
                    pdf_sections=sections,
                    verified_comparisons=[c["summary"] for c in comparisons if c.get("summary")],
                    verified_observations=_clean_list(context.get("key_results"), limit=5),
                    direction_name=directions[0] if directions else "当前研究方向",
                    verified_direction_terms=topic_fit or directions,
                )
                corpus_parts = [
                    str(context.get("title") or ""),
                    abstract,
                    str(sections.get("introduction") or ""),
                    str(sections.get("method") or ""),
                    str(sections.get("experiments") or ""),
                    str(sections.get("limitations") or ""),
                    *[c["summary"] for c in comparisons if c.get("summary")],
                ]
                synthesized = _sanitize_deep_note(
                    raw_note,
                    title=str(context.get("title") or ""),
                    full_corpus="\n".join(p for p in corpus_parts if p),
                    direction_terms=[],
                    term_aliases=None,
                    figure_captions=list(sections.get("figure_captions") or []),
                    page_count=int(sections.get("page_count") or 0),
                )
                if synthesized is None:
                    logger.warning(
                        "Zotero reading note synthesis returned no grounded fields; "
                        "falling back to structured summary"
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Zotero reading note synthesis failed (%s); falling back to structured summary",
                    type(exc).__name__,
                )
    return render_reading_note(context, deep_note=synthesized), synthesized


def prepare_reading_note(context: dict[str, Any], settings: Settings) -> str:
    note_html, _ = prepare_reading_note_with_artifact(context, settings)
    return note_html
