from datetime import date

from app.services.weekly_report_card import WeeklyReportCardBuilder


def _report(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "summary": {
            "new_papers": 10,
            "recommended": 5,
            "interactions": 2,
            "interaction_rate": 40.0,
        },
        "cross_topics": [
            {
                "paper_id": 1,
                "title": "Cross Paper",
                "url": "http://x",
                "members": ["Alice", "Bob"],
                "member_count": 2,
            }
        ],
        "gaps": [
            {"direction": "cs.CV", "paper_count_7d": 25, "severity": "high"},
            {"direction": "cs.LG", "paper_count_7d": 5, "severity": "medium"},
        ],
        "seminar_picks": [
            {
                "paper_id": 1,
                "title": "Seminar",
                "url": "http://s",
                "members": ["Alice"],
                "member_count": 1,
            }
        ],
        "generated_at": "2026-07-18T09:00:00+00:00",
    }
    base.update(overrides)
    return base


def _build(report: dict[str, object]) -> dict[str, object]:
    return WeeklyReportCardBuilder.build(
        chat_name="测试群",
        week_start=date(2026, 7, 13),
        week_end=date(2026, 7, 19),
        report_data=report,
    )


def test_card_header_contains_chat_name_and_week_range() -> None:
    card = _build(_report())
    title = card["header"]["title"]["content"]
    assert title.startswith("📊 测试群 科研雷达周报")
    assert "2026-07-13 ~ 2026-07-19" in title
    assert card["header"]["template"] == "blue"


def test_card_overview_section_present() -> None:
    card = _build(_report())
    first = card["elements"][0]
    assert first["tag"] == "markdown"
    content = first["content"]
    assert "上周概览" in content
    assert "10" in content  # new_papers
    assert "40.0%" in content  # interaction_rate


def test_card_severity_uses_red_for_high_and_yellow_for_medium() -> None:
    card = _build(_report())
    gap_markdown = next(
        e
        for e in card["elements"]
        if e.get("tag") == "markdown" and "方向盲区" in e.get("content", "")
    )
    content = gap_markdown["content"]
    assert "<font color='red'>[HIGH]</font>" in content
    assert "<font color='yellow'>[MEDIUM]</font>" in content
    assert "cs.CV" in content
    assert "cs.LG" in content


def test_card_omits_empty_optional_sections() -> None:
    card = _build(
        _report(cross_topics=[], gaps=[], seminar_picks=[], comments=[])  # type: ignore[arg-type]
    )
    markdowns = [
        e.get("content", "")
        for e in card["elements"]
        if e.get("tag") == "markdown"
    ]
    joined = "\n".join(markdowns)
    assert "方向盲区" not in joined
    assert "跨成员热点" not in joined
    assert "研讨推荐" not in joined
    assert "成员点评" not in joined


def test_card_comments_section_renders_grouped_comments() -> None:
    comments = [
        {
            "paper_id": 1,
            "title": "Commented Paper",
            "url": "http://c",
            "comments": [
                {"member_name": "张三", "content": "很棒的思路", "sentiment": "positive"},
                {"member_name": "李四", "content": "复现困难", "sentiment": "negative"},
            ],
        }
    ]
    card = _build(_report(comments=comments))  # type: ignore[arg-type]
    comment_markdown = next(
        e
        for e in card["elements"]
        if e.get("tag") == "markdown" and "成员点评" in e.get("content", "")
    )
    content = comment_markdown["content"]
    assert "[Commented Paper](http://c)" in content
    assert "张三：很棒的思路" in content
    assert "李四：复现困难" in content


def test_card_comments_capped_at_five_per_paper() -> None:
    comments = [
        {
            "paper_id": 1,
            "title": "Hot Paper",
            "url": "http://h",
            "comments": [
                {"member_name": f"成员{i}", "content": f"点评{i}", "sentiment": "positive"}
                for i in range(7)
            ],
        }
    ]
    card = _build(_report(comments=comments))  # type: ignore[arg-type]
    comment_markdown = next(
        e
        for e in card["elements"]
        if e.get("tag") == "markdown" and "成员点评" in e.get("content", "")
    )
    content = comment_markdown["content"]
    assert "成员4：点评4" in content
    assert "成员5：点评5" not in content


def test_card_seminar_picks_capped_at_five() -> None:
    picks = [
        {
            "paper_id": i,
            "title": f"t{i}",
            "url": f"http://u{i}",
            "members": ["Alice"],
            "member_count": 1,
        }
        for i in range(8)
    ]
    card = _build(_report(seminar_picks=picks))  # type: ignore[arg-type]
    seminar_markdown = next(
        e
        for e in card["elements"]
        if e.get("tag") == "markdown" and "研讨推荐" in e.get("content", "")
    )
    # Builder caps seminar picks at 5 (enumerate starts at 1)
    assert "1. " in seminar_markdown["content"]
    assert "5. " in seminar_markdown["content"]
    assert "6. " not in seminar_markdown["content"]


def test_card_admin_link_present() -> None:
    card = _build(_report())
    last_markdown = next(
        e
        for e in reversed(card["elements"])
        if e.get("tag") == "markdown"
    )
    assert "/supervisor" in last_markdown["content"]
