"""Finite, low-rate real-source acceptance. No Feishu sends; model is opt-in."""

import argparse
import json
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from app.services.topic_free_sources import collect_free_sources

CASES = [
    ("感算一体材料与系统", ["in-sensor computing materials", "near-sensor computing architecture"]),
    ("钙钛矿稳定性", ["perovskite solar cell stability", "钙钛矿 太阳能电池 稳定性"]),
    ("固态电池", ["solid state battery electrolyte", "固态电池 界面"]),
    ("柔性传感", ["flexible pressure sensor materials", "柔性传感器 材料"]),
    ("二维半导体", ["two dimensional semiconductor transistors", "二维半导体 晶体管"]),
    ("光子计算", ["photonic computing architecture", "光子计算 芯片"]),
    ("存内计算", ["memristor in memory computing", "忆阻器 存内计算"]),
    ("机器人触觉", ["robotic tactile sensing", "机器人 触觉感知"]),
    ("碳捕集", ["carbon capture membrane materials", "碳捕集 膜材料"]),
    ("热电材料", ["thermoelectric materials efficiency", "热电材料 效率"]),
]


def read_records(path: Path) -> list[dict]:
    records = []
    # JSON strings may contain literal Unicode paragraph/line separators.
    # Only physical LF characters delimit JSONL records.
    for line in path.read_text(encoding="utf-8").split("\n"):
        with suppress(ValueError):
            records.append(json.loads(line))
    return records


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--observe-hours", type=int, default=0)
    parser.add_argument("--case", type=int)
    parser.add_argument("--write-report", action="store_true")
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    start = time.time()
    completed = set()
    if args.observe_hours and args.output.exists():
        for previous in read_records(args.output):
            try:
                start = min(start, previous.get("run_started", start))
                completed.add((previous["hour"], previous["topic"]))
            except (ValueError, KeyError):
                continue
    rounds = args.observe_hours or 1
    for hour in range(rounds):
        if args.observe_hours:
            time.sleep(max(0, start + hour * 3600 - time.time()))
        selection = (
            [CASES[args.case]]
            if args.case is not None
            else [CASES[(hour * 2 + offset) % len(CASES)] for offset in range(2)]
            if args.observe_hours
            else CASES
        )
        for topic, queries in selection:
            if (hour, topic) in completed:
                continue
            began = time.monotonic()
            diagnostics = []

            def progress(sources, entries, target=diagnostics):
                target[:] = entries

            try:
                sources, warnings = collect_free_sources(
                    queries, ["paper", "web", "news", "industry"], progress
                )
            except Exception as exc:
                sources, warnings = [], [f"Acceptance failure: {type(exc).__name__}"]
            evidence = [s for s in sources if s.get("citable", True)]
            record = {
                "topic": topic,
                "hour": hour,
                "run_started": start,
                "at": datetime.now(UTC).isoformat(),
                "queries": queries,
                "seconds": round(time.monotonic() - began, 2),
                "count": len(evidence),
                "evidence_gate": len(evidence) >= 5,
                "warnings": warnings,
                "diagnostics": diagnostics,
                "sources": sources,
                "cache_counts": {
                    state: sum(d.get("cache") == state for d in diagnostics)
                    for state in ("miss", "hit", "stale")
                },
            }
            if args.write_report and evidence:
                from app.services.llm_service import LlmService
                from app.services.topics import validate_citations

                report = LlmService().write_topic(
                    {
                        "topic": topic,
                        "instructions": (
                            "分别调研材料与系统角度的研究进展、作用和局限；明确资料缺失。"
                        ),
                        "sources": evidence,
                        "coverage_warnings": warnings,
                    }
                )
                for section in report.sections:
                    validate_citations(section.source_ids, evidence)
                record["report"] = report.model_dump()
            with args.output.open("a", encoding="utf-8") as output:
                output.write(json.dumps(record, ensure_ascii=False) + "\n")
            print(
                json.dumps(
                    {
                        k: v
                        for k, v in record.items()
                        if k not in {"sources", "report", "diagnostics"}
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
    if args.observe_hours:
        time.sleep(max(0, start + rounds * 3600 - time.time()))
        records = read_records(args.output)
        passed = sum(r["evidence_gate"] for r in records)
        summary = {
            "completed_at": datetime.now(UTC).isoformat(),
            "hours": rounds,
            "samples": len(records),
            "evidence_passes": passed,
            "pass_rate": passed / len(records) if records else 0,
            "gate_passed": len(records) == rounds * 2 and passed >= rounds * 2 * 0.9,
            "note": "Evidence counts only; relevance requires separate human review.",
        }
        args.output.with_suffix(".summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )


if __name__ == "__main__":
    main()
