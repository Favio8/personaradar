"""Evidence-backed decisions for personal paper scans."""

import re
import unicodedata
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, StrictBool

from app.core.config import Settings
from app.db.models import MemberProfile, Paper
from app.db.models_paper_insights import PaperDocument
from app.schemas.llm import EvidenceItem, PaperDecision
from app.services import paper_documents
from app.services.llm_service import LlmConfigurationError, LlmService, LlmUnavailableError
from app.services.profile_learning import build_context_keywords

DECISION_POLICY_VERSION = "minicpm-decision-v2"
MUST_READ_THRESHOLD = 80
DAILY_DIGEST_THRESHOLD = 65


class VisualInspection(BaseModel):
    sufficient: StrictBool
    reason: str
    evidence: list[EvidenceItem]


class CriticResult(BaseModel):
    critic_passed: StrictBool
    critic_reason: str


def _evidence_tokens(value: str) -> list[str]:
    return re.findall(r"\w+", unicodedata.normalize("NFKC", value).casefold())


def _confirmed_cell(item: EvidenceItem, text: str) -> bool:
    row, separator, cell = item.observed.partition(" · ")
    metric, equals, value = cell.rpartition(" = ")
    number = re.match(r"[+−-]?\d[\d.,]*", value)
    row_tokens = _evidence_tokens(row)
    if not separator or not equals or not number or not row_tokens:
        return False
    page_tokens = set(_evidence_tokens(text))
    if not set(_evidence_tokens(metric) + _evidence_tokens(item.locator)) <= page_tokens:
        return False
    row_name = r"\b" + r"\s+".join(map(re.escape, row_tokens)) + r"\b"
    value_pattern = re.compile(r"(?<![\w.,])" + re.escape(number[0]) + r"(?![\w.,])")
    return any(
        re.search(row_name, " ".join(_evidence_tokens(line))) and value_pattern.search(line)
        for line in unicodedata.normalize("NFKC", text).splitlines()
    )


def inspect_visual_evidence(
    llm: LlmService,
    paper: Paper,
    pdf_bytes: bytes | None,
    pages: list[int],
    *,
    source_id: str = "document-1",
) -> tuple[list[EvidenceItem], str, str | None]:
    selected = list(dict.fromkeys(p for p in pages if p >= 1))[:3]
    if pdf_bytes is None or not selected:
        return [], "未提供可核查的 PDF 图表页。", None
    images = paper_documents.page_images(pdf_bytes, selected)
    result = VisualInspection.model_validate(
        llm.inspect_paper_visuals(
            paper_title=paper.title,
            source_id=source_id,
            pages=selected,
            images=images,
        )
    )
    items = [
        item for item in result.evidence if item.source_id == source_id and item.page in selected
    ]
    model = llm.last_call_metadata.get("model") or llm.model_in_use(vision=True)
    if not items or not result.sufficient:
        return [], result.reason, model
    text = paper_documents.visible_page_text(pdf_bytes, selected)
    confirmed = [
        item for item in items if item.page and _confirmed_cell(item, text.get(item.page, ""))
    ]
    return (
        confirmed,
        "已核对图表行与数值" if confirmed else "读数未能与可见页面的文字层交叉核对",
        model,
    )


def _negative_match(keywords: list[str], corpus: str) -> bool:
    folded = corpus.casefold()
    return any(word.strip() and word.strip().casefold() in folded for word in keywords)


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
    if tier == "must_read" and threshold <= base.raw_relevance < MUST_READ_THRESHOLD:
        tier = "daily_digest"
        downgrade_reason = "相关性达到速览门槛，未达到精读门槛"
    if tier == "must_read" and not allow_deep:
        tier = "daily_digest" if base.evidence else "discard"
        downgrade_reason = "本轮优先核查更相关的论文，当前仅使用摘要证据"
    if (
        tier == "must_read"
        and base.raw_relevance >= max(threshold, MUST_READ_THRESHOLD)
        and not _negative_match(negatives, corpus)
    ):
        failure = None
        if load_pdf and pdf_bytes is None:
            try:
                document, pdf_bytes = load_pdf()
                document_id = document.id
                visual_pages = document.coverage.get("visual_pages", [])
                max_pdf_pages = document.coverage.get("pages")
            except paper_documents.FulltextUnavailable as exc:
                failure = str(exc)
        pages = visual_pages or []
        try:
            items, note, vision_model = inspect_visual_evidence(llm, paper, pdf_bytes, pages)
        except LlmUnavailableError:
            items, note = [], "视觉服务暂不可用，可重新扫描"
            vision_retryable = True
        except (LlmConfigurationError, ValueError):
            items, note = [], "当前视觉模型未能完成核查"
        note = failure or note
        if items:
            allowed["document-1"] = max_pdf_pages if max_pdf_pages is not None else max(pages)
            base.evidence.extend(items)
            checked_results = [item.observed for item in items]
        else:
            tier = "daily_digest" if base.evidence else "discard"
            outcome = "降级为每日速览" if tier == "daily_digest" else "缺少摘要依据，已丢弃"
            downgrade_reason = f"PDF 图表证据不足，{outcome}。{note}"
    def review(tier: str) -> CriticResult:
        nonlocal critic_model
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
    }
