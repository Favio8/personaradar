from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.services.hot_rankings import (
    Observation,
    compute_event_heat,
    heat_index,
    rank_events,
    resolve_publisher,
    trend_label,
)


def test_heat_uses_half_life_and_excludes_window_edge() -> None:
    moment = datetime(2026, 9, 29, 12, tzinfo=UTC)
    observations = [
        Observation(
            "e",
            "domain:a.example",
            moment,
            "c1",
            "标题",
            "这是一段足够进入热点的摘要内容，长度超过二十个字。",
            "ai-models",
            1,
        ),
        Observation(
            "e",
            "domain:b.example",
            moment - timedelta(hours=24),
            "c2",
            "标题",
            "这是一段足够进入热点的摘要内容，长度超过二十个字。",
            "ai-models",
            2,
        ),
        Observation(
            "e",
            "domain:c.example",
            moment - timedelta(hours=48),
            "c3",
            "标题",
            "这是一段足够进入热点的摘要内容，长度超过二十个字。",
            "ai-models",
            3,
        ),
        Observation(
            "e",
            "domain:d.example",
            moment + timedelta(minutes=1),
            "c4",
            "标题",
            "这是一段足够进入热点的摘要内容，长度超过二十个字。",
            "ai-models",
            4,
        ),
    ]
    raw = compute_event_heat(observations, moment)
    assert raw == Decimal("1.5")
    assert heat_index(raw) == Decimal("15.0")
    ranked = rank_events({"e": observations}, moment, comparable=False)
    assert ranked[0]["source_count"] == 2


def test_single_source_does_not_rank() -> None:
    moment = datetime(2026, 9, 29, 12, tzinfo=UTC)
    observations = [
        Observation(
            "e",
            "domain:a.example",
            moment,
            "c1",
            "标题",
            "这是一段足够进入热点的摘要内容，长度超过二十个字。",
            "other",
            1,
        )
    ]
    assert rank_events({"e": observations}, moment) == []


def test_missing_history_is_unknown_and_zero_baseline_is_new() -> None:
    assert trend_label(Decimal("1"), None, comparable=False) == ("unknown", None)
    assert trend_label(Decimal("1"), Decimal(0), comparable=True)[0] == "new"


def test_publisher_aliases_weixin_and_x() -> None:
    aliases = {"deepmind.google": "org:google", "blog.google": "org:google"}
    assert resolve_publisher("https://blog.google/technology/ai/post", aliases) == "org:google"
    assert resolve_publisher("https://deepmind.google/blog/post", aliases) == "org:google"
    assert (
        resolve_publisher("https://mp.weixin.qq.com/s?__biz=abc123", aliases)
        == "account:weixin:abc123"
    )
    assert resolve_publisher("https://x.com/openai/status/1", aliases) == "account:x:openai"
    assert resolve_publisher("https://example.co.uk/story", aliases) == "domain:example.co.uk"
    assert resolve_publisher("https://aihot.news/items/1", aliases) is None
    assert resolve_publisher("https://mp.weixin.qq.com/s/short", aliases) is None


def test_previous_54_hour_window_repeated_publishers_and_thresholds():
    from app.services.hot_rankings import badges_for, build_hourly_series

    moment = datetime(2026, 9, 29, 0, tzinfo=UTC)
    summary = "Synthetic evidence sufficiently detailed to be eligible."
    old = Observation(
        "e", "domain:old.com", moment - timedelta(hours=50), "old", "Old", summary, "other", 1
    )
    assert compute_event_heat([old], moment) == 0
    assert compute_event_heat([old], moment - timedelta(hours=6)) > 0
    repeated = [
        Observation(
            "e",
            "domain:same.com",
            moment - timedelta(hours=i),
            str(i),
            "Title",
            summary,
            "other",
            i + 2,
        )
        for i in range(10)
    ]
    assert compute_event_heat(repeated, moment) == 1
    assert trend_label(Decimal("1.1"), Decimal("1"), comparable=True)[0] == "flat"
    assert trend_label(Decimal(".9"), Decimal("1"), comparable=True)[0] == "flat"
    assert trend_label(Decimal("1.10001"), Decimal("1"), comparable=True)[0] == "up"
    assert "快速升温" in badges_for(
        trend="up",
        trend_pct=Decimal(20),
        new_event=False,
        rank_new=False,
        new_publishers=3,
        publisher_count=6,
    )
    assert "快速升温" not in badges_for(
        trend="up",
        trend_pct=Decimal(20),
        new_event=False,
        rank_new=False,
        new_publishers=2,
        publisher_count=6,
    )
    assert all(p["heat_index"] is None for p in build_hourly_series(repeated, moment))
    assert resolve_publisher("https://alice.github.io/post", {}) == "domain:alice.github.io"
    assert resolve_publisher("https://bob.github.io/post", {}) != "domain:alice.github.io"
