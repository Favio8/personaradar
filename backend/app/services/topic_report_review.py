"""Bounded evidence-based report review; no additional source requests."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Any, Protocol

from app.schemas.topics import TopicPlan, TopicReportBody, TopicReportReview
from app.services.topics import validate_citations, validate_output_urls


class ReportQualityError(ValueError):
    """A draft must not be published as a checked report."""


class ReportWriter(Protocol):
    def write_topic(self, context: dict[str, object]) -> TopicReportBody: ...
    def review_topic(
        self, context: dict[str, object], report: TopicReportBody
    ) -> TopicReportReview: ...


def requirements(instructions: str, plan: TopicPlan | None = None) -> dict[str, Any]:
    formats = list(plan.required_formats) if plan else []
    # Preserve explicit format requests when an older planning model omits new fields.
    if (
        re.search(r"对照表|比较表|comparison\s+table", instructions, re.I)
        and "comparison_table" not in formats
    ):
        formats.append("comparison_table")
    if re.search(r"时间轴|时间线|timeline", instructions, re.I) and "timeline_table" not in formats:
        formats.append("timeline_table")
    if re.search(r"(?:不要|不用|无需|不需要|不必).{0,3}时间(?:轴|线)", instructions):
        formats = [f for f in formats if f != "timeline_table"]
    if re.search(r"(?:不要|不用|无需|不需要|不必).{0,3}(?:对照表|比较表)", instructions):
        formats = [f for f in formats if f != "comparison_table"]
    if re.search(r"(?:不要|不用|无需|不需要|不必).{0,6}表格|no\s+tables", instructions, re.I):
        formats = []
    return {"questions": list(plan.research_questions) if plan else [], "formats": formats}


def format_issues(report: TopicReportBody, contract: dict[str, Any]) -> list[str]:
    text = "\n".join(section.content for section in report.sections)
    headers = []
    lines = text.splitlines()
    for index in range(1, len(lines) - 1):
        previous, current, following = lines[index - 1 : index + 2]
        if (
            "|" in previous
            and re.fullmatch(r"\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*", current)
            and "|" in following
            and following.strip()
        ):
            headers.append(previous)

    def is_timeline(header: str) -> bool:
        return bool(re.search(r"年份|时间|日期|年代|阶段|year|date|period", header, re.I))

    formats = contract.get("formats", [])
    comparison_present = bool(headers) and (
        "timeline_table" not in formats or any(not is_timeline(header) for header in headers)
    )
    issues = []
    if "comparison_table" in formats and not comparison_present:
        issues.append("缺少要求的概念或方案对照表")
    if "timeline_table" in formats and not any(is_timeline(header) for header in headers):
        issues.append("缺少要求的发展时间轴表（时间、阶段、代表工作及来源）")
    return issues


def validate_review(
    review: TopicReportReview, report: TopicReportBody, sources: list[dict[str, Any]]
) -> None:
    text = report.summary + "\n" + "\n".join(s.title + "\n" + s.content for s in report.sections)
    normalized = re.sub(r"\s+", "", text)
    for issue in review.issues:
        if (
            issue.excerpt
            and issue.excerpt not in text
            and re.sub(r"\s+", "", issue.excerpt) not in normalized
        ):
            raise ReportQualityError("审阅引用了报告中不存在的片段")
        if issue.severity == "error" and not issue.excerpt:
            raise ReportQualityError("关键结论批评缺少可核对的报告片段")
        validate_citations(issue.source_ids, sources)


def generate_checked_report(
    writer: ReportWriter,
    context: dict[str, object],
    *,
    deadline: float | None = None,
    progress: Callable[[str], None] | None = None,
) -> tuple[TopicReportBody, dict[str, Any]]:
    raw_sources = context.get("sources")
    raw_contract = context.get("requirements")
    if not isinstance(raw_sources, list) or not all(isinstance(s, dict) for s in raw_sources):
        raise ReportQualityError("报告证据格式无效")
    sources = raw_sources
    contract = dict(raw_contract) if isinstance(raw_contract, dict) else {}
    feedback: list[str] = []
    for attempt in range(2):
        if deadline is not None and time.monotonic() >= deadline:
            raise ReportQualityError("报告生成与审阅时间不足，请稍后重试")
        if progress:
            progress("修订报告" if attempt else "撰写报告")
        payload = dict(context)
        if feedback:
            payload["revision_feedback"] = feedback
        report = writer.write_topic(payload)
        for section in report.sections:
            validate_citations(section.source_ids, sources)
        validate_output_urls(report.model_dump(), sources)
        if deadline is not None and time.monotonic() >= deadline:
            raise ReportQualityError("报告证据审阅尚未完成，未标为完成")
        if progress:
            progress("核对要求与证据")
        review = writer.review_topic(context, report)
        if deadline is not None and time.monotonic() >= deadline:
            raise ReportQualityError("报告审阅超时，未标为完成")
        if not isinstance(review, TopicReportReview):
            raise ReportQualityError("报告审阅未返回有效结果")
        validate_review(review, report, sources)
        feedback = [*format_issues(report, contract), *review.missing_requirements]
        feedback.extend(
            f"{issue.excerpt}：{issue.reason}"
            for issue in review.issues
            if issue.severity == "error"
        )
        if not feedback:
            return report, {
                "checked": True,
                "revision_count": attempt,
                "requirements": contract,
                "warnings": [
                    issue.reason for issue in review.issues if issue.severity == "warning"
                ],
                "scope": "模型基于现有证据的审阅，不替代独立学术评审",
            }
    raise ReportQualityError("报告修订后仍未满足要求或证据约束：" + "；".join(feedback)[:700])
