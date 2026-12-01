"""Dimension-first paid discovery, then free papers and bounded body extraction."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from functools import partial
from typing import Any

import httpx

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.services.paid_search import PaidSearchBlocked
from app.services.tencent_search import TencentSearchService, configured, diagnostic
from app.services.topic_free_sources import (
    Progress,
    Row,
    balanced_sources,
    classify,
    crossref,
    extract_document,
    public_fetch,
    relevant,
    rss,
)
from app.services.topic_gptr import TopicSearchConfigError, coverage_warnings
from app.services.topic_search_runtime import SearchRuntime


def query_schedule(
    queries: list[str], kinds: list[str], limit: int, followups: list[str] | None = None
) -> list[tuple[int, str, str]]:
    selected = [kind for kind in dict.fromkeys(kinds) if kind in {"web", "news", "industry"}]
    if not selected:
        return []
    primary = "web" if "web" in selected else selected[0]
    result = [(index, query, primary) for index, query in enumerate(queries[:4])]
    if followups and queries:
        for index, query in enumerate(followups[:4]):
            if query.strip() and len(result) < limit:
                result.append((index % len(queries[:4]), query.strip()[:250], primary))
        return result[:limit]
    remaining = [kind for kind in selected if kind != primary]
    # All dimensions receive a primary request before supplements consume any slots.
    for round_index in range(len(remaining)):
        for offset, query in enumerate(queries[:4]):
            if len(result) < limit:
                kind = remaining[(offset + round_index) % len(remaining)]
                result.append((offset, query, kind))
    return result[:limit]


def collect_tencent_sources(
    queries: list[str],
    kinds: list[str],
    progress: Progress | None = None,
    *,
    paid: dict[str, Any] | None = None,
    plan: dict[str, Any] | None = None,
) -> tuple[list[Row], list[str]]:
    settings = get_settings()
    wants_web = any(kind in kinds for kind in ("web", "news", "industry"))
    if wants_web and not configured(settings):
        raise TopicSearchConfigError(diagnostic("missing_key"))
    if wants_web and (not paid or not paid.get("report_id")):
        raise TopicSearchConfigError("腾讯检索需要先创建报告，以记录调用次数")
    runtime = SearchRuntime()
    sources: list[Row] = []
    warnings: list[str] = []
    queries = list(dict.fromkeys(q.strip()[:250] for q in queries if q.strip()))[:4]

    def emit() -> None:
        if progress:
            progress(balanced_sources(sources), runtime.diagnostics)

    followups = list((plan or {}).get("followup_queries") or [])
    for index, query, kind in query_schedule(
        queries, kinds, settings.topic_tencent_max_searches, followups
    ):
        if runtime.remaining() <= 0:
            warnings.append("本次检索时间已用完，使用已有资料继续；部分查询未执行。")
            break
        search_query = query + (" 白皮书 行业报告 white paper" if kind == "industry" else "")
        try:
            assert paid is not None
            with SessionLocal() as session:
                result = TencentSearchService(session, settings).search(
                    report_id=str(paid["report_id"]),
                    generation=int(paid["generation"]),
                    query=search_query,
                    topic=str(paid.get("topic") or ""),
                    kind=kind,
                    runtime=runtime,
                )
        except PaidSearchBlocked as exc:
            message = diagnostic(exc.reason)
            warnings.append(message)
            runtime.diagnostics.append({"provider": "腾讯元宝搜索", "reason": message})
            emit()
            if exc.reason in {
                "missing_key",
                "daily_budget",
                "budget_zero",
                "provider_cooldown",
                "credentials",
                "service_unavailable",
                "provider_limit",
                "capacity",
            }:
                break
            continue
        fetched_at = result.get("fetched_at") or datetime.now(UTC).isoformat()
        accepted = 0
        for item in result.get("results", []):
            row = classify(
                {
                    **item,
                    "query_index": index,
                    "kind": kind,
                    "provider": "腾讯元宝搜索",
                    "fetched_at": fetched_at,
                    "cache_status": "hit" if result["reused"] else "miss",
                    "evidence": "搜索摘要" if item.get("content") else "仅元数据",
                    "evidence_level": "search_snippet" if item.get("content") else "metadata",
                    "citable": bool(item.get("content")),
                    "provider_request_id": result.get("request_id"),
                    "receipt_id": result["receipt_id"],
                }
            )
            if relevant(row, query):
                sources.append(row)
                accepted += 1
        runtime.diagnostics.append(
            {
                "provider": "腾讯元宝搜索",
                "query_index": index,
                "kind": kind,
                "count": accepted,
                "cache": "hit" if result["reused"] else "miss",
                "request_id": result.get("request_id"),
            }
        )
        if result.get("partial"):
            warnings.append("腾讯搜索部分结果缺少字段或格式异常，已保留其他有效结果。")
        emit()

    if "paper" in kinds:
        # Each dimension gets Crossref before any dimension tries an auxiliary source.
        missing: list[tuple[int, str]] = []
        for index, query in enumerate(queries):
            if runtime.remaining() <= 0:
                break
            language = "zh-CN" if re.search(r"[\u4e00-\u9fff]", query) else "en"
            rows = runtime.search(
                "crossref",
                query,
                "paper",
                language,
                partial(crossref, runtime, query),
                cache_variant="rows20",
            )
            matched = [dict(row, query_index=index) for row in rows if relevant(row, query)]
            sources.extend(matched[:8])
            if not any(row.get("citable") for row in matched):
                missing.append((index, query))
            emit()
        for index, query in missing:
            if runtime.remaining() <= 0:
                break
            rows = runtime.search(
                "arxiv", query, "paper", "en", partial(rss, runtime, query, arxiv=True)
            )
            sources.extend(dict(row, query_index=index) for row in rows if relevant(row, query))
            emit()
    sources = balanced_sources(sources)
    for index, row in enumerate(sources):
        if runtime.remaining() <= 0:
            break
        if row.get("evidence_level") == "abstract" or row.get("document_type") == "catalog":
            continue
        sources[index] = {**row, "fetch_status": "unavailable"}
        for url in [row["url"], *row.get("alternate_urls", [])]:
            if runtime.remaining() <= 0:
                break
            try:
                body, mime = public_fetch(runtime, url)
                extracted = extract_document(body, mime, {**row, "url": url})
                sources[index] = extracted
                if (
                    extracted.get("fetch_status") == "extracted"
                    or extracted.get("document_type") == "restricted"
                ):
                    break
            except httpx.HTTPStatusError as exc:
                sources[index]["fetch_status"] = (
                    "access_restricted"
                    if exc.response.status_code in {401, 402, 403}
                    else "unavailable"
                )
            except Exception:
                continue
        emit()
    sources = balanced_sources(sources)
    warnings.extend(
        f"{d['provider']}：{d['reason']}"
        for d in runtime.diagnostics
        if d.get("reason") and d["provider"] != "腾讯元宝搜索"
    )
    warnings.extend(coverage_warnings(sources, kinds))
    emit()
    return sources, list(dict.fromkeys(warnings))
