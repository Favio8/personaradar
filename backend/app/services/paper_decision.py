"""Evidence-backed decisions for personal paper scans."""

import re
import unicodedata
from collections.abc import Callable
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, StrictBool, StrictInt

from app.core.config import Settings
from app.db.models import MemberProfile, Paper
from app.db.models_paper_insights import PaperDocument
from app.schemas.llm import EvidenceItem, PaperDecision
from app.services import paper_documents
from app.services.llm_service import LlmConfigurationError, LlmService, LlmUnavailableError
from app.services.pdf_table_evidence import (
    corroborate_table_cells,
    focused_table_crop,
    matches_table_target,
    table_crop,
)
from app.services.profile_learning import build_context_keywords

DECISION_POLICY_VERSION = "minicpm-decision-v5"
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
    images = paper_documents.page_images(
        pdf_bytes, selected,
        **({"crop": crop} if crop else {}),
        **({"min_side": 96} if target else {}),
    )
    result = VisualInspection.model_validate(
        llm.inspect_paper_visuals(
            paper_title=paper.title,
            source_id=source_id,
            pages=selected,
            images=images,
            **({"focus": focus} if focus else {}),
            **({"target": target} if target else {}),
        )
    )
    items = [
        item for item in result.evidence if item.source_id == source_id and item.page in selected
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
    thumbs = paper_documents.page_images(pdf_bytes, selected, max_side=640)
    plan = VisualFollowup.model_validate(llm.plan_visual_followup(
        paper_title=paper.title, pages=selected, images=thumbs,
    ))
    model = llm.last_call_metadata.get("model") or llm.model_in_use(vision=True)
    overview.update(model=model, action=plan.action, reason=plan.reason)
    if plan.action == "stop":
        return [], plan.reason or "概览中缺少可核查的图表数据。", model
    if plan.page is None or plan.page not in selected:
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
    return " ".join(unicodedata.normalize("NFKC", value).split())


def _quote_excerpt(abstract: str, item: EvidenceItem) -> str:
    source = _plain_text(abstract)
    quote = _plain_text(item.observed)
    index = source.casefold().find(quote.casefold())
    return source[max(0, index - 200):index + len(quote) + 200] if quote and index >= 0 else ""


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
) -> dict[str, Any]:
    direction, keywords, negatives = build_context_keywords(profile)
    context = {
        "paper": {"title": paper.title, "abstract": paper.abstract},
        "profile": {
            "direction": direction,
            "keywords": keywords,
            "negative_keywords": negatives,
            "layers": profile.profile_data,
            "confirmed_directions": confirmed_directions or [],
        },
        "analysis": {
            "raw_relevance": raw_relevance,
            "summary_zh": summary_zh,
            "core_method": core_method,
            "key_results": key_results,
            "reason": reason,
        },
    }
    draft = llm.assess_paper_decision(context)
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
        strict=True,
    )
    if any(item.source_id != "abstract" or item.page is not None for item in base.evidence):
        raise ValueError("Draft evidence must reference the supplied abstract")
    # A second assessment can lower the original score, never waive the original gate.
    base.raw_relevance = min(base.raw_relevance, raw_relevance)
    if core_method:
        base.core_method = core_method
    if summary_zh:
        base.summary_zh = summary_zh
    if base.must_read_reason and reason:
        base.must_read_reason = reason
    tier = proposed
    threshold = max(DAILY_DIGEST_THRESHOLD, settings.recommendation_threshold)
    corpus = f"{paper.title}\n{paper.abstract}"
    allowed: dict[str, int | None] = {"abstract": None}
    downgrade_reason = vision_model = critic_model = None
    document_id = None
    vision_retryable = False
    abstract_evidence = list(base.evidence)
    checked_results: list[str] = []
    followup_enabled = uses_visual_followup(settings)
    visual_review: list[dict[str, Any]] = []
    checked_figures: list[EvidenceItem] = []
    # Abstract evidence must quote the abstract in every mode. The critic is told these
    # are verified observations, so an invented quote must not reach it or the reader.
    abstract_evidence = [
        item for item in abstract_evidence if _quote_excerpt(paper.abstract or "", item)
    ]
    base.evidence = abstract_evidence.copy()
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
        if load_pdf and pdf_bytes is None:
            try:
                document, pdf_bytes = load_pdf()
                document_id = document.id
                visual_pages = document.coverage.get("visual_pages", [])
                max_pdf_pages = document.coverage.get("pages")
                if requested_table:
                    caption = re.compile(
                        rf"(?:table\s*|表\s*){re.escape(requested_table)}(?:\s*[:.：]|\b)",
                        re.I,
                    )
                    matched_pages = [
                        segment["page"] for segment in document.segments
                        if caption.search(segment["text"])
                    ]
                    if matched_pages:
                        visual_pages = matched_pages
            except paper_documents.FulltextUnavailable as exc:
                failure = str(exc)
            except OSError as exc:
                # A locked or full disk while caching the PDF downgrades instead of dropping it.
                failure = f"PDF 暂时无法保存：{exc.__class__.__name__}"
        pages = visual_pages or []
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
            allowed["document-1"] = max_pdf_pages if max_pdf_pages is not None else max(pages)
            base.evidence.extend(items)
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
        base.key_results = checked_results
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
        nonlocal critic_model, vision_retryable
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
            return CriticResult(critic_passed=False, critic_reason="质检模型暂不可用，已保守降级")
        except (LlmConfigurationError, ValueError):
            return CriticResult(critic_passed=False, critic_reason="质检返回无效，已保守降级")

    verdict = (
        review(tier) if tier != "discard"
        else CriticResult(critic_passed=False, critic_reason="草案未进入质检")
    )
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
        base.key_results = checked_results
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
        deliverable = False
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
        "deliverable": deliverable,
        "gate_reasons": reasons,
        "decision": decision.model_dump(),
        **({"visual_review": visual_review} if visual_review else {}),
    }
