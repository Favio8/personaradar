"""Evidence-backed decisions for personal paper scans."""

import logging
import re
import unicodedata
from collections.abc import Callable
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, StrictBool, StrictInt, ValidationError

from app.core.config import Settings
from app.db.models import MemberProfile, Paper
from app.db.models_paper_insights import PaperDocument
from app.schemas.llm import EvidenceItem, PaperDecision
from app.services import paper_documents
from app.services.jobs import JobCancelledError, ScanTimeoutError
from app.services.llm_service import LlmConfigurationError, LlmService, LlmUnavailableError
from app.services.pdf_sections import extract_pdf_sections
from app.services.pdf_table_evidence import (
    caption_table_label,
    corroborate_table_cells,
    focused_table_crop,
    format_table_comparisons,
    matches_table_target,
    page_has_table_caption,
    page_table_crops,
    salient_table_cell_targets,
    table_crop,
)
from app.services.profile_learning import (
    build_context_keywords,
    build_inferred_negative_topics,
)
from app.services.recommendation_text import (
    ensure_paper_summary,
    sanitize_core_method,
    sanitize_direction_focus,
    strip_ungrounded_sentences,
    truncate_at_sentence_boundary,
)
from app.services.text_grounding import (
    concise_direction_terms,
    dedupe_grounded_topic_fit,
    find_duplicate_parallel_terms,
    find_numeric_binding_issues,
    find_shared_overlap_concepts,
    find_ungrounded_terms_in_text,
    find_unsupported_assertions,
    ground_direction_terms_in_paper,
    is_invalid_chinese_summary,
    is_term_checkable,
    repair_duplicate_parallel_terms,
    repair_polarity_flips,
    sanitize_numeric_sentences,
    strip_unsupported_assertions,
)

DECISION_POLICY_VERSION = "minicpm-decision-v5"
logger = logging.getLogger(__name__)
MUST_READ_THRESHOLD = 80
DAILY_DIGEST_THRESHOLD = 65


class VisualInspection(BaseModel):
    sufficient: StrictBool
    reason: str
    evidence: list[EvidenceItem]


class VisualFollowup(BaseModel):
    action: Literal["inspect_page", "stop"]
    page: StrictInt | None
    reason: str = Field(max_length=280)


def uses_visual_followup(settings: Settings) -> bool:
    """Enable the single-model review path when both roles use local MiniCPM-V 4.7."""
    tag = settings.minicpm_vision_model.strip()
    return (
        settings.llm_provider == "ollama"
        and tag == settings.minicpm_text_model.strip()
        and tag.partition(":")[0] == "openbmb/minicpm-v4.7"
        and urlsplit(settings.ollama_base_url).hostname in {"127.0.0.1", "localhost", "::1"}
    )


class CriticResult(BaseModel):
    critic_passed: StrictBool
    critic_reason: str


def inspect_visual_evidence(
    llm: LlmService,
    paper: Paper,
    pdf_bytes: bytes | None,
    pages: list[int],
    *,
    source_id: str = "document-1",
    requested_table: str | None = None,
    focus: str = "",
) -> tuple[list[EvidenceItem], str, str | None]:
    selected = list(dict.fromkeys(p for p in pages if p >= 1))[:3]
    if pdf_bytes is None or not selected:
        return [], "未提供可核查的 PDF 图表页。", None
    crop = None
    target = None
    if requested_table and len(selected) == 1:
        located = (
            focused_table_crop(pdf_bytes, selected[0], requested_table, focus) if focus else None
        )
        if located:
            crop, target = located
        else:
            crop = table_crop(pdf_bytes, selected[0], requested_table)
    pairs: list[tuple[int, str]]
    if crop is not None:
        image_kwargs: dict[str, Any] = {"crop": crop}
        if target:
            image_kwargs["min_side"] = 96
        pairs = paper_documents.page_image_pairs(pdf_bytes, selected, **image_kwargs)
    else:
        # When no specific table was requested, locate salient visible data cells on
        # detected table pages (prioritizing Ours + same-column Baseline pair) so small
        # local VLMs blindly transcribe high-res single-cell crops and corroborate against PDF text.
        cell_plan: list[tuple[int, tuple[float, float, float, float], tuple[str, str, str]]] = []
        for page in selected:
            for cell_crop, cell_target in salient_table_cell_targets(
                pdf_bytes,
                page,
                paper_title=paper.title,
                paper_abstract=paper.abstract or "",
                max_targets=2,
                pair_baseline=True,
            ):
                cell_plan.append((page, cell_crop, cell_target))
        if cell_plan:
            confirmed_cells: list[EvidenceItem] = []
            model: str | None = None
            confirmed_by_page: dict[int, list[tuple[str, str]]] = {}
            # Prefer confirming the primary page's Ours + Baseline pair (same table & metric),
            # then sample up to one additional table page (max 4 VLM calls, max 3 cells).
            ordered_plan: list[
                tuple[int, tuple[float, float, float, float], tuple[str, str, str]]
            ] = []
            for page in selected:
                per_page = [entry for entry in cell_plan if entry[0] == page]
                if (
                    len(per_page) >= 2
                    and per_page[0][2][0] == per_page[1][2][0]
                    and per_page[0][2][2] == per_page[1][2][2]
                ):
                    ordered_plan.extend(per_page[:2])
                elif per_page:
                    ordered_plan.append(per_page[0])
            for page in selected:
                per_page = [entry for entry in cell_plan if entry[0] == page]
                for entry in per_page:
                    if entry not in ordered_plan:
                        ordered_plan.append(entry)
            attempts = 0
            for page, cell_crop, cell_target in ordered_plan:
                if attempts >= 4 or len(confirmed_cells) >= 3:
                    break
                page_hits = confirmed_by_page.get(page, [])
                same_table_metric_pair = (
                    len(page_hits) == 1
                    and page_hits[0] == (cell_target[0], cell_target[2])
                    and len(confirmed_by_page) == 1
                )
                if page_hits and not same_table_metric_pair:
                    continue
                rendered_pairs = paper_documents.page_image_pairs(
                    pdf_bytes, [page], max_side=480, crop=cell_crop, min_side=96
                )
                if not rendered_pairs:
                    continue
                attempts += 1
                try:
                    raw_reply = VisualInspection.model_validate(
                        llm.inspect_paper_visuals(
                            paper_title=paper.title,
                            source_id=source_id,
                            pages=[p for p, _ in rendered_pairs],
                            images=[img for _, img in rendered_pairs],
                            target=cell_target,
                        )
                    )
                except ValueError:
                    continue
                except LlmUnavailableError:
                    if confirmed_cells:
                        break
                    raise
                model = llm.last_call_metadata.get("model") or llm.model_in_use(vision=True)
                page_items = [
                    item
                    for item in raw_reply.evidence
                    if item.source_id == source_id and item.page == page
                ]
                if page_items and raw_reply.sufficient:
                    verified = corroborate_table_cells(pdf_bytes, page_items)
                    seen_keys = {
                        (ev.source_id, ev.page, ev.locator, ev.observed) for ev in confirmed_cells
                    }
                    fresh = [
                        ev
                        for ev in verified
                        if (ev.source_id, ev.page, ev.locator, ev.observed) not in seen_keys
                    ]
                    if fresh:
                        confirmed_cells.extend(fresh)
                        confirmed_by_page.setdefault(page, []).append(
                            (cell_target[0], cell_target[2])
                        )
            return (
                confirmed_cells,
                "已核对表格行、列与数值"
                if confirmed_cells
                else "可见表格中缺少可确认的行、列或对应读数",
                model,
            )

        detected = {
            page: page_table_crops(pdf_bytes, page) for page in selected
        }
        if any(detected.values()):
            pairs = []
            for page in selected:
                crops = detected.get(page) or []
                if crops:
                    rendered = paper_documents.page_image_pairs(
                        pdf_bytes, [page], max_side=1600, crop=crops[0][1], min_side=360
                    )
                else:
                    rendered = paper_documents.page_image_pairs(pdf_bytes, [page])
                if rendered:
                    pairs.extend(rendered)
        else:
            pairs = paper_documents.page_image_pairs(pdf_bytes, selected)
    if not pairs:
        return [], "未能渲染可核查的 PDF 图表页。", None
    rendered_pages = [page for page, _ in pairs]
    images = [image for _, image in pairs]
    visual_kwargs: dict[str, Any] = {}
    if focus:
        visual_kwargs["focus"] = focus
    if target:
        visual_kwargs["target"] = target
    result = VisualInspection.model_validate(
        llm.inspect_paper_visuals(
            paper_title=paper.title,
            source_id=source_id,
            pages=rendered_pages,
            images=images,
            **visual_kwargs,
        )
    )
    items = [
        item
        for item in result.evidence
        if item.source_id == source_id and item.page in rendered_pages
    ]
    model = llm.last_call_metadata.get("model") or llm.model_in_use(vision=True)
    if not items or not result.sufficient:
        return [], result.reason, model
    confirmed = corroborate_table_cells(pdf_bytes, items)
    if confirmed and requested_table:
        confirmed = [
            item for item in confirmed if matches_table_target(item, requested_table, focus)
        ]
        if not confirmed:
            return [], "已核对原文读数，但未确认研究目标指定的表格、行和指标。", model
    return (
        confirmed,
        "已核对表格行、列与数值" if confirmed else "可见表格中缺少可确认的行、列或对应读数",
        model,
    )


def inspect_with_followup(
    llm: LlmService,
    paper: Paper,
    pdf_bytes: bytes | None,
    pages: list[int],
    page_limit: int | None,
    trace: list[dict[str, Any]],
    requested_table: str | None = None,
    focus: str = "",
) -> tuple[list[EvidenceItem], str, str | None]:
    selected = list(dict.fromkeys(
        page for page in pages if page >= 1 and (page_limit is None or page <= page_limit)
    ))[:3]
    if not pdf_bytes or not selected:
        return [], "未提供可核查的 PDF 图表页。", None

    overview: dict[str, Any] = {"stage": "overview", "pages": selected}
    trace.append(overview)
    thumb_pairs = paper_documents.page_image_pairs(pdf_bytes, selected, max_side=640)
    if not thumb_pairs:
        overview.update(outcome="render_failed", reason="未能渲染可核查的 PDF 图表页。")
        return [], "未能渲染可核查的 PDF 图表页。", None
    rendered_pages = [page for page, _ in thumb_pairs]
    thumbs = [image for _, image in thumb_pairs]
    overview["pages"] = rendered_pages
    plan = VisualFollowup.model_validate(llm.plan_visual_followup(
        paper_title=paper.title, pages=rendered_pages, images=thumbs,
    ))
    model = llm.last_call_metadata.get("model") or llm.model_in_use(vision=True)
    overview.update(model=model, action=plan.action, reason=plan.reason)
    if plan.action == "stop":
        return [], plan.reason or "概览中缺少可核查的图表数据。", model
    if plan.page is None or plan.page not in rendered_pages:
        overview.update(outcome="invalid_page")
        return [], "补查页超出已提供的候选页。", model

    overview["target_page"] = plan.page
    followup: dict[str, Any] = {"stage": "followup", "pages": [plan.page]}
    trace.append(followup)
    items, reason, inspection_model = inspect_visual_evidence(
        llm, paper, pdf_bytes, [plan.page], requested_table=requested_table, focus=focus,
    )
    followup.update(
        model=inspection_model, outcome="confirmed" if items else "insufficient", reason=reason,
    )
    if items:
        followup["observations"] = [item.model_dump() for item in items]
    return items, reason, inspection_model


def _negative_match(keywords: list[str], corpus: str) -> bool:
    folded = corpus.casefold()
    return any(word.strip() and word.strip().casefold() in folded for word in keywords)


def _plain_text(value: str) -> str:
    text = unicodedata.normalize("NFKC", value)
    text = re.sub(r"\\(?:textbf|textit|emph)\{([^}]*)\}", r"\1", text)
    text = text.replace(r"\%", "%")
    return " ".join(text.split())


def _quote_excerpt(abstract: str, item: EvidenceItem) -> str:
    source = _plain_text(abstract)
    quote = _plain_text(item.observed)
    index = source.casefold().find(quote.casefold())
    return source[max(0, index - 200):index + len(quote) + 200] if quote and index >= 0 else ""


_BOILERPLATE_EVIDENCE_RE = re.compile(
    r"^(?:our\s+)?(?:code|source\s+code|implementation|project\s+page|dataset|weights?)\s+"
    r"(?:is|are)\s+(?:publicly\s+)?available\s+at\s+https?://|"
    r"^https?://\S+$",
    re.I,
)


def _clean_abstract_evidence(items: list[EvidenceItem], abstract: str) -> list[EvidenceItem]:
    """Keep verified, deduplicated, substantive abstract quotes (cap at 3)."""
    verified: list[EvidenceItem] = []
    seen: set[str] = set()
    for item in items:
        if not _quote_excerpt(abstract, item):
            continue
        key = _plain_text(item.observed).casefold()
        if not key or key in seen:
            continue
        seen.add(key)
        verified.append(item)
    substantive = [
        item for item in verified if not _BOILERPLATE_EVIDENCE_RE.search(_plain_text(item.observed))
    ]
    chosen = substantive or verified
    return chosen[:3]


def _strip_invalid_page_refs(text: str, page_count: int) -> str:
    """Remove hallucinated page references like [P.99] or 第 99 页 beyond the PDF length."""

    def _check_range(match: re.Match[str]) -> str:
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) else start
        if page_count <= 0 or start < 1 or end < start or end > page_count:
            return ""
        return match.group(0)

    cleaned = re.sub(
        r"\[P\.\s*(\d+)(?:\s*[-–—]\s*(?:P\.\s*)?(\d+))?\]", _check_range, text, flags=re.I
    )
    cleaned = re.sub(
        r"[（(]\s*第\s*(\d+)(?:\s*[-–—至到]\s*(\d+))?\s*页\s*[）)]", _check_range, cleaned
    )
    cleaned = re.sub(r"第\s*(\d+)(?:\s*[-–—至到]\s*(\d+))?\s*页", _check_range, cleaned)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def _sanitize_deep_note(
    raw: Any,
    *,
    title: str,
    full_corpus: str,
    direction_terms: list[str],
    term_aliases: dict[str, list[str]] | None,
    figure_captions: list[str],
    page_count: int,
) -> dict[str, Any] | None:
    """Deterministically ground every field of the 2B full-PDF deep reading note."""
    if not isinstance(raw, dict):
        return None

    def _clean_line(text: Any, *, max_chars: int) -> str:
        s = " ".join(str(text or "").split()).strip()
        if not s:
            return ""
        # Reject JSON-syntax garbage or pure English prose without Chinese explanation.
        if re.search(r"[{}]\s*,\s*[{}]|\A[}\]\s,.;。]+\Z", s):
            return ""
        cjk_count = len(re.findall(r"[\u3400-\u9fff]", s))
        if cjk_count < 4:
            return ""
        s = _strip_invalid_page_refs(s, page_count)
        s = repair_duplicate_parallel_terms(s, title=title, abstract=full_corpus)
        s = strip_unsupported_assertions(s, title=title, abstract=full_corpus)
        s = sanitize_numeric_sentences(
            s, title=title, abstract=full_corpus, allow_verbatim_fallback=False
        )
        s = repair_polarity_flips(s, title=title, abstract=full_corpus)
        if direction_terms and find_ungrounded_terms_in_text(
            s,
            title=title,
            abstract=full_corpus,
            direction_terms=direction_terms,
            term_aliases=term_aliases,
        ):
            s = strip_ungrounded_sentences(
                s,
                title=title,
                abstract=full_corpus,
                direction_terms=direction_terms,
                term_aliases=term_aliases,
            )
        s = re.sub(r"[;；,，]\s*([。！？])", r"\1", s)
        s = re.sub(r"[;；,，]+$", "。", s)
        if len(re.findall(r"[\u3400-\u9fff]", s)) < 4:
            return ""
        return truncate_at_sentence_boundary(s, max_chars) if s else ""

    def _clean_list(values: Any, *, max_items: int, max_chars: int) -> list[str]:
        if not isinstance(values, list):
            return []
        out: list[str] = []
        seen: set[str] = set()
        for v in values:
            cleaned = _clean_line(v, max_chars=max_chars)
            key = cleaned.casefold()
            if cleaned and key not in seen:
                seen.add(key)
                out.append(cleaned)
            if len(out) >= max_items:
                break
        return out

    one_liner = _clean_line(raw.get("one_liner"), max_chars=140)
    problem_statement = _clean_line(raw.get("problem_statement"), max_chars=300)
    method_breakdown = _clean_list(raw.get("method_breakdown"), max_items=4, max_chars=180)
    experimental_setup = _clean_line(raw.get("experimental_setup"), max_chars=240)
    main_findings = _clean_list(raw.get("main_findings"), max_items=3, max_chars=180)
    limitations = _clean_list(raw.get("limitations"), max_items=2, max_chars=160)
    direction_takeaways = _clean_list(raw.get("direction_takeaways"), max_items=2, max_chars=180)
    if not (one_liner or problem_statement or method_breakdown):
        return None
    return {
        "one_liner": one_liner,
        "problem_statement": problem_statement,
        "method_breakdown": method_breakdown,
        "experimental_setup": experimental_setup,
        "main_findings": main_findings,
        "limitations": limitations,
        "direction_takeaways": direction_takeaways,
        "figure_captions": figure_captions[:4],
        "page_count": page_count,
    }


def _fallback_abstract_evidence(abstract: str | None) -> list[EvidenceItem]:
    """Extract a short verbatim excerpt from the abstract when the decision model is offline."""
    cleaned = _plain_text(abstract or "")
    if not cleaned:
        return []
    snippet = cleaned[:240].strip()
    for sep in (". ", "。", "; "):
        pos = cleaned.find(sep)
        if 20 <= pos <= 240:
            snippet = cleaned[: pos + len(sep.strip())].strip()
            break
    item = EvidenceItem(
        source_id="abstract",
        page=None,
        locator="Abstract",
        observed=snippet,
    )
    return [item] if _quote_excerpt(abstract or "", item) else []


def validate_decision_gates(
    decision: PaperDecision,
    *,
    allowed_sources: dict[str, int | None],
    raw_threshold: int,
    negative_keywords: list[str],
    corpus: str,
    expected_profile_version: str | None = None,
    actual_profile_version: str | None = None,
    withdrawn: bool = False,
    duplicate: bool = False,
) -> tuple[bool, list[str]]:
    reasons = []
    if withdrawn:
        reasons.append("source_withdrawn")
    if duplicate:
        reasons.append("duplicate_paper")
    if (
        expected_profile_version
        and actual_profile_version
        and expected_profile_version != actual_profile_version
    ):
        reasons.append("profile_version_mismatch")
    if _negative_match(negative_keywords, corpus):
        reasons.append("negative_keyword_matched")
    if decision.raw_relevance < raw_threshold:
        reasons.append("below_raw_threshold")
    if decision.tier == "discard":
        reasons.append("tier_discarded")
    if not decision.critic_passed:
        reasons.append("critic_failed")
    for item in decision.evidence:
        limit = allowed_sources.get(item.source_id)
        if (
            item.source_id not in allowed_sources
            or (limit is None and item.page is not None)
            or (limit is not None and (item.page is None or not 1 <= item.page <= limit))
        ):
            reasons.append("invalid_evidence_reference")
            break
    if decision.tier == "must_read":
        if decision.raw_relevance < MUST_READ_THRESHOLD:
            reasons.append("must_read_below_threshold")
        if not any(item.source_id != "abstract" for item in decision.evidence):
            reasons.append("must_read_missing_fulltext_evidence")
    return not reasons, reasons


def _deterministic_text_critic(
    decision: PaperDecision,
    *,
    title: str,
    abstract: str,
    direction_terms: list[str],
    verified_observations: list[str],
    term_aliases: dict[str, list[str]] | None = None,
) -> list[str]:
    """Deterministic anti-hallucination critic over user-facing text claims."""
    issues: list[str] = []
    if is_invalid_chinese_summary(decision.summary_zh, title=title, abstract=abstract):
        issues.append("中文摘要为空、未翻译或仅复述英文标题")
    dup_terms = find_duplicate_parallel_terms(decision.summary_zh)
    if dup_terms:
        issues.append(f"摘要并列专有术语译名重复：{'、'.join(dup_terms[:3])}")

    if direction_terms and (title or abstract):
        field_texts = [
            ("摘要", decision.summary_zh),
            ("关键方法", decision.core_method),
            ("精读理由", decision.must_read_reason),
            ("关键结果", " ".join(decision.key_results)),
            ("课题结合点", " ".join(decision.topic_fit)),
        ]
        for label, text in field_texts:
            if not text:
                continue
            bad = find_ungrounded_terms_in_text(
                text,
                title=title,
                abstract=abstract,
                direction_terms=direction_terms,
                term_aliases=term_aliases,
            )
            if bad:
                issues.append(f"{label}包含摘要未提及的方向术语：{'、'.join(bad[:4])}")

    evidence_corpus = "\n".join([title, abstract, *verified_observations])
    for label, text in (
        ("摘要", decision.summary_zh),
        ("关键方法", decision.core_method),
        ("精读理由", decision.must_read_reason),
    ):
        if not text:
            continue
        num_issues = find_numeric_binding_issues(text, evidence_corpus)
        if num_issues:
            issues.append(f"{label}{'；'.join(num_issues[:2])}")
        claim_issues = find_unsupported_assertions(text, title=title, abstract=abstract)
        if claim_issues:
            issues.append(f"{label}包含{'、'.join(claim_issues[:2])}")
    if decision.key_results:
        kr_issues: list[str] = []
        for item in decision.key_results:
            if not item:
                continue
            for issue in find_numeric_binding_issues(item, evidence_corpus):
                if issue not in kr_issues:
                    kr_issues.append(issue)
        if kr_issues:
            issues.append(f"关键结果{'；'.join(kr_issues[:2])}")
    return issues


def prefetch_visual_evidence_for_paper(
    llm: LlmService,
    *,
    paper: Paper,
    load_pdf: Callable[[], tuple[PaperDocument, bytes]],
    requested_table: str | None = None,
    evidence_focus: str = "",
) -> dict[str, Any]:
    """Run PDF acquisition + 1B vision table inspection in a contiguous batch pass.

    Used by desktop scans to inspect all must_read candidates back-to-back so
    single-slot Ollama only swaps 2B -> 1B -> 2B twice per scan instead of 2*N times.
    """
    failure: str | None = None
    document_id: str | None = None
    pdf_bytes: bytes | None = None
    loaded_segments: list[dict[str, Any]] = []
    visual_pages: list[int] = []
    max_pdf_pages: int | None = None
    try:
        document, pdf_bytes = load_pdf()
        document_id = document.id
        loaded_segments = list(document.segments or [])
        visual_pages = list(document.coverage.get("visual_pages", []))
        max_pdf_pages = document.coverage.get("pages")
        if requested_table:
            wanted_label = requested_table.strip().casefold()
            caption_pages = [
                segment["page"]
                for segment in document.segments
                if any(
                    (lbl := caption_table_label(line)) is not None
                    and lbl.casefold() == wanted_label
                    for line in str(segment.get("text") or "").splitlines()
                )
            ]
            mention = re.compile(
                rf"(?:table\s*|表\s*){re.escape(requested_table)}(?![A-Za-z0-9])",
                re.I,
            )
            mention_pages = [
                segment["page"]
                for segment in document.segments
                if mention.search(str(segment.get("text") or ""))
            ]
            matched_pages = list(dict.fromkeys([*caption_pages, *mention_pages]))
            if matched_pages:
                visual_pages = matched_pages
    except paper_documents.FulltextUnavailable as exc:
        failure = str(exc)
    except OSError as exc:
        failure = f"PDF 暂时无法保存：{exc.__class__.__name__}"

    pages = visual_pages or []
    inspected_pages = list(dict.fromkeys(p for p in pages if p >= 1))[:3]
    items: list[EvidenceItem] = []
    note = ""
    vision_model: str | None = None
    vision_retryable = False
    outcome = "insufficient"
    try:
        items, note, vision_model = inspect_visual_evidence(
            llm,
            paper,
            pdf_bytes,
            pages,
            requested_table=requested_table,
            focus=evidence_focus,
        )
        outcome = "confirmed" if items else "insufficient"
    except LlmUnavailableError:
        items, note = [], "视觉服务暂不可用，可重新扫描"
        vision_retryable = True
        outcome = "unavailable"
    except (LlmConfigurationError, ValueError):
        items, note = [], "当前视觉模型未能完成核查"
        outcome = "failed"
    return {
        "document_id": document_id,
        "pdf_bytes": pdf_bytes,
        "loaded_segments": loaded_segments,
        "visual_pages": pages,
        "inspected_pages": inspected_pages,
        "max_pdf_pages": max_pdf_pages,
        "failure": failure,
        "items": items,
        "note": note,
        "vision_model": vision_model,
        "vision_retryable": vision_retryable,
        "outcome": outcome,
    }


def evaluate_paper_decision(
    llm: LlmService,
    *,
    paper: Paper,
    profile: MemberProfile,
    raw_relevance: int,
    summary_zh: str,
    core_method: str,
    key_results: list[str],
    reason: str,
    profile_version: str,
    settings: Settings,
    pdf_bytes: bytes | None = None,
    visual_pages: list[int] | None = None,
    max_pdf_pages: int | None = None,
    withdrawn: bool = False,
    duplicate: bool = False,
    actual_profile_version: str | None = None,
    expected_constraints_version: str | None = None,
    load_pdf: Callable[[], tuple[PaperDocument, bytes]] | None = None,
    confirmed_directions: list[dict[str, Any]] | None = None,
    allow_deep: bool = True,
    requested_table: str | None = None,
    evidence_focus: str = "",
    precomputed_visual: dict[str, Any] | None = None,
) -> dict[str, Any]:
    direction, keywords, negatives = build_context_keywords(profile)
    clean_directions = [
        {
            "name": item.get("name", ""),
            "keywords": list(item.get("keywords") or [])[:8],
            "focus": sanitize_direction_focus(
                str(item.get("matching_summary") or item.get("overview") or ""),
                seed_titles=list(item.get("seed_titles") or []),
            ),
            "excluded_topics": list(item.get("excluded_topics") or [])[:8],
        }
        for item in (confirmed_directions or [])
        if isinstance(item, dict)
    ]
    all_direction_terms: list[str] = []
    all_term_aliases: dict[str, list[str]] = {}
    direction_ctx_parts: list[str] = []
    for entry in confirmed_directions or []:
        terms_i = concise_direction_terms(
            list(entry.get("keywords") or []),
            list(entry.get("methods") or []),
            list(entry.get("tasks") or []),
        )
        all_direction_terms.extend(terms_i)
        raw_aliases = entry.get("term_aliases")
        if isinstance(raw_aliases, dict):
            for k, vals in raw_aliases.items():
                if isinstance(k, str) and isinstance(vals, list) and vals:
                    all_term_aliases[k] = [str(v) for v in vals if isinstance(v, str)]
        direction_ctx_parts.extend(
            [
                str(entry.get("name") or ""),
                str(entry.get("overview") or ""),
                str(entry.get("matching_summary") or ""),
                *(str(x) for x in (entry.get("keywords") or [])),
                *(str(x) for x in (entry.get("methods") or [])),
                *(str(x) for x in (entry.get("tasks") or [])),
            ]
        )
    all_direction_terms = list(dict.fromkeys(all_direction_terms))
    source_has_cjk = bool(re.search(r"[\u3400-\u9fff]", f"{paper.title}\n{paper.abstract}"))
    if all_direction_terms and not source_has_cjk and hasattr(llm, "translate_direction_terms"):
        for entry in confirmed_directions or []:
            entry_terms = concise_direction_terms(
                list(entry.get("keywords") or []),
                list(entry.get("methods") or []),
                list(entry.get("tasks") or []),
            )
            missing_cjk = [
                t
                for t in entry_terms
                if re.search(r"[\u3400-\u9fff]", t)
                and not is_term_checkable(t, term_aliases=all_term_aliases)
            ]
            if not missing_cjk:
                continue
            try:
                translated = llm.translate_direction_terms(
                    missing_cjk,
                    direction_name=str(entry.get("name") or ""),
                    direction_overview=str(
                        entry.get("overview") or entry.get("matching_summary") or ""
                    ),
                )
                if isinstance(translated, dict):
                    all_term_aliases.update(translated)
            except Exception:  # noqa: BLE001
                pass
    grounded_dir_terms, _ungrounded_dir_terms = (
        ground_direction_terms_in_paper(
            all_direction_terms, paper.title, paper.abstract, term_aliases=all_term_aliases
        )
        if all_direction_terms
        else ([], [])
    )
    shared_overlaps = (
        find_shared_overlap_concepts(
            paper.title,
            paper.abstract,
            " ".join(direction_ctx_parts),
            term_aliases=all_term_aliases,
        )
        if all_direction_terms and not grounded_dir_terms
        else []
    )
    clean_summary_in = ensure_paper_summary(
        summary_zh,
        title=paper.title,
        abstract=paper.abstract,
        direction_terms=all_direction_terms or None,
        term_aliases=all_term_aliases or None,
    )
    clean_method_in = sanitize_core_method(
        core_method,
        title=paper.title,
        abstract=paper.abstract,
        direction_terms=all_direction_terms or None,
        term_aliases=all_term_aliases or None,
    )
    clean_key_results_in = [
        item
        for item in key_results
        if item
        and not (
            all_direction_terms
            and find_ungrounded_terms_in_text(
                item,
                title=paper.title,
                abstract=paper.abstract,
                direction_terms=all_direction_terms,
                term_aliases=all_term_aliases,
            )
        )
    ]
    clean_reason_in = (
        strip_ungrounded_sentences(
            reason,
            title=paper.title,
            abstract=paper.abstract,
            direction_terms=all_direction_terms,
            term_aliases=all_term_aliases,
        )
        if all_direction_terms
        else strip_ungrounded_sentences(reason, title=paper.title, abstract=paper.abstract)
    )
    soft_negatives = build_inferred_negative_topics(
        profile,
        positive_terms=[*keywords, *all_direction_terms],
    )
    context = {
        "paper": {"title": paper.title, "abstract": paper.abstract},
        "profile": {
            "direction": direction,
            "keywords": keywords,
            "negative_keywords": negatives,
            "soft_negative_topics": soft_negatives,
            "layers": profile.profile_data,
            "confirmed_directions": clean_directions,
        },
        "analysis": {
            "raw_relevance": raw_relevance,
            "summary_zh": clean_summary_in,
            "core_method": clean_method_in,
            "key_results": clean_key_results_in,
            "reason": clean_reason_in,
        },
    }
    threshold = max(DAILY_DIGEST_THRESHOLD, settings.recommendation_threshold)
    corpus = f"{paper.title}\n{paper.abstract}"
    allowed: dict[str, int | None] = {"abstract": None}
    downgrade_reason = vision_model = critic_model = None
    document_id = None
    vision_retryable = False
    model_degraded = False
    draft: dict[str, Any] | None = None
    assess_error: Exception | None = None
    for _assess_attempt in range(2):
        try:
            raw_draft = llm.assess_paper_decision(context)
            if not isinstance(raw_draft, dict):
                raise ValueError("assess_paper_decision returned non-object payload")
            raw_rel = raw_draft.get("raw_relevance")
            if isinstance(raw_rel, float) and not isinstance(raw_rel, bool):
                raw_draft = {**raw_draft, "raw_relevance": int(round(raw_rel))}
            draft = raw_draft
            break
        except LlmUnavailableError as exc:
            assess_error = exc
            break
        except (ValueError, ValidationError) as exc:
            assess_error = exc
            logger.warning(
                "Paper decision draft validation error (attempt %d/2) paper_id=%s: %s",
                _assess_attempt + 1,
                getattr(paper, "id", None),
                exc,
            )
    if draft is None:
        if not isinstance(assess_error, LlmUnavailableError):
            raise assess_error if assess_error is not None else ValueError("Invalid draft")
        model_degraded = True
        text_model = (
            getattr(llm, "last_call_metadata", {}).get("model")
            or (llm.model_in_use() if hasattr(llm, "_settings") else None)
        )
        fallback_evidence = _fallback_abstract_evidence(paper.abstract)
        fallback_tier: Literal["daily_digest", "discard"] = (
            "daily_digest" if fallback_evidence else "discard"
        )
        fallback_summary = clean_summary_in or (
            f"摘要原文摘录：{fallback_evidence[0].observed}" if fallback_evidence else ""
        )
        downgrade_reason = (
            "模型服务暂不可用，已降级为仅摘要速览"
            if isinstance(assess_error, LlmUnavailableError) and fallback_evidence
            else "模型评估输出未通过校验，已降级为仅摘要速览"
            if fallback_evidence
            else "模型服务暂不可用且缺少可核对原文摘要，已丢弃"
        )
        fallback_raw_relevance = raw_relevance
        if all_direction_terms and not grounded_dir_terms:
            has_checkable_dir_terms = bool(_ungrounded_dir_terms)
            if has_checkable_dir_terms:
                fallback_raw_relevance = min(
                    fallback_raw_relevance, 58 if shared_overlaps else 45
                )
            else:
                fallback_raw_relevance = min(fallback_raw_relevance, 72)
        decision = PaperDecision(
            tier=fallback_tier,
            raw_relevance=fallback_raw_relevance,
            summary_zh=fallback_summary,
            core_method="",
            key_results=[],
            must_read_reason="",
            topic_fit=[],
            evidence=fallback_evidence,
            critic_passed=bool(fallback_evidence),
            critic_reason=downgrade_reason,
        )
        deliverable, reasons = validate_decision_gates(
            decision,
            allowed_sources=allowed,
            raw_threshold=threshold,
            negative_keywords=negatives,
            corpus=corpus,
            expected_profile_version=expected_constraints_version or profile_version,
            actual_profile_version=actual_profile_version,
            withdrawn=withdrawn,
            duplicate=duplicate,
        )
        return {
            "schema_version": 1,
            "policy_version": DECISION_POLICY_VERSION,
            "input_version": profile_version,
            "text_model": text_model,
            "vision_model": None,
            "document_id": None,
            "critic_model": None,
            "proposed_tier": fallback_tier,
            "downgrade_reason": downgrade_reason,
            "vision_retryable": False,
            "model_degraded": True,
            "deliverable": deliverable,
            "gate_reasons": reasons,
            "decision": decision.model_dump(),
        }

    proposed = draft.get("tier")
    text_model = llm.last_call_metadata.get("model") or llm.model_in_use()
    # Must-read validation requires a critic verdict, which comes after image inspection.
    base = PaperDecision.model_validate(
        {
            **draft,
            "tier": "daily_digest" if proposed == "must_read" else proposed,
            "critic_passed": False,
            "critic_reason": "",
        },
        strict=False,
    )
    if any(item.source_id != "abstract" or item.page is not None for item in base.evidence):
        raise ValueError("Draft evidence must reference the supplied abstract")
    # A second assessment can lower the original score, never waive the original gate.
    base.raw_relevance = min(base.raw_relevance, raw_relevance)
    base.core_method = sanitize_core_method(
        clean_method_in or base.core_method,
        title=paper.title,
        abstract=paper.abstract,
        direction_terms=all_direction_terms or None,
        term_aliases=all_term_aliases or None,
    )
    base.summary_zh = ensure_paper_summary(
        clean_summary_in or base.summary_zh,
        title=paper.title,
        abstract=paper.abstract,
        direction_terms=all_direction_terms or None,
        term_aliases=all_term_aliases or None,
    )
    if all_direction_terms:
        base.topic_fit = dedupe_grounded_topic_fit(
            base.topic_fit,
            title=paper.title,
            abstract=paper.abstract or "",
            direction_terms=all_direction_terms,
            limit=6,
            term_aliases=all_term_aliases,
        )
    base.key_results = [
        item
        for item in base.key_results
        if item.strip()
        and not (
            all_direction_terms
            and find_ungrounded_terms_in_text(
                item,
                title=paper.title,
                abstract=paper.abstract,
                direction_terms=all_direction_terms,
                term_aliases=all_term_aliases,
            )
        )
        and not find_numeric_binding_issues(item, corpus)
    ][:8]
    if base.must_read_reason and clean_reason_in:
        base.must_read_reason = truncate_at_sentence_boundary(clean_reason_in, 420)
    elif base.must_read_reason:
        scrubbed_mrr = strip_ungrounded_sentences(
            base.must_read_reason,
            title=paper.title,
            abstract=paper.abstract,
            direction_terms=all_direction_terms or None,
            term_aliases=all_term_aliases or None,
        )
        base.must_read_reason = truncate_at_sentence_boundary(scrubbed_mrr, 420)
    tier: str = str(proposed or base.tier)
    abstract_evidence = _clean_abstract_evidence(list(base.evidence), paper.abstract or "")
    checked_results: list[str] = []
    checked_visual_items: list[EvidenceItem] = []
    loaded_segments: list[dict[str, Any]] = []
    followup_enabled = uses_visual_followup(settings)
    visual_review: list[dict[str, Any]] = []
    checked_figures: list[EvidenceItem] = []
    # Abstract evidence must quote the abstract verbatim, deduplicated and boilerplate-free.
    base.evidence = abstract_evidence.copy()
    if all_direction_terms and not grounded_dir_terms:
        # Distinguish checkable terms that failed to ground (clamp to 58/45) from
        # uncheckable non-lexicon CJK terms when offline alias translation was unavailable
        # (prevent must_read by capping at 72 without blind-dropping all English papers to 45).
        has_checkable_dir_terms = bool(_ungrounded_dir_terms)
        if has_checkable_dir_terms:
            base.raw_relevance = min(base.raw_relevance, 58 if shared_overlaps else 45)
        else:
            base.raw_relevance = min(base.raw_relevance, 72)
        base.topic_fit = list(shared_overlaps[:3])
        if tier == "must_read":
            tier = (
                "daily_digest"
                if base.raw_relevance >= threshold and base.evidence
                else "discard"
            )
            downgrade_reason = (
                "摘要未命中已确认方向的核心术语，不作为精读推送，已降级为每日速览"
                if tier == "daily_digest"
                else "摘要未命中已确认方向的核心术语，已丢弃"
            )
    if tier == "must_read" and threshold <= base.raw_relevance < MUST_READ_THRESHOLD:
        tier = "daily_digest"
        downgrade_reason = "相关性达到速览门槛，未达到精读门槛"
    if tier == "must_read" and not allow_deep:
        tier = "daily_digest" if base.evidence else "discard"
        downgrade_reason = "本轮优先核查更相关的论文，当前仅使用摘要证据"
    if (
        (tier == "must_read" or (
            followup_enabled and tier == "daily_digest" and (requested_table or abstract_evidence)
        ))
        and allow_deep
        and base.raw_relevance >= max(threshold, MUST_READ_THRESHOLD)
        and not _negative_match(negatives, corpus)
        and not (followup_enabled and (withdrawn or duplicate))
    ):
        failure = None
        if precomputed_visual is not None and not followup_enabled:
            document_id = precomputed_visual.get("document_id")
            pdf_bytes = precomputed_visual.get("pdf_bytes")
            loaded_segments = list(precomputed_visual.get("loaded_segments") or [])
            pages = list(precomputed_visual.get("visual_pages") or [])
            max_pdf_pages = precomputed_visual.get("max_pdf_pages")
            failure = precomputed_visual.get("failure")
            items = list(precomputed_visual.get("items") or [])
            note = str(precomputed_visual.get("note") or "")
            vision_model = precomputed_visual.get("vision_model")
            vision_retryable = bool(precomputed_visual.get("vision_retryable"))
            inspected_pages = list(precomputed_visual.get("inspected_pages") or [])
            if pdf_bytes is not None and inspected_pages:
                step: dict[str, Any] = {
                    "stage": "inspect",
                    "pages": inspected_pages,
                    "model": vision_model,
                    "outcome": precomputed_visual.get("outcome")
                    or ("confirmed" if items else "insufficient"),
                    "reason": note,
                }
                if items:
                    step["observations"] = [item.model_dump() for item in items]
                visual_review.append(step)
        else:
            if load_pdf and pdf_bytes is None:
                try:
                    document, pdf_bytes = load_pdf()
                    document_id = document.id
                    loaded_segments = list(document.segments or [])
                    visual_pages = document.coverage.get("visual_pages", [])
                    max_pdf_pages = document.coverage.get("pages")
                    if requested_table:
                        wanted_label = requested_table.strip().casefold()
                        caption_pages = [
                            segment["page"]
                            for segment in document.segments
                            if any(
                                (lbl := caption_table_label(line)) is not None
                                and lbl.casefold() == wanted_label
                                for line in str(segment.get("text") or "").splitlines()
                            )
                        ]
                        mention = re.compile(
                            rf"(?:table\s*|表\s*){re.escape(requested_table)}(?![A-Za-z0-9])",
                            re.I,
                        )
                        mention_pages = [
                            segment["page"]
                            for segment in document.segments
                            if mention.search(str(segment.get("text") or ""))
                        ]
                        matched_pages = list(dict.fromkeys([*caption_pages, *mention_pages]))
                        if matched_pages:
                            visual_pages = matched_pages
                except paper_documents.FulltextUnavailable as exc:
                    failure = str(exc)
                except OSError as exc:
                    # A locked or full disk while caching the PDF downgrades instead of dropping it.
                    failure = f"PDF 暂时无法保存：{exc.__class__.__name__}"
            pages = visual_pages or []
            inspected_pages = list(dict.fromkeys(p for p in pages if p >= 1))[:3]
            direct_step: dict[str, Any] | None = None
            if not followup_enabled and pdf_bytes is not None and inspected_pages:
                direct_step = {"stage": "inspect", "pages": inspected_pages}
                visual_review.append(direct_step)
            try:
                if followup_enabled:
                    items, note, vision_model = inspect_with_followup(
                        llm, paper, pdf_bytes, pages, max_pdf_pages, visual_review,
                        requested_table, evidence_focus,
                    )
                else:
                    items, note, vision_model = inspect_visual_evidence(
                        llm, paper, pdf_bytes, pages,
                        requested_table=requested_table, focus=evidence_focus,
                    )
                    if direct_step is not None:
                        direct_step.update(
                            model=vision_model,
                            outcome="confirmed" if items else "insufficient",
                            reason=note,
                        )
                        if items:
                            direct_step["observations"] = [item.model_dump() for item in items]
            except LlmUnavailableError:
                items, note = [], "视觉服务暂不可用，可重新扫描"
                vision_retryable = True
                if visual_review:
                    visual_review[-1].update(outcome="unavailable", reason=note)
            except (LlmConfigurationError, ValueError):
                items, note = [], "当前视觉模型未能完成核查"
                if visual_review:
                    visual_review[-1].update(outcome="failed", reason=note)
        note = failure or note
        if items:
            seen_ev = {
                (ev.source_id, ev.page, ev.locator, ev.observed) for ev in base.evidence
            }
            deduped_items: list[EvidenceItem] = []
            for item in items:
                ev_key = (item.source_id, item.page, item.locator, item.observed)
                if ev_key in seen_ev:
                    continue
                seen_ev.add(ev_key)
                deduped_items.append(item)
            capacity = max(0, 16 - len(base.evidence))
            items = deduped_items[:capacity]
        if items:
            allowed["document-1"] = max_pdf_pages if max_pdf_pages is not None else max(pages)
            base.evidence.extend(items)
            checked_visual_items = list(items)
            checked_results = [item.observed for item in items]
            if followup_enabled:
                checked_figures = items
                tier = "must_read"
                item = items[0]
                base.must_read_reason = f"第 {item.page} 页 {item.locator} 有可核查的实验读数。"
        else:
            tier = "daily_digest" if base.evidence else "discard"
            outcome = "降级为每日速览" if tier == "daily_digest" else "缺少摘要依据，已丢弃"
            downgrade_reason = f"PDF 图表证据不足，{outcome}。{note}"
    if followup_enabled:
        # This path presents source quotations and corroborated readings only.
        base.summary_zh = (
            f"摘要原文摘录：{abstract_evidence[0].observed}"
            if abstract_evidence else "请查看已核对的原文图表。"
        )
        base.core_method = ""
        base.key_results = checked_results[:8]
        if tier != "must_read":
            base.must_read_reason = ""
    if tier != "must_read" and not abstract_evidence:
        # Without a verified abstract quote or checked figure there is nothing to cite.
        tier = "discard"

    def _window_page_excerpt(page_text: str, figures: list[EvidenceItem], limit: int = 4500) -> str:
        if len(page_text) <= limit:
            return page_text
        lowered = page_text.casefold()
        for figure in figures:
            anchors = [figure.locator]
            if "·" in figure.observed:
                anchors.append(figure.observed.split("·", 1)[0].strip())
            for anchor in anchors:
                needle = anchor.strip().casefold()
                if not needle:
                    continue
                pos = lowered.find(needle)
                if pos != -1:
                    start = max(0, pos - 600)
                    return page_text[start : start + limit]
        return page_text[:limit]

    def review(tier: str) -> CriticResult:
        nonlocal critic_model, vision_retryable, model_degraded, downgrade_reason
        det_issues = _deterministic_text_critic(
            base,
            title=paper.title,
            abstract=paper.abstract or "",
            direction_terms=all_direction_terms,
            verified_observations=[item.observed for item in base.evidence],
            term_aliases=all_term_aliases or None,
        )
        if det_issues:
            return CriticResult(
                critic_passed=False,
                critic_reason="确定性文本核验未通过：" + "；".join(det_issues)[:600],
            )
        try:
            if followup_enabled:
                if tier == "must_read" and pdf_bytes and checked_figures:
                    pages_to_read = list(
                        dict.fromkeys(
                            figure.page for figure in checked_figures if figure.page is not None
                        )
                    )
                    text = paper_documents.visible_page_text(pdf_bytes, pages_to_read)
                    per_page = max(1500, 4500 // max(1, len(pages_to_read)))
                    excerpt = "\n\n".join(
                        _window_page_excerpt(
                            text.get(p, ""),
                            [f for f in checked_figures if f.page == p],
                            limit=per_page,
                        )
                        for p in pages_to_read
                        if text.get(p)
                    )
                    observations = [figure.observed for figure in checked_figures]
                elif abstract_evidence:
                    quote = abstract_evidence[0]
                    excerpt = _quote_excerpt(paper.abstract or "", quote)
                    observations = [quote.observed]
                else:
                    return CriticResult(critic_passed=False, critic_reason="没有可核对的原文依据")
                result = llm.critic_grounded_evidence(
                    excerpt=excerpt, observations=observations,
                    **({"focus": evidence_focus} if tier == "must_read" and evidence_focus else {}),
                )
                critic_model = llm.last_call_metadata.get("model") or llm.model_in_use()
                return CriticResult.model_validate(result)
            verdict = CriticResult.model_validate(
                llm.critic_paper_decision(
                    {
                        **context,
                        "draft": {
                            **base.model_dump(exclude={"critic_passed", "critic_reason"}),
                            "tier": tier,
                        },
                    }
                )
            )
            critic_model = llm.last_call_metadata.get("model") or llm.model_in_use()
            return verdict
        except LlmUnavailableError:
            if tier == "must_read":
                vision_retryable = True
                return CriticResult(
                    critic_passed=False, critic_reason="质检模型暂不可用，已保守降级"
                )
            if tier == "daily_digest" and abstract_evidence and not vision_retryable:
                model_degraded = True
                base.evidence = abstract_evidence
                base.core_method = ""
                base.key_results = []
                base.must_read_reason = ""
                downgrade_reason = downgrade_reason or "质检模型暂不可用，已降级为仅摘要速览"
                return CriticResult(
                    critic_passed=True,
                    critic_reason="质检模型暂不可用，已降级为仅摘要速览",
                )
            return CriticResult(critic_passed=False, critic_reason="质检模型暂不可用，已保守降级")
        except (LlmConfigurationError, ValueError):
            return CriticResult(critic_passed=False, critic_reason="质检返回无效，已保守降级")

    verdict = (
        review(tier) if tier != "discard"
        else CriticResult(critic_passed=False, critic_reason="草案未进入质检")
    )
    table_comparisons: list[dict[str, Any]] = []
    deep_note: dict[str, Any] | None = None
    if tier == "must_read" and not (
        verdict.critic_passed
        and base.must_read_reason.strip()
        and base.topic_fit
        and checked_results
    ):
        tier = "daily_digest" if abstract_evidence else "discard"
        downgrade_reason = "精读质检未通过或必填依据缺失，重新核查摘要"
        base.evidence = abstract_evidence
        base.key_results = []
        base.core_method = ""
        base.must_read_reason = ""
        if tier == "daily_digest":
            verdict = review(tier)
            if not verdict.critic_passed:
                tier = "discard"
    elif tier == "must_read":
        table_comparisons = format_table_comparisons(
            checked_visual_items,
            paper_title=paper.title,
            paper_abstract=paper.abstract or "",
        )
        prior_results = list(base.key_results)
        merged_results: list[str] = [c["summary"] for c in table_comparisons]
        paired_keys = {
            (c["page"], c["locator"], c["metric"]) for c in table_comparisons
        }
        paired_observed: set[str] = set()
        for item in checked_visual_items:
            _, _, rest = item.observed.partition(" · ")
            metric, _, _ = rest.rpartition(" = ")
            if (item.page, item.locator, metric) in paired_keys:
                paired_observed.add(item.observed)
            elif item.observed not in merged_results:
                merged_results.append(item.observed)
        for existing in prior_results:
            if (
                existing
                and existing not in paired_observed
                and existing not in merged_results
                and len(merged_results) < 6
            ):
                merged_results.append(existing)
        base.key_results = (merged_results or checked_results)[:8]
        if (
            loaded_segments
            and not followup_enabled
            and hasattr(llm, "synthesize_deep_reading_note")
        ):
            try:
                sections = extract_pdf_sections(loaded_segments)
                primary_dir_name = (
                    str((confirmed_directions or [{}])[0].get("name") or "") or direction
                )
                raw_note = llm.synthesize_deep_reading_note(
                    title=paper.title,
                    abstract=paper.abstract or "",
                    pdf_sections=sections,
                    verified_comparisons=[c["summary"] for c in table_comparisons],
                    verified_observations=checked_results,
                    direction_name=primary_dir_name,
                    verified_direction_terms=grounded_dir_terms or base.topic_fit,
                )
                full_note_corpus = "\n".join(
                    [
                        paper.title,
                        paper.abstract or "",
                        sections.get("full_corpus", ""),
                        *checked_results,
                    ]
                )
                deep_note = _sanitize_deep_note(
                    raw_note,
                    title=paper.title,
                    full_corpus=full_note_corpus,
                    direction_terms=all_direction_terms,
                    term_aliases=all_term_aliases or None,
                    figure_captions=list(sections.get("figure_captions") or []),
                    page_count=int(sections.get("page_count") or 0),
                )
            except (JobCancelledError, ScanTimeoutError):
                raise
            except Exception:  # noqa: BLE001 - deep note enriches must_read; never fail delivery
                logger.warning(
                    "Deep reading note synthesis failed for paper_id=%s",
                    getattr(paper, "id", None),
                    exc_info=True,
                )
                deep_note = None
    decision = PaperDecision.model_validate(
        {**base.model_dump(), "tier": tier, **verdict.model_dump()}
    )
    deliverable, reasons = validate_decision_gates(
        decision,
        allowed_sources=allowed,
        raw_threshold=threshold,
        negative_keywords=negatives,
        corpus=corpus,
        expected_profile_version=expected_constraints_version or profile_version,
        actual_profile_version=actual_profile_version,
        withdrawn=withdrawn,
        duplicate=duplicate,
    )
    if vision_retryable:
        reasons.append("vision_temporarily_unavailable")
        # When the user didn't request a specific table check and abstract evidence
        # passed review, deliver as downgraded daily_digest rather than dropping the
        # highest-scoring paper in the batch.
        if requested_table or decision.tier != "daily_digest" or not abstract_evidence:
            deliverable = False
        else:
            downgrade_reason = downgrade_reason or "视觉核查服务暂不可用，已先按摘要速览推送"
    return {
        "schema_version": 1,
        "policy_version": DECISION_POLICY_VERSION,
        "input_version": profile_version,
        "text_model": text_model,
        "vision_model": vision_model,
        "document_id": document_id,
        "critic_model": critic_model,
        "proposed_tier": proposed,
        "downgrade_reason": downgrade_reason,
        "vision_retryable": vision_retryable,
        **({"model_degraded": True} if model_degraded else {}),
        "deliverable": deliverable,
        "gate_reasons": reasons,
        "decision": decision.model_dump(),
        **({"visual_review": visual_review} if visual_review else {}),
        **({"table_comparisons": table_comparisons} if table_comparisons else {}),
        **({"deep_note": deep_note} if deep_note else {}),
    }


def regenerate_deep_reading_note(
    llm: LlmService,
    *,
    paper: Paper,
    summary: Any | None,
    snapshot: dict[str, Any],
    segments: list[dict[str, Any]] | None = None,
    pdf_bytes: bytes | None = None,
    direction_name: str = "",
    verified_direction_terms: list[str] | None = None,
    all_direction_terms: list[str] | None = None,
    all_term_aliases: dict[str, list[str]] | None = None,
    allow_vision_refresh: bool = True,
) -> dict[str, Any]:
    """On-demand regenerate the 5-section clean reading note for an existing recommendation."""
    from app.services.zotero_client import render_child_note_html

    updated = dict(snapshot)
    raw_decision = updated.get("decision")
    decision = dict(raw_decision) if isinstance(raw_decision, dict) else {}

    existing_comparisons = (
        list(updated.get("table_comparisons") or [])
        if isinstance(updated.get("table_comparisons"), list)
        else []
    )
    existing_visual_items: list[EvidenceItem] = []
    for raw_ev in decision.get("evidence") or []:
        if not isinstance(raw_ev, dict):
            continue
        if raw_ev.get("source_id") == "abstract":
            continue
        try:
            existing_visual_items.append(EvidenceItem.model_validate(raw_ev))
        except Exception:  # noqa: BLE001
            continue

    table_comparisons = existing_comparisons
    if not table_comparisons and existing_visual_items:
        table_comparisons = format_table_comparisons(
            existing_visual_items,
            paper_title=paper.title,
            paper_abstract=paper.abstract or "",
        )
    if not table_comparisons and pdf_bytes and allow_vision_refresh:
        candidate_pages = list(
            dict.fromkeys(
                ev.page for ev in existing_visual_items if isinstance(ev.page, int) and ev.page >= 1
            )
        )[:2]
        if not candidate_pages and segments:
            caption_pages = [
                int(seg["page"])
                for seg in segments
                if isinstance(seg.get("page"), int)
                and seg["page"] >= 1
                and page_has_table_caption(str(seg.get("text") or ""))
            ]
            table_re = re.compile(r"\bTable\s+\d+\b", re.I)
            mention_pages = [
                int(seg["page"])
                for seg in segments
                if isinstance(seg.get("page"), int)
                and seg["page"] >= 1
                and table_re.search(str(seg.get("text") or ""))
            ]
            candidate_pages = list(dict.fromkeys([*caption_pages, *mention_pages]))[:2]
        if candidate_pages:
            try:
                refreshed_items, _, _ = inspect_visual_evidence(
                    llm, paper, pdf_bytes, candidate_pages
                )
                if refreshed_items:
                    existing_visual_items = refreshed_items
                    table_comparisons = format_table_comparisons(
                        refreshed_items,
                        paper_title=paper.title,
                        paper_abstract=paper.abstract or "",
                    )
            except Exception:  # noqa: BLE001 - vision refresh is best-effort
                pass

    sections: dict[str, Any] = (
        extract_pdf_sections(segments)
        if segments
        else {
            "introduction": "",
            "method": "",
            "experiments": "",
            "limitations": "",
            "figure_captions": [],
            "page_count": 0,
            "full_corpus": paper.abstract or "",
        }
    )
    checked_results = [item.observed for item in existing_visual_items]
    topic_fit = [str(t).strip() for t in decision.get("topic_fit", []) if str(t or "").strip()]
    terms_for_note = list(verified_direction_terms or topic_fit)
    raw_note = llm.synthesize_deep_reading_note(
        title=paper.title,
        abstract=paper.abstract or "",
        pdf_sections=sections,
        verified_comparisons=[
            str(c.get("summary") or "") for c in table_comparisons if isinstance(c, dict)
        ],
        verified_observations=checked_results,
        direction_name=direction_name or "当前研究方向",
        verified_direction_terms=terms_for_note,
    )
    full_note_corpus = "\n".join(
        [
            paper.title,
            paper.abstract or "",
            str(sections.get("full_corpus") or ""),
            *checked_results,
        ]
    )
    deep_note = _sanitize_deep_note(
        raw_note,
        title=paper.title,
        full_corpus=full_note_corpus,
        direction_terms=list(all_direction_terms or []),
        term_aliases=all_term_aliases or None,
        figure_captions=list(sections.get("figure_captions") or []),
        page_count=int(sections.get("page_count") or 0),
    )
    if table_comparisons:
        updated["table_comparisons"] = table_comparisons
    if deep_note:
        updated["deep_note"] = deep_note
    note_html, note_version = render_child_note_html(
        paper, summary, updated, use_saved=False
    )
    updated["local_note_html"] = note_html
    updated["note_version"] = note_version
    return updated
