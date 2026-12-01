"""Offline human-labelled regression. All production collection/sending is excluded.

Replay is the default. Synthetic fixtures exercise the evaluator but can never pass
formal acceptance. Model mode is explicit and reuses production F3/F4/scorers.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent if BACKEND_ROOT.name == "backend" else BACKEND_ROOT
QUALITY_ROOT = REPO_ROOT.parent / ".tmp-quality"
TASKS = {"paper_match", "news_rank", "topic_relevance", "event_pair"}
Row = dict[str, Any]


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def _read_jsonl(path: Path) -> list[Row]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def _validate(rows: list[Row], split: str | None) -> str | None:
    if not rows:
        return "未完成质量验收：数据集为空"
    seen: set[str] = set()
    groups: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        case = row.get("case_id")
        if not case or case in seen:
            return "未完成质量验收：case_id 缺失或重复"
        seen.add(case)
        if row.get("task") not in TASKS:
            return "未完成质量验收：未知任务"
        if row.get("label_status") != "confirmed":
            return "未完成质量验收：存在未经人工确认的标签"
        if not row.get("labeler") or not row.get("reviewer") or row["labeler"] == row["reviewer"]:
            return "未完成质量验收：标注和复核必须是不同的人"
        if not row.get("group_id") or row.get("split") not in {"development", "holdout"}:
            return "未完成质量验收：group_id/split 缺失或无效"
        groups[row["group_id"]].add(row["split"])
    if any(len(splits) > 1 for splits in groups.values()):
        return "未完成质量验收：同一组泄漏到多个 split"
    for row in rows:
        if row.get("schema_version") != 1 or any(
            not row.get(k) for k in ("domain", "material", "gold", "labelled_at", "rights")
        ):
            return "未完成质量验收：缺少 schema/domain/material/gold/labelled_at/rights"
        if not (row.get("member_context") or row.get("topic_context")):
            return "未完成质量验收：缺少脱敏成员或主题上下文"
        if not isinstance(row["gold"], dict) or not isinstance(row["material"], dict):
            return "未完成质量验收：gold/material 必须是对象"
    if split and not any(row["split"] == split for row in rows):
        return "未完成质量验收：指定 split 没有样本"
    return None


def _ratio(numerator: float, denominator: float) -> float | None:
    return numerator / denominator if denominator else None


def classification(rows: list[Row], positive: str) -> Row:
    tp = fp = fn = tn = either = failed = 0
    for row in rows:
        predicted = row.get("prediction") or {}
        failed += bool(predicted.get("error") or not predicted)
        expected = row["gold"].get("relation" if positive == "same_fact" else "label")
        actual = predicted.get("relation" if positive == "same_fact" else "label")
        if expected == "either":
            either += 1
            continue
        is_positive = expected == positive
        selected = actual == positive and not predicted.get("error")
        tp += is_positive and selected
        fp += not is_positive and selected
        fn += is_positive and not selected
        tn += not is_positive and not selected
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "either": either,
        "precision": _ratio(tp, tp + fp),
        "recall": _ratio(tp, tp + fn),
        "f1": _ratio(2 * tp, 2 * tp + fp + fn),
        "cases": len(rows),
        "coverage": _ratio(len(rows) - failed, len(rows)),
        "failed": failed,
        "failure_rate": _ratio(failed, len(rows)),
    }


def ranking(rows: list[Row]) -> Row:
    ndcg: list[float] = []
    precision: list[float] = []
    negatives = failed = 0
    for row in rows:
        grades = row["gold"].get("relevance", {})
        if not isinstance(grades, dict) or not grades:
            failed += 1
            continue
        prediction = row.get("prediction") or {}
        order = prediction.get("ranking") or []
        if (
            prediction.get("error")
            or len(order) != len(set(order))
            or any(str(k) not in grades for k in order)
        ):
            failed += 1
            order = []
        top = [float(grades[str(key)]) for key in order[:3]]
        ideal = sorted([float(g) for g in grades.values()], reverse=True)[:3]

        def dcg(gs):
            return sum((2**grade - 1) / math.log2(i + 2) for i, grade in enumerate(gs))

        if dcg(ideal):
            ndcg.append(dcg(top) / dcg(ideal))
        precision.append(sum(g > 0 for g in top) / min(3, len(grades)))
        negatives += sum(g == 0 for g in top)
    return {
        "cases": len(rows),
        "ndcg_at_3": _ratio(sum(ndcg), len(ndcg)),
        "ndcg_denominator": len(ndcg),
        "precision_at_3": _ratio(sum(precision), len(precision)),
        "negative_top3": negatives,
        "failed": failed,
        "failure_rate": _ratio(failed, len(rows)),
    }


def _metrics(rows: list[Row]) -> Row:
    tasks: Row = {}
    for task in sorted(TASKS):
        subset = [r for r in rows if r["task"] == task]
        result = (
            ranking(subset)
            if task in {"paper_match", "news_rank"}
            else classification(subset, "same_fact" if task == "event_pair" else "select")
        )
        if task == "event_pair":
            result["false_merge_rate"] = _ratio(result["fp"], result["tp"] + result["fp"])
            result["development_merged"] = sum(
                r["gold"].get("relation") == "development"
                and (r.get("prediction") or {}).get("relation") == "same_fact"
                for r in subset
            )
        result["by_domain"] = {
            domain: (
                ranking([r for r in subset if r["domain"] == domain])
                if task in {"paper_match", "news_rank"}
                else classification(
                    [r for r in subset if r["domain"] == domain],
                    "same_fact" if task == "event_pair" else "select",
                )
            )
            for domain in sorted({r["domain"] for r in subset})
        }
        tasks[task] = result
    return {
        "cases": len(rows),
        "by_task": tasks,
        "holdout_metadata_cited": sum(
            r["split"] == "holdout"
            and r["task"] == "topic_relevance"
            and r["material"].get("evidence_level") == "metadata"
            and (r.get("prediction") or {}).get("label") == "select"
            for r in rows
        ),
        "holdout_development_merged": sum(
            r["split"] == "holdout"
            and r["task"] == "event_pair"
            and r["gold"].get("relation") == "development"
            and (r.get("prediction") or {}).get("relation") == "same_fact"
            for r in rows
        ),
    }


class DiskCache:
    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)

    def get(self, key: str) -> str | None:
        path = self.root / (digest(key) + ".json")
        return path.read_text(encoding="utf-8") if path.exists() else None

    def set(self, key: str, value: str, **_: Any) -> None:
        path = self.root / (digest(key) + ".json")
        temporary = path.with_suffix(".tmp")
        temporary.write_text(value, encoding="utf-8")
        temporary.replace(path)


def _predict(row: Row, llm: Any, settings: Any, cache: DiskCache) -> Row:
    from app.services.aihot import _parse_dt
    from app.services.content_events import ContentRecord, group_with_llm
    from app.services.topic_quality import evaluate_topic_sources

    material = row["material"]
    if row["task"] == "topic_relevance":
        context = row["topic_context"]
        result = evaluate_topic_sources(
            [material],
            topic=context["topic"],
            instructions=context.get("instructions", ""),
            selected_kinds={material["kind"]},
            threshold=settings.topic_quality_threshold,
            scorer=llm.score_topic_sources,
            cache=cache,
            model=settings.openai_model,
        )[0]
        return {
            "label": "select" if result["citable"] else "reject",
            "quality": result["quality"],
            "error": "scoring_failed" if result["quality"]["decision"] == "quality_error" else None,
        }
    if row["task"] == "event_pair":
        records = [
            ContentRecord(**{**r, "published_at": _parse_dt(r.get("published_at", ""))})
            for r in material["records"]
        ]
        groups = group_with_llm(
            records, llm, settings, cache=cache, now=_parse_dt(material["evaluated_at"])
        )
        relation = (
            "same_fact"
            if len(groups) == 1
            else "development"
            if len({g.event_key for g in groups}) == 1
            else "different"
        )
        return {
            "relation": relation,
            "diagnostics": [r.diagnostic for r in records],
            "error": "semantic_error"
            if any(r.diagnostic == "semantic_error" for r in records)
            else None,
        }
    from app.db.models import PaperMatch
    from app.schemas.llm import MemberContext
    from app.services.cards import NewsDigestItem, RecommendedMember
    from app.services.news_pipeline import NewsPipelineService
    from app.services.recommendations import select_member_matches
    from app.services.sources.base import PaperCandidate

    member = MemberContext(member_profile_id=1, open_id="offline", **row["member_context"])
    scores: Row = {}
    candidates = material["candidates"]
    for candidate in candidates:
        if row["task"] == "paper_match":
            analysis = llm.analyze_paper(
                PaperCandidate(
                    source="offline",
                    external_id=candidate["id"],
                    title=candidate["title"],
                    authors=[],
                    abstract=candidate["content"],
                    url=candidate["url"],
                ),
                [member],
            )
        else:
            analysis = llm.analyze_news(
                candidate["title"],
                candidate["content"],
                candidate.get("source_name", "offline"),
                [member],
            )
        match = next((m for m in analysis.matches if m.member_profile_id == 1), None)
        if match is None:
            raise ValueError("missing member score")
        scores[candidate["id"]] = match.score
    if row["task"] == "paper_match":
        selected = select_member_matches(
            [PaperMatch(paper_id=i + 1, score=scores[c["id"]]) for i, c in enumerate(candidates)],
            set(),
            3,
        )
        order = [candidates[m.paper_id - 1]["id"] for m in selected]
    else:
        pipeline = object.__new__(NewsPipelineService)
        pipeline._settings = settings.model_copy(update={"news_max_items": 3})
        items = [
            NewsDigestItem(
                i + 1,
                c["title"],
                c["url"],
                c["content"],
                "offline",
                [RecommendedMember("offline", scores[c["id"]], "offline")],
            )
            for i, c in enumerate(candidates)
        ]
        selected_news = pipeline._select_for_member(
            items, "offline", {item.news_item_id for item in items}
        )
        order = [candidates[m.news_item_id - 1]["id"] for m in selected_news]
    return {"scores": scores, "ranking": order}


def _git(*args: str) -> str:
    try:
        result = subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, check=False)
    except OSError:
        return ""
    return result.stdout.decode("utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--split", choices=["development", "holdout"])
    parser.add_argument("--mode", choices=["replay", "model"], default="replay")
    parser.add_argument("--compare")
    parser.add_argument(
        "--thresholds", help="comma-separated integer thresholds; cached scores only"
    )
    parser.add_argument("--version", default="working-tree")
    args = parser.parse_args(argv)
    dataset, output = Path(args.dataset).resolve(), Path(args.output_dir).resolve()
    if (
        not output.is_relative_to(QUALITY_ROOT.resolve())
        or output == dataset
        or dataset.is_relative_to(output)
    ):
        print(
            "output-dir must stay inside research-radar-all/.tmp-quality "
            "and cannot overwrite input",
            file=sys.stderr,
        )
        return 2
    started = datetime.now(UTC).isoformat()
    try:
        rows = _read_jsonl(dataset)
        error = _validate(rows, args.split)
    except (OSError, ValueError, TypeError) as exc:
        print("未完成质量验收：无效数据集 " + type(exc).__name__, file=sys.stderr)
        return 1
    if error:
        print(error, file=sys.stderr)
        return 1
    selected = [dict(r) for r in rows if args.split is None or r["split"] == args.split]
    output.mkdir(parents=True, exist_ok=True)
    from app.services.topic_quality import RULE_VERSION

    rule_hash = digest(
        [
            RULE_VERSION,
            *(
                hashlib.sha256((BACKEND_ROOT / path).read_bytes()).hexdigest()
                for path in (
                    "app/services/llm_service.py",
                    "app/services/content_events.py",
                    "app/services/recommendations.py",
                    "app/services/news_pipeline.py",
                )
            ),
        ]
    )
    model = "fixed-replay"
    if args.mode == "model":
        from app.core.config import get_settings
        from app.services.llm_service import LlmService

        settings = get_settings()
        llm = LlmService(settings)
        model = settings.openai_model
        cache = DiskCache(QUALITY_ROOT / "model-cache")
        for row in selected:
            key = digest(
                [
                    row["material"],
                    row.get("topic_context"),
                    row.get("member_context"),
                    row["task"],
                    model,
                    rule_hash,
                    "production-passes",
                ]
            )
            saved = cache.get(key)
            try:
                prediction = json.loads(saved) if saved else _predict(row, llm, settings, cache)
                row["prediction"] = prediction
                if not prediction.get("error"):
                    cache.set(key, json.dumps(prediction, ensure_ascii=False))
            except Exception as exc:
                row["prediction"] = {"error": type(exc).__name__}
    metrics = _metrics(selected)
    counts = Counter((r["task"], r["split"]) for r in rows)
    complete_samples = len(rows) == 160 and all(
        counts[(task, split)] == count
        for task in TASKS
        for split, count in (("development", 30), ("holdout", 10))
    )
    reasons = []
    if not complete_samples:
        reasons.append("160个人工确认样本或30/10划分未齐")
    if any(r.get("synthetic") or r.get("rights") == "synthetic" for r in rows):
        reasons.append("合成夹具不能作为人工质量验收")
    if not {"event camera", "IQA", "MLLM", "感算一体", "热电"}.issubset(
        {r["domain"] for r in rows}
    ):
        reasons.append("领域覆盖不足")
    task_metrics = metrics["by_task"]
    for task, key, minimum in (
        ("topic_relevance", "precision", 0.9),
        ("topic_relevance", "recall", 0.8),
        ("event_pair", "precision", 0.95),
    ):
        value = task_metrics[task][key]
        if value is None or value < minimum:
            reasons.append(task + " " + key + " 未达门槛")
    if any(task["failed"] for task in task_metrics.values()):
        reasons.append("存在预测失败")
    if metrics["holdout_metadata_cited"] or metrics["holdout_development_merged"]:
        reasons.append("留出集出现禁止错误")
    dataset_hash = hashlib.sha256(dataset.read_bytes()).hexdigest()
    if not args.compare:
        reasons.append("首次基线只记录结果，尚未完成同集版本比较")
    else:
        baseline = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        if baseline.get("dataset_hash") != dataset_hash or baseline.get("split") != (
            args.split or "all"
        ):
            reasons.append("基线数据集或split不同，不能比较")
        else:
            for task in ("paper_match", "news_rank"):
                prior = baseline["metrics"]["by_task"][task]
                current = task_metrics[task]
                if (
                    prior["ndcg_at_3"] is None
                    or current["ndcg_at_3"] is None
                    or current["ndcg_at_3"] < prior["ndcg_at_3"] - 0.02
                    or current["negative_top3"] > prior["negative_top3"]
                ):
                    reasons.append(task + " 排序退化或缺少有效分母")
    if args.split == "development":
        reasons.append("development不能代替留出集验收")
    sweeps = {}
    if args.thresholds:
        for threshold in map(int, args.thresholds.split(",")):
            if not 0 <= threshold <= 100:
                raise ValueError("threshold must be 0..100")
            changed = []
            for row in selected:
                prediction = dict(row.get("prediction") or {})
                quality = prediction.get("quality", {})
                passes = quality.get("passes", [])
                if row["task"] == "topic_relevance" and len(passes) == 2:
                    prediction["label"] = (
                        "select"
                        if all(
                            p.get("concept_match") is True and p.get("sufficient_evidence") is True
                            for p in passes
                        )
                        and sum(p.get("score", 0) for p in passes) >= threshold * 2
                        else "reject"
                    )
                changed.append({**row, "prediction": prediction})
            sweeps[str(threshold)] = _metrics(changed)
    # Exclude dotenv and secrets from provenance; hash source files, never read backend/.env.
    sources = sorted(
        p
        for folder in (BACKEND_ROOT / "app", BACKEND_ROOT / "scripts", REPO_ROOT / "frontend/src")
        for p in folder.rglob("*")
        if p.suffix in {".py", ".ts", ".tsx"}
    )
    payload = {
        "dataset_hash": dataset_hash,
        "code_commit": _git("rev-parse", "HEAD").strip(),
        "workspace_diff_hash": digest(
            _git("diff", "--", "backend/app", "backend/scripts", "frontend/src")
        ),
        "workspace_source_hash": digest(
            [
                (str(p.relative_to(REPO_ROOT)), hashlib.sha256(p.read_bytes()).hexdigest())
                for p in sources
            ]
        ),
        "rule_hash": rule_hash,
        "model": model,
        "temperature": 0 if args.mode == "model" else None,
        "parameters": {"mode": args.mode, "thresholds": args.thresholds},
        "token_usage": None,
        "cost": None,
        "usage_status": "unknown",
        "started_at": started,
        "finished_at": datetime.now(UTC).isoformat(),
        "version": args.version,
        "split": args.split or "all",
        "metrics": metrics,
        "thresholds": sweeps,
        "complete": not reasons,
        "reasons": reasons,
        "mode": args.mode,
    }
    (output / "metrics.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (output / "predictions.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in selected) + "\n", encoding="utf-8"
    )
    lines = [
        "# 质量回归",
        "",
        "未完成质量验收：" + "；".join(reasons)
        if reasons
        else "本数据集门槛通过；结论仅适用于已标注范围。",
        "",
        "逐例金标准、预测与失败原因：",
        "",
    ]
    lines.extend(
        "- "
        + r["case_id"]
        + "："
        + json.dumps(
            {
                "gold": r["gold"],
                "prediction": r.get("prediction") or {"error": "missing_prediction"},
            },
            ensure_ascii=False,
        )
        for r in selected
    )
    (output / "errors.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {"complete": not reasons, "reasons": reasons, "metrics": metrics}, ensure_ascii=False
        )
    )
    return 1 if reasons else 0


if __name__ == "__main__":
    raise SystemExit(main())
