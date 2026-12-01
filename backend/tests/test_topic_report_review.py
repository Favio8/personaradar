from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from app.schemas.topics import TopicReportBody, TopicReportReview
from app.services.topic_report_review import (
    ReportQualityError,
    format_issues,
    generate_checked_report,
    requirements,
    validate_review,
)
from app.services.topic_tencent_sources import query_schedule


def body(text: str = "大模型普遍达到人类水平") -> TopicReportBody:
    return TopicReportBody(
        summary="摘要", sections=[{"title": "定义", "content": text, "source_ids": [1]}]
    )


def context() -> dict[str, object]:
    return {"sources": [{"id": 1, "url": "https://example.org", "citable": True}]}


def approved() -> TopicReportReview:
    return TopicReportReview(issues=[], missing_requirements=[])


def test_unsupported_claim_is_revised_once_with_evidence_feedback():
    writer = Mock()
    writer.write_topic.side_effect = [body(), body("特定任务的测评不能推广到全部能力")]
    critique = TopicReportReview(
        issues=[
            {
                "code": "unscoped_claim",
                "severity": "error",
                "excerpt": "大模型普遍达到人类水平",
                "reason": "仅有特定领域摘要，需限制结论",
                "source_ids": [1],
            }
        ],
        missing_requirements=[],
    )
    writer.review_topic.side_effect = [critique, approved()]
    report, review = generate_checked_report(writer, context())
    assert report.sections[0].content == "特定任务的测评不能推广到全部能力"
    assert review["revision_count"] == 1
    assert "需限制结论" in writer.write_topic.call_args.args[0]["revision_feedback"][0]


def test_persistent_structure_failure_is_not_published_and_retry_is_bounded():
    writer = Mock()
    writer.write_topic.return_value = body("只有散文")
    writer.review_topic.return_value = approved()
    with pytest.raises(ReportQualityError, match="修订后仍"):
        generate_checked_report(
            writer, {**context(), "requirements": {"formats": ["timeline_table"]}}
        )
    assert writer.write_topic.call_count == writer.review_topic.call_count == 2


def test_review_cannot_invent_a_quote_or_silently_accept_empty_json():
    with pytest.raises(ValidationError):
        TopicReportReview.model_validate({})
    writer = Mock()
    writer.write_topic.return_value = body()
    writer.review_topic.return_value = TopicReportReview(
        issues=[{"code": "bad", "severity": "error", "excerpt": "原文不存在", "reason": "错误"}],
        missing_requirements=[],
    )
    with pytest.raises(ReportQualityError, match="不存在"):
        generate_checked_report(writer, context())


def test_warning_allows_truthful_partial_report():
    writer = Mock()
    writer.write_topic.return_value = body("行业报告未取得，结论仅依据现有文献")
    writer.review_topic.return_value = TopicReportReview(
        issues=[{"code": "gap", "severity": "warning", "reason": "缺少行业报告"}],
        missing_requirements=[],
    )
    _, review = generate_checked_report(writer, context())
    assert review["warnings"] == ["缺少行业报告"]
    assert writer.write_topic.call_count == 1


def test_unknown_citation_and_expired_review_cannot_complete(monkeypatch):
    writer = Mock()
    writer.write_topic.return_value = body()
    writer.review_topic.return_value = approved()
    monkeypatch.setattr(
        "app.services.topic_report_review.time.monotonic", Mock(side_effect=[0, 0, 2])
    )
    with pytest.raises(ReportQualityError, match="超时"):
        generate_checked_report(writer, context(), deadline=1)
    writer.write_topic.return_value = TopicReportBody(
        summary="摘要", sections=[{"title": "错引", "content": "结论", "source_ids": [99]}]
    )
    with pytest.raises(ValueError):
        generate_checked_report(writer, context())


def test_tables_need_body_rows_and_individual_opt_out_is_respected():
    contract = requirements("请给出对照表，不用时间轴")
    assert contract["formats"] == ["comparison_table"]
    assert format_issues(body("| 概念 | 定义 |\n| --- | --- |"), contract)
    assert not format_issues(body("| 概念 | 定义 |\n| --- | --- |\n| AI | 学科 |"), contract)


def test_followups_keep_paid_budget_and_primary_dimension_order():
    queries = ["人类智能", "人工智能", "大模型", "具身智能"]
    plan = query_schedule(queries, ["web", "news", "industry"], 8, ["q1", "q2", "q3", "q4"])
    assert len(plan) == 8
    assert [q for _, q, _ in plan[:4]] == queries
    assert [q for _, q, _ in plan[4:]] == ["q1", "q2", "q3", "q4"]
    assert len(query_schedule(queries, ["web"], 3, ["q1"])) == 3


def test_timeline_alone_cannot_satisfy_two_distinct_requested_tables():
    draft = body("| 年份 | 代表工作 |\n| --- | --- |\n| 2017 | Transformer |")
    assert format_issues(draft, {"formats": ["comparison_table", "timeline_table"]}) == [
        "缺少要求的概念或方案对照表"
    ]


def test_review_accepts_actual_heading_and_layout_whitespace_only():
    draft = body("这是一段\n有换行的证据表述")
    for excerpt in ["定义", "这是一段 有换行的证据表述"]:
        review = TopicReportReview(
            issues=[
                {"code": "scope", "severity": "error", "excerpt": excerpt, "reason": "需补充限定"}
            ],
            missing_requirements=[],
        )
        validate_review(review, draft, [{"id": 1, "citable": True}])


@pytest.mark.parametrize("negation", ["无需", "不需要", "不必", "不要", "不用"])
def test_explicit_format_opt_out_overrides_planner_and_keyword_fallback(negation):
    from app.schemas.topics import TopicPlan

    plan = TopicPlan(queries=["q"], required_formats=["timeline_table", "comparison_table"])
    assert requirements(negation + "时间轴或表格", plan)["formats"] == []
    assert requirements(negation + "时间轴，只给对照表", plan)["formats"] == ["comparison_table"]
