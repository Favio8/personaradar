"""Manual, low-rate live source evaluation. No model or paid search API calls."""

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

SCREEN = [
    ("ddg_en", "in-sensor computing materials", "duckduckgo", "general", "en"),
    ("brave_en", "in-sensor computing materials", "brave", "general", "en"),
    ("bing_en", "in-sensor computing materials", "bing", "general", "en"),
    ("google_en", "in-sensor computing materials", "google", "general", "en"),
    ("bing_news", "感算一体", "bing news", "news", "zh-CN"),
    ("google_news", "感算一体", "google news", "news", "zh-CN"),
    ("ddg_news", "in-sensor computing", "duckduckgo news", "news", "en"),
    ("crossref", "in-sensor computing", "crossref", "science", "en"),
    ("arxiv", "in-sensor computing", "arxiv", "science", "en"),
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--base-url", default="http://127.0.0.1:8888")
    parser.add_argument("--delay", type=float, default=3)
    args = parser.parse_args()
    cases = (
        json.loads(args.cases.read_text(encoding="utf-8-sig")) if args.cases else SCREEN
    )
    records = []
    with httpx.Client(
        base_url=args.base_url, trust_env=False, timeout=45
    ) as client:
        for name, query, engines, category, language in cases:
            start = time.monotonic()
            row = {
                "name": name,
                "endpoint": args.base_url,
                "query": query,
                "engines": engines,
                "category": category,
                "language": language,
                "at": datetime.now(timezone.utc).isoformat(),
            }
            try:
                response = client.get(
                    "/search",
                    params={
                        "q": query,
                        "engines": engines,
                        "language": language,
                        "format": "json",
                    },
                )
                row["status"] = response.status_code
                response.raise_for_status()
                data = response.json()
                row["count"] = len(data.get("results", []))
                row["actual_engines"] = sorted(
                    {e for r in data.get("results", []) for e in r.get("engines", [])}
                )
                row["unresponsive_engines"] = data.get("unresponsive_engines", [])
                row["results"] = [
                    {
                        k: r.get(k)
                        for k in (
                            "title",
                            "url",
                            "content",
                            "engine",
                            "engines",
                            "publishedDate",
                            "doi",
                        )
                    }
                    for r in data.get("results", [])[:10]
                ]
            except Exception as exc:
                row["error"] = type(exc).__name__
            row["seconds"] = round(time.monotonic() - start, 2)
            records.append(row)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(
                json.dumps(
                    {k: v for k, v in row.items() if k != "results"}, ensure_ascii=False
                ),
                flush=True,
            )
            print(
                json.dumps(
                    [(r["title"], r["url"]) for r in row.get("results", [])[:3]],
                    ensure_ascii=False,
                ),
                flush=True,
            )
            time.sleep(max(0, args.delay))


if __name__ == "__main__":
    main()
