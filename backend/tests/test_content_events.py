from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from app.core.config import Settings
from app.services.content_events import (
    ContentRecord,
    PairJudgement,
    canonical_content_url,
    group_content_facts,
    group_with_llm,
    select_visible_representatives,
    valid_pair_evidence,
)


def _record(key: str, **kwargs: object) -> ContentRecord:
    payload = {
        "key": key,
        "title": "模型发布",
        "summary": "摘要足够说明发布事实。",
        "url": f"https://news.example/{key}",
        "subjects": ("模型",),
        "published_at": datetime.now(UTC),
    }
    payload.update(kwargs)
    return ContentRecord(**payload)  # type: ignore[arg-type]


def test_same_item_id_collapses_and_version_conflict_does_not() -> None:
    same = group_content_facts(
        [
            _record("a", provider_item_id="item-1", url="https://aihot.news/a"),
            _record("b", provider_item_id="item-1", url="https://aihot.news/b"),
        ]
    )
    assert len(same) == 1
    assert set(same[0].member_keys) == {"a", "b"}
    split = group_content_facts(
        [
            _record("a", provider_item_id="item-1", version="1"),
            _record("b", provider_item_id="item-1", version="2"),
        ]
    )
    assert len(split) == 2


def test_semantic_same_fact_merges_and_uncertain_stays_separate() -> None:
    def same_fact(left: ContentRecord, right: ContentRecord) -> PairJudgement:
        return PairJudgement("same_fact", 0.95, left.title, right.title)

    merged = group_content_facts(
        [_record("a", title="新模型发布说明"), _record("b", title="新模型发布说明")],
        classifier=same_fact,
    )
    assert len(merged) == 1

    def uncertain(left: ContentRecord, right: ContentRecord) -> PairJudgement:
        return PairJudgement("uncertain", 0.99)

    separate = group_content_facts(
        [_record("a", title="新模型发布说明"), _record("b", title="新模型发布说明")],
        classifier=uncertain,
    )
    assert len(separate) == 2


def test_hidden_sources_do_not_appear_as_alternates() -> None:
    groups = group_content_facts(
        [
            _record("a", provider_item_id="item-1"),
            _record("b", provider_item_id="item-1"),
        ]
    )
    visible = select_visible_representatives(groups, {"a"})
    assert visible[0].member_keys == ["a"]


def test_canonical_url_drops_tracking_but_keeps_pdf() -> None:
    assert canonical_content_url("HTTPS://News.Example/a.pdf?utm_source=x&id=1#frag") == (
        "https://news.example/a.pdf?id=1"
    )
    published = datetime(2026, 9, 28, tzinfo=UTC)
    assert _record("a", published_at=published).published_at == published


def test_same_aihot_item_uses_latest_content_then_smallest_numeric_id():
    from datetime import timedelta

    now = datetime.now(UTC)
    records = [
        _record(
            "9",
            provider_item_id="same",
            summary="旧版摘要比新版长很多也不能胜出",
            content_updated_at=now - timedelta(hours=1),
        ),
        _record("10", provider_item_id="same", summary="新版", content_updated_at=now),
    ]
    assert group_content_facts(records)[0].representative_key == "10"
    records[0].content_updated_at = now
    assert group_content_facts(records)[0].representative_key == "9"


@pytest.mark.parametrize("confidence", [True, -1, 2, float("nan"), "0.95"])
def test_pair_rejects_invalid_confidence(confidence):
    assert not valid_pair_evidence(
        dict(relation="same_fact", confidence=confidence, left_evidence="a", right_evidence="b"),
        ["a", "b"],
    )


@pytest.mark.parametrize("relation", [[], {}, None, 3, "invented"])
def test_pair_rejects_malformed_relation_without_exception(relation):
    assert not valid_pair_evidence(
        dict(relation=relation, confidence=0.99, left_evidence="a", right_evidence="b"), ["a", "b"]
    )


def test_invalid_evidence_corrected_once_before_cache_and_reused():
    records = [_record("a"), _record("b")]
    llm = Mock()
    llm.model_in_use.return_value = "test"
    llm.extract_content_facts.return_value = [
        dict(key=r.key, subjects=["模型"], evidence=r.title) for r in records
    ]
    valid = dict(
        relation="same_fact",
        confidence=0.95,
        left_evidence=records[0].title,
        right_evidence=records[1].title,
    )
    llm.classify_content_pairs.side_effect = [[dict(valid, right_evidence="模型...发布")], [valid]]
    cache = Mock()
    cache.get.return_value = None
    settings = Settings(_env_file=None)
    assert len(group_with_llm(records, llm, settings, cache=cache)) == 1
    assert llm.classify_content_pairs.call_count == 2
    assert "evidence_requirement" in llm.classify_content_pairs.call_args.args[0][0]
    cache.set.assert_called_once()
    cache.get.return_value = cache.set.call_args.args[1]
    assert len(group_with_llm(records, llm, settings, cache=cache)) == 1
    assert llm.classify_content_pairs.call_count == 2


@pytest.mark.parametrize("budget, expected_calls", [(20, 2), (1, 1)])
def test_invalid_evidence_not_cached_and_correction_obeys_budget(budget, expected_calls):
    records = [_record("a"), _record("b")]
    llm = Mock()
    llm.extract_content_facts.return_value = [
        dict(key=r.key, subjects=["模型"], evidence=r.title) for r in records
    ]
    llm.classify_content_pairs.return_value = [
        dict(relation="same_fact", confidence=0.99, left_evidence="编造", right_evidence="省略...")
    ]
    cache = Mock()
    cache.get.return_value = None
    groups = group_with_llm(
        records, llm, Settings(_env_file=None, event_dedup_max_pairs=budget), cache=cache
    )
    assert len(groups) == 2
    assert llm.classify_content_pairs.call_count == expected_calls
    cache.set.assert_not_called()
    assert all(r.diagnostic in {"unsupported_pair_evidence", "budget_limited"} for r in records)


def test_same_entities_different_wording_and_developments():
    records = [
        _record("a", title="性能跃升领先榜单", subjects=("claude", "sonnet")),
        _record("b", title="Benchmark records toppled", subjects=("claude", "sonnet")),
    ]

    def same(left, right):
        return PairJudgement("same_fact", 0.96, left.title, right.title)

    assert len(group_content_facts(records, classifier=same)) == 1
    records[1].version = "2"
    records[0].version = "1"
    assert len(group_content_facts(records, classifier=same)) == 2

    def development(left, right):
        return PairJudgement("development", 0.96, left.title, right.title)

    groups = group_content_facts(records, classifier=development)
    assert len(groups) == 2
    assert groups[0].event_key == groups[1].event_key


def test_verified_same_fact_allows_paraphrased_action_but_not_different_relation():
    records = [
        _record("a", action="发布", object="旗舰模型"),
        _record("b", action="推出", object="最新旗舰模型"),
    ]

    def same(left, right):
        return PairJudgement("same_fact", 0.95, left.title, right.title)

    assert len(group_content_facts(records, classifier=same)) == 1

    def different(left, right):
        return PairJudgement("different", 0.99, left.title, right.title)

    groups = group_content_facts(records, classifier=different)
    assert len(groups) == 2
    assert groups[0].event_key != groups[1].event_key
