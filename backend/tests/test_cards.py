from datetime import UTC, date, datetime

from app.services.cards import (
    DigestItem,
    NewsDigestItem,
    RecommendedMember,
    build_digest_card,
    build_news_digest_card,
    build_realtime_card,
    markdown_link,
    truncate,
    venue_from_raw,
)


def test_digest_card_contains_mentions_and_disclaimer() -> None:
    card = build_digest_card(
        [
            DigestItem(
                paper_id=1,
                title="A useful paper",
                url="https://arxiv.org/abs/1234.5678",
                summary_zh="这是一篇相关论文。",
                members=[
                    RecommendedMember(open_id="ou_123", score=92, reason="与医学影像方向相关")
                ],
            )
        ]
    )

    serialized = str(card)
    assert '<at id="ou_123"></at>' in serialized
    assert "92%" in serialized
    assert "未经同行评审" in serialized
    assert "感兴趣" in serialized
    assert "'paper_id': '1'" in serialized or '"paper_id": "1"' in serialized
    assert "interested" in serialized


def test_digest_card_marks_explore_items() -> None:
    card = build_digest_card(
        [
            DigestItem(
                paper_id=2,
                title="Adjacent direction paper",
                url="https://arxiv.org/abs/9999.0001",
                summary_zh="探索方向摘要。",
                members=[RecommendedMember(open_id="ou_explore", score=50, reason="探索推荐")],
                is_explore=True,
            )
        ]
    )
    serialized = str(card)
    assert "🧭" in serialized
    assert "Adjacent direction paper" in serialized


def test_truncate_has_stable_limit() -> None:
    assert truncate("a" * 20, 10) == "aaaaaaaaa…"


def test_realtime_card_mentions_and_feedback() -> None:
    card = build_realtime_card(
        DigestItem(
            paper_id=9,
            title="High score paper",
            url="https://arxiv.org/abs/1",
            summary_zh="摘要",
            members=[RecommendedMember(open_id="ou_9", score=88, reason="细方向匹配")],
        )
    )
    text = str(card)
    assert "高相关即时推荐" in text
    assert '<at id="ou_9"></at>' in text
    assert "88%" in text
    assert "感兴趣" in text


def test_digest_card_reports_member_coverage_and_part() -> None:
    card = build_digest_card(
        [],
        coverage={
            "eligible_members": 4,
            "covered_members": 3,
            "no_match_members": 1,
            "unique_papers": 6,
        },
        part=(1, 2),
    )

    serialized = str(card)
    assert "今日覆盖 3/4 位成员" in serialized
    assert "暂无高相关新论文：1 位" in serialized
    assert "1/2" in serialized


def test_venue_from_raw_prefers_venue_over_journal_ref() -> None:
    assert venue_from_raw({"venue": "CVPR 2025"}) == "CVPR 2025"
    assert venue_from_raw({"venue": "", "journal_ref": "Nature 1, 2"}) == "Nature 1, 2"
    assert venue_from_raw({"comment": "accepted"}) == ""
    assert venue_from_raw(None) == ""


def test_digest_card_shows_venue_line() -> None:
    card = build_digest_card(
        [
            DigestItem(
                paper_id=11,
                title="Published paper",
                url="https://arxiv.org/abs/11",
                summary_zh="摘要",
                members=[RecommendedMember(open_id="ou_11", score=90, reason="相关")],
                venue="IEEE TMI",
            )
        ]
    )
    serialized = str(card)
    assert "出处：IEEE TMI" in serialized


def test_digest_card_falls_back_to_source_metadata() -> None:
    card = build_digest_card(
        [
            DigestItem(
                paper_id=12,
                title="Preprint paper",
                url="https://arxiv.org/abs/12",
                summary_zh="摘要",
                members=[RecommendedMember(open_id="ou_12", score=90, reason="相关")],
                source="arxiv",
                categories=["cs.CV", "cs.AI"],
                published_at=datetime(2026, 8, 1, tzinfo=UTC),
            )
        ]
    )
    serialized = str(card)
    assert "出处：arXiv · cs.CV · 2026-08" in serialized


def _panel(card: dict[str, object]) -> dict[str, object] | None:
    for element in card["elements"]:  # type: ignore[index]
        if isinstance(element, dict) and element.get("tag") == "collapsible_panel":
            return element
    return None


def test_digest_card_expands_long_summary_via_panel() -> None:
    long_summary = "这是一段很长的中文摘要，" * 30  # far beyond the 200-char limit
    card = build_digest_card(
        [
            DigestItem(
                paper_id=13,
                title="Long paper",
                url="https://arxiv.org/abs/13",
                summary_zh=long_summary,
                members=[RecommendedMember(open_id="ou_13", score=90, reason="相关")],
            )
        ]
    )
    panel = _panel(card)
    assert panel is not None
    assert panel["header"]["title"]["content"] == "展开完整摘要"  # type: ignore[index]
    panel_markdown = str(panel["elements"])  # type: ignore[index]
    assert long_summary.strip() in panel_markdown
    # The visible line stays truncated.
    markdown = str(card["elements"][0])  # type: ignore[index]
    assert "…" in markdown


def test_digest_card_omits_panel_for_short_summary() -> None:
    card = build_digest_card(
        [
            DigestItem(
                paper_id=14,
                title="Short paper",
                url="https://arxiv.org/abs/14",
                summary_zh="短摘要。",
                members=[RecommendedMember(open_id="ou_14", score=90, reason="相关")],
            )
        ]
    )
    assert _panel(card) is None


def test_realtime_card_has_venue_and_summary_panel() -> None:
    long_summary = "即时推送的长摘要，" * 30  # beyond the 180-char limit
    card = build_realtime_card(
        DigestItem(
            paper_id=15,
            title="Realtime paper",
            url="https://arxiv.org/abs/15",
            summary_zh=long_summary,
            members=[RecommendedMember(open_id="ou_15", score=88, reason="细方向匹配")],
            venue="NeurIPS 2026",
        )
    )
    serialized = str(card)
    assert "出处：NeurIPS 2026" in serialized
    panel = _panel(card)
    assert panel is not None
    assert long_summary.strip() in str(panel["elements"])  # type: ignore[index]


def test_markdown_link_escapes_title_and_rejects_javascript() -> None:
    linked = markdown_link("Safe title](https://evil.example", "https://example.com/a")
    assert "](https://evil.example)" not in linked
    assert linked.endswith("](https://example.com/a)")
    assert markdown_link("Hello", "javascript:alert(1)") == "Hello"


def test_news_digest_card_does_not_inject_markdown_from_title() -> None:
    card = build_news_digest_card(
        [
            NewsDigestItem(
                news_item_id=1,
                title="Click](https://evil.example",
                url="https://example.com/real",
                summary_zh="摘要[bad](https://evil.example)",
                source_name="Source",
                members=[RecommendedMember(open_id="ou_1", score=90, reason="相关")],
            )
        ],
        content_date=date(2026, 9, 7),
    )
    content = str(card)
    assert "](https://evil.example)" not in content
    assert "https://example.com/real" in content

