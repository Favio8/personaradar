import json
from pathlib import Path

from scripts.evaluate_recommendation_quality import DiskCache, _metrics, main


def _row(case_id: str, split: str = "development", group: str = "g1") -> dict[str, object]:
    return {
        "schema_version": 1,
        "case_id": case_id,
        "task": "topic_relevance",
        "group_id": group,
        "split": split,
        "label_status": "confirmed",
        "labeler": "mentor",
        "reviewer": "student",
        "gold": {"label": "reject"},
    }


def test_eval_rejects_split_leak_and_unconfirmed_labels(tmp_path: Path, monkeypatch) -> None:
    quality = tmp_path / "research-radar-all" / ".tmp-quality"
    quality.mkdir(parents=True)
    dataset = quality / "cases.jsonl"
    leaked = [_row("a", "development", "same"), _row("b", "holdout", "same")]
    dataset.write_text("\n".join(json.dumps(row) for row in leaked), encoding="utf-8")
    monkeypatch.setattr("scripts.evaluate_recommendation_quality.QUALITY_ROOT", quality)
    assert main(["--dataset", str(dataset), "--output-dir", str(quality / "out")]) == 1


def test_eval_rejects_output_outside_quality_dir(tmp_path: Path, monkeypatch) -> None:
    quality = tmp_path / ".tmp-quality"
    quality.mkdir()
    dataset = quality / "cases.jsonl"
    dataset.write_text(json.dumps(_row("a")), encoding="utf-8")
    monkeypatch.setattr("scripts.evaluate_recommendation_quality.QUALITY_ROOT", quality)
    assert main(["--dataset", str(dataset), "--output-dir", str(tmp_path / "elsewhere")]) == 2


def test_metrics_denominators_rank_negatives_and_forbidden_merges():
    base = {
        "domain": "event camera",
        "split": "holdout",
        "material": {"evidence_level": "metadata"},
    }
    rows = [
        {
            **base,
            "task": "topic_relevance",
            "gold": {"label": "select"},
            "prediction": {"label": "select"},
        },
        {
            **base,
            "task": "topic_relevance",
            "gold": {"label": "reject"},
            "prediction": {"label": "select"},
        },
        {
            **base,
            "task": "topic_relevance",
            "gold": {"label": "either"},
            "prediction": {"error": "timeout"},
        },
        {
            **base,
            "task": "event_pair",
            "gold": {"relation": "development"},
            "prediction": {"relation": "same_fact"},
        },
        {
            **base,
            "task": "paper_match",
            "gold": {"relevance": {"a": 3, "b": 2, "c": 0}},
            "prediction": {"ranking": ["a", "c", "b"]},
        },
        {
            **base,
            "task": "news_rank",
            "gold": {"relevance": {"a": 3, "b": 1, "c": 0}},
            "prediction": {"ranking": ["a", "b", "c"]},
        },
    ]
    result = _metrics(rows)
    topic = result["by_task"]["topic_relevance"]
    assert (
        topic["precision"] == 0.5
        and topic["recall"] == 1
        and topic["either"] == 1
        and topic["failed"] == 1
    )
    assert result["holdout_development_merged"] == 1
    assert result["by_task"]["event_pair"]["false_merge_rate"] == 1
    assert result["by_task"]["paper_match"]["ndcg_at_3"] < 1
    assert result["by_task"]["news_rank"]["ndcg_at_3"] == 1
    assert result["by_task"]["news_rank"]["negative_top3"] == 1


def test_replay_emits_real_metrics_but_synthetic_is_never_formal_acceptance(tmp_path, monkeypatch):
    quality = tmp_path / ".tmp-quality"
    quality.mkdir()
    monkeypatch.setattr("scripts.evaluate_recommendation_quality.QUALITY_ROOT", quality)
    row = {
        **_row("synthetic"),
        "domain": "event camera",
        "rights": "synthetic",
        "synthetic": True,
        "labelled_at": "2026-09-29",
        "topic_context": {"topic": "synthetic"},
        "material": {"evidence_level": "metadata"},
        "prediction": {"label": "reject"},
    }
    dataset = quality / "synthetic.jsonl"
    dataset.write_text(json.dumps(row), encoding="utf-8")
    assert main(["--dataset", str(dataset), "--output-dir", str(quality / "out")]) == 1
    result = json.loads((quality / "out" / "metrics.json").read_text(encoding="utf-8"))
    assert result["complete"] is False and result["token_usage"] is None and result["cost"] is None
    assert result["metrics"]["by_task"]["topic_relevance"]["tn"] == 1
    cache = DiskCache(quality / "cache")
    cache.set("model-rule-pass1", "[]")
    assert cache.get("model-rule-pass1") == "[]" and cache.get("model-rule-pass2") is None
