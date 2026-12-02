"""Prepare the two reader-facing Zotero notes from a snapshot of available material."""

import hashlib
import html
import json
import logging
import re
import textwrap
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import MemberAccount, MemberProfile, MemberRecommendation, Paper
from app.db.models_paper_insights import PaperDocument, PaperReview
from app.services.cards import venue_from_raw
from app.services.llm_service import LlmConfigurationError, LlmService, check_llm_config
from app.services.material_candidates import review_source_visible
from app.services.safe_http import safe_article_url

logger = logging.getLogger(__name__)
TEMPLATE_VERSION = "reading-v2"
SECTIONS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "1. Research Problem｜研究问题",
        (
            ("problem", "这篇论文要解决什么问题？"),
            ("importance", "为什么这个问题重要？"),
        ),
    ),
    (
        "2. Motivation & Gap｜研究动机",
        (
            ("gaps", "现有方法有哪些不足？"),
            ("gap_evidence", "作者用什么证据证明这些不足？"),
        ),
    ),
    (
        "3. Contributions｜核心贡献",
        (
            ("innovation_1", "主要创新点一"),
            ("innovation_2", "主要创新点二"),
            ("method_contribution", "哪些是真正的方法贡献？哪些只是系统组件？"),
        ),
    ),
    (
        "4. Methodology｜核心方法",
        (
            ("workflow", "整体流程"),
            ("modules", "关键模块 / 公式"),
            ("method_difference", "与已有方法最大的差别"),
            ("difficulty", "实现与复现难度"),
        ),
    ),
    (
        "5. Experiments｜实验设计",
        (
            ("datasets", "数据集及规模"),
            ("split", "数据划分方式"),
            ("baselines", "对比方法（Baseline）"),
            ("metrics", "评价指标（Metrics）"),
            ("ablation", "消融实验（Ablation）"),
            ("cost", "效率 / 成本"),
            ("public_assets", "代码与数据是否公开"),
        ),
    ),
    (
        "6. Results｜实验结论",
        (
            ("findings", "最重要的实验结果"),
            ("conclusion_support", "作者的结论有哪些证据支撑？"),
            ("failure_cases", "有哪些失败案例？"),
            ("experiment_limits", "实验是否存在局限？"),
        ),
    ),
    (
        "7. Limitations｜研究局限",
        (
            ("author_limits", "作者明确承认的限制"),
            ("observed_limits", "我观察到的潜在问题"),
            ("needs_verification", "哪些问题尚需进一步验证？"),
        ),
    ),
    (
        "8. My Research Ideas｜我的思考",
        (
            ("reuse", "可以复用的方法或实验"),
            ("hypotheses", "可能的研究假设"),
            ("reading", "还需要查阅哪些论文？"),
            ("minimal_experiment", "下一步可以做的最小实验"),
        ),
    ),
    ("9. One-Sentence Takeaway｜一句话总结", (("takeaway", "这篇论文最值得我记住的是"),)),
)
_IDEA_FIELDS = {key for key, _label in SECTIONS[7][1]}
_INTERNAL = re.compile(
    r"\b(?:exact_match|(?:text|vision|critic)_model|policy_version|raw_relevance|"
    r"source_id|locator|document[-_]\d+|minicpm-decision-v[\w.-]+)\b|openbmb/minicpm|"
    r"(?:^|[·;；])\s*(?:来源|页码|位置|观察)\s*[:： ]|"
    r"\b(?:figure|fig\.|table)\s+\d+\b|(?:图|表|第)\s*\d+\s*(?:页)?|"
    r"\bemotion\s+threshold\s*=|\bAAS\([^)]*\)\s*=",
    re.IGNORECASE,
)
_CHINESE = re.compile(r"[\u3400-\u9fff]")
_NUMBERS = re.compile(r"(?<![\w.])\d+(?:,\d{3})*(?:\.\d+)?")
_CODE_LINK = re.compile(
    r"(?:source code|(?:our |the )?code|implementation|代码)"
    r"\s*(?:(?:is|will be)\s+)?(?:available|released|开源|公开|见|在)?"
    r"\s*(?:at|from|on|于|[:：])?\s*(https?://[^\s<>]+)",
    re.IGNORECASE,
)
_GOALS = (
    ("method", "motivation", "problem", "framework", "contribut", "方法", "动机"),
    ("experiment", "dataset", "baseline", "ablation", "metric", "result", "实验", "结果", "局限"),
    ("limit", "future work", "failure", "conclusion", "hypothes", "局限", "结论"),
)


def _clean(value: Any, *, chinese: bool = False) -> str:
    if not isinstance(value, str):
        return ""
    sentences = re.split(r"(?<=[。！？])|\n+", value.strip())
    clean = []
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


def _safe_url(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    try:
        return safe_article_url(value) or ""
    except ValueError:
        return ""


def _link(url: str) -> str:
    escaped = html.escape(url, quote=True)
    return f'<a href="{escaped}">{escaped}</a>' if escaped else "待核对"


def recommendation_material(
    session: Session,
    paper: Paper,
    rec: MemberRecommendation | None,
    snapshot: dict[str, Any],
) -> tuple[PaperDocument | None, dict[str, Any]]:
    if rec is None:
        return None, {}
    if rec.review_id:
        review = session.get(PaperReview, rec.review_id)
        account_id = session.scalar(
            select(MemberAccount.id)
            .join(MemberProfile, MemberProfile.open_id == MemberAccount.open_id)
            .where(MemberProfile.id == rec.member_profile_id)
        )
        if (
            review
            and review.paper_id == paper.id
            and account_id is not None
            and review_source_visible(session, review.usage, account_id)
        ):
            document = session.get(PaperDocument, review.document_id)
            if document and document.paper_id == paper.id:
                return document, review.result
    document_id = snapshot.get("document_id")
    document = session.get(PaperDocument, document_id) if isinstance(document_id, str) else None
    # The PDF attached to this recommendation is already readable from its reading card.
    return (document if document and document.paper_id == paper.id else None), {}


def _excerpts(document: PaperDocument | None) -> tuple[list[list[str]], str]:
    if document is None:
        return [[], [], []], ""
    segments = [str(segment["text"]) for segment in document.segments if segment.get("text")]
    # Keep the generation budget small enough for the default local text model.
    chunks = [
        chunk
        for segment in segments
        for chunk in textwrap.wrap(" ".join(segment.split()), width=700)
    ]
    chosen = []
    for terms in _GOALS:

        def score(chunk: str, keywords: tuple[str, ...] = terms) -> int:
            return sum(chunk.casefold().count(term) for term in keywords)

        chosen.append(
            [chunk for chunk in sorted(chunks, key=score, reverse=True)[:3] if score(chunk)]
        )
    code = next(
        (
            match.group(1).rstrip(".,;。)")
            for segment in segments
            if (match := _CODE_LINK.search(segment))
        ),
        "",
    )
    return chosen, _safe_url(code)


def build_note_context(
    session: Session, paper: Paper, rec: MemberRecommendation | None, snapshot: dict[str, Any]
) -> dict[str, Any]:
    document, review = recommendation_material(session, paper, rec, snapshot)
    excerpts, declared_code = _excerpts(document)
    code = next(
        (
            url
            for asset in review.get("assets", [])
            if asset.get("kind") == "code" and asset.get("ownership") == "official"
            if (url := _safe_url(asset.get("url")))
        ),
        declared_code,
    )
    abstract = paper.abstract or ""
    if not code and (match := _CODE_LINK.search(abstract)):
        code = _safe_url(match.group(1).rstrip(".,;。)"))
    directions = list(
        dict.fromkeys(
            name
            for hit in (rec.direction_evidence or [] if rec else [])
            if (name := _clean(hit.get("direction_name")))
        )
    )[:4]
    return {
        "title": paper.title,
        "authors": ", ".join(paper.authors or []),
        "venue": venue_from_raw(paper.raw) or ("arXiv 预印本" if paper.source == "arxiv" else ""),
        "year": str(paper.published_at.year) if paper.published_at else "",
        "paper_url": _safe_url(paper.url),
        "code_url": code,
        "abstract": abstract[:1800],
        "excerpts": excerpts,
        "has_fulltext": any(excerpts),
        "directions": directions,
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


def _normalized(value: str) -> str:
    return " ".join(value.casefold().split())


def _draft_group(
    model: LlmService, context: dict[str, Any], group: tuple[Any, ...], index: int
) -> dict[str, str]:
    fields = {key: label for _title, items in group for key, label in items}
    material = "\n\n".join([context.get("abstract", ""), *context["excerpts"][index]])
    if not material.strip():
        return {}
    raw = model.draft_zotero_reading_fields(fields, material, context["directions"])
    source = _normalized(material)
    answers: dict[str, str] = {}
    for entry in raw:
        key = entry.get("field")
        evidence = entry.get("support")
        answer = _clean(entry.get("text"), chinese=True)
        if (
            not isinstance(key, str)
            or key not in fields
            or not answer
            or not isinstance(evidence, str)
        ):
            continue
        quote = _normalized(evidence)
        if len(quote) < 10 or quote not in source:
            continue
        if key not in _IDEA_FIELDS and not set(_NUMBERS.findall(answer)) <= set(
            _NUMBERS.findall(material)
        ):
            continue
        answers.setdefault(key, answer)
    return answers


def render_reading_note(context: dict[str, Any], answers: dict[str, str]) -> str:
    missing = "待核对" if context["has_fulltext"] else "待全文核对"
    meta = (
        ("题目", html.escape(context["title"])),
        (
            "作者 / 会议 / 年份",
            " / ".join(
                html.escape(context[key] or "待核对") for key in ("authors", "venue", "year")
            ),
        ),
        ("论文链接 / 代码链接", _link(context["paper_url"]) + " / " + _link(context["code_url"])),
        ("阅读日期", ""),
    )
    parts = ["<h1>阅读笔记</h1><h2>0. 基本信息</h2><ul>"]
    parts.extend(f"<li>{label}：{value}</li>" for label, value in meta)
    parts.append("</ul>")
    for heading, fields in SECTIONS:
        parts.append(f"<h2>{heading}</h2>")
        if heading.startswith("3."):
            parts.append("<p>主要创新点：</p><ol>")
            for key, _label in fields[:2]:
                parts.append(f"<li>{html.escape(_clean(answers.get(key)) or missing)}</li>")
            parts.append("</ol>")
            fields = fields[2:]
        for key, label in fields:
            answer = _clean(answers.get(key))
            if answer and key in _IDEA_FIELDS:
                answer = "待验证想法 · " + answer
            separator = " " if label.endswith("？") else "："
            parts.append(
                f"<p><strong>{label}</strong>{separator}{html.escape(answer or missing)}</p>"
            )
    return "".join(parts)


def prepare_reading_note(context: dict[str, Any], settings: Settings) -> str:
    answers: dict[str, str] = {}
    try:
        check_llm_config(settings)
    except LlmConfigurationError:
        return render_reading_note(context, answers)
    limits = settings.model_copy(
        update={
            field: min(getattr(settings, field), 55)
            for field in (
                "ollama_timeout_seconds",
                "openai_timeout_seconds",
                "fallback_llm_timeout_seconds",
            )
        }
    )
    model = LlmService(limits)
    for index, group in enumerate((SECTIONS[:4], SECTIONS[4:7], SECTIONS[7:])):
        try:
            answers.update(_draft_group(model, context, group, index))
        except Exception as exc:
            logger.info("Reading note section awaiting verification: %s", type(exc).__name__)
    return render_reading_note(context, answers)
