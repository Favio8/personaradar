"""Free discovery with bounded source requests and explicit evidence provenance."""

from __future__ import annotations

import io
import re
import time
from collections.abc import Callable
from functools import partial
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import feedparser
import httpx
import trafilatura
from pypdf import PdfReader

from app.services.safe_http import assert_public_http_url, assert_public_peer, safe_article_url
from app.services.topic_search_runtime import SearchRuntime, SourceFailure
from app.services.topic_sources import LABELS, _matches_query, plain_text

Row = dict[str, Any]
Progress = Callable[[list[Row], list[Row]], None]


def relevant(row: Row, query: str) -> bool:
    text = (str(row.get("title", "")) + " " + str(row.get("content", ""))).casefold()
    if any(
        term in query.casefold()
        for term in (
            "感算一体",
            "感存算",
            "in-sensor",
            "near-sensor",
            "sensor-computing",
        )
    ):
        text = re.sub(r"通感算(?:控)?一体(?:化)?", "", text)
        return any(
            term in text
            for term in (
                "感算一体",
                "感存算",
                "in-sensor",
                "near-sensor",
                "sensor-computing",
                "in sensor computing",
                "near sensor computing",
            )
        )
    return _matches_query(row, query)


def canonical_url(url: str) -> str:
    parts = urlsplit(url)
    query = urlencode(
        [
            (k, v)
            for k, v in parse_qsl(parts.query)
            if not k.lower().startswith("utm_") and k not in {"fbclid", "gclid"}
        ]
    )
    return urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            parts.path,
            query,
            "",
        )
    )


def identity_keys(row: Row) -> set[str]:
    from app.services.content_events import ContentRecord
    from app.services.content_events import identity_keys as shared_keys

    return set(
        shared_keys(
            ContentRecord(
                key=str(row.get("id") or row["url"]),
                title=row["title"],
                summary=str(row.get("content") or ""),
                url=row["url"],
                doi=str(row.get("doi") or "") or None,
            )
        )
    )


def deduplicate(rows: list[Row], limit: int = 24) -> list[Row]:
    ranks = {
        "metadata": 0,
        "search_snippet": 1,
        "abstract": 2,
        "web_text": 3,
        "document_excerpt": 4,
    }
    selected: list[Row] = []
    index: dict[str, int] = {}
    for row in rows:
        keys = identity_keys(row)
        found = next((index[k] for k in keys if k in index), None)
        if found is None:
            found = len(selected)
            selected.append(row)
        else:
            previous = selected[found]
            alternatives = list(
                dict.fromkeys(
                    [
                        previous["url"],
                        *previous.get("alternate_urls", []),
                        row["url"],
                        *row.get("alternate_urls", []),
                    ]
                )
            )
            if ranks.get(row.get("evidence_level", ""), 0) > ranks.get(
                previous.get("evidence_level", ""), 0
            ):
                selected[found] = row
            selected[found] = {
                **selected[found],
                "alternate_urls": [u for u in alternatives if u != selected[found]["url"]][:3],
            }
        for key in keys:
            index[key] = found
    return [{**row, "id": i + 1} for i, row in enumerate(selected[:limit])]


def balanced_sources(rows: list[Row]) -> list[Row]:
    groups: dict[int, list[Row]] = {}
    for row in rows:
        groups.setdefault(row.get("query_index", 0), []).append(row)
    for group in groups.values():
        group.sort(key=lambda row: not row.get("citable", True))
    ordered = [
        group[i]
        for i in range(max((len(g) for g in groups.values()), default=0))
        for group in groups.values()
        if i < len(group)
    ]
    return deduplicate(ordered, limit=64)


def classify(row: Row) -> Row:
    text = (row["title"] + " " + row.get("content", "")).lower()
    address = urlsplit(row.get("url", ""))
    host = address.hostname or ""
    catalog = any(
        x in text
        for x in ("购买报告", "订购", "报告价格", "报告目录", "downcatalog", "reasons to buy")
    )
    catalog = catalog or any(
        x in host
        for x in (
            "51baogao",
            "chinairn",
            "qianzhan",
            "cir.cn",
            "marketpublishers",
            "researchandmarkets",
        )
    )
    if catalog:
        return {**row, "kind": "web", "document_type": "catalog", "citable": False}
    path = address.path
    if "/book/" in path or "/chapter/" in path or "10.1007/978-" in path:
        return {**row, "kind": "web", "document_type": "book"}
    if (
        row.get("doi")
        or row.get("document_type") == "paper"
        or any(
            x in host
            for x in (
                "nature.com",
                "wiley.com",
                "sciencedirect.com",
                "arxiv.org",
                "springer.com",
                "researchgate.net",
                "pubmed.ncbi.nlm.nih.gov",
                "mdpi.com",
                "pubs.acs.org",
                "pubs.rsc.org",
            )
        )
    ):
        return {**row, "kind": "paper", "document_type": "paper"}
    if row.get("kind") == "industry":
        # Industry is awarded only after retrieving a document and its publisher.
        return {**row, "kind": "web", "document_type": "report_candidate"}
    return row


def get_response(runtime: SearchRuntime, url: str, **kwargs: Any) -> httpx.Response:
    if runtime.remaining() <= 0:
        raise SourceFailure("检索时间预算已用完")
    # Only fixed provider endpoints use this helper. Article URLs use public_fetch below.
    local = url.startswith(runtime.settings.topic_searxng_url.rstrip("/") + "/")
    with (
        httpx.Client(
            proxy=None if local else runtime.settings.topic_search_proxy or None,
            trust_env=False,
            timeout=min(20, runtime.remaining()),
        ) as client,
        client.stream("GET", url, **kwargs) as response,
    ):
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_bytes():
            body.extend(chunk)
            if len(body) > 2 * 1024 * 1024 or runtime.remaining() <= 0:
                raise SourceFailure("来源响应超过大小或时间预算")
        return httpx.Response(
            response.status_code,
            headers={
                k: v
                for k, v in response.headers.items()
                if k.lower() not in {"content-encoding", "content-length"}
            },
            content=bytes(body),
            request=response.request,
        )


def searx(
    runtime: SearchRuntime, query: str, engine: str, kind: str
) -> tuple[list[Row], str | None]:
    language = "zh-CN" if re.search(r"[\u4e00-\u9fff]", query) else "en"
    data = get_response(
        runtime,
        runtime.settings.topic_searxng_url.rstrip("/") + "/search",
        params={"q": query, "engines": engine, "format": "json", "language": language},
    ).json()
    errors = data.get("unresponsive_engines") or []
    rows = []
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        rows.append(
            {
                "title": str(item.get("title") or ""),
                "url": str(item.get("url") or ""),
                "content": plain_text(str(item.get("content") or "")),
                "published_at": item.get("publishedDate"),
                "kind": kind,
                "evidence": "搜索摘要",
                "evidence_level": "search_snippet",
                "doi": item.get("doi"),
            }
        )
    if errors and not rows:
        error = str(errors).lower()
        captcha = "captcha" in error
        throttled = "too many" in error or "429" in error
        raise SourceFailure(
            "来源需要验证" if captcha else "来源暂不可用",
            cooldown=captcha or throttled,
            retry_after=3600 if captcha else 0,
        )
    return rows, "来源返回部分结果" if errors else None


def crossref(runtime: SearchRuntime, query: str) -> tuple[list[Row], None]:
    params: dict[str, Any] = {
        "query.bibliographic": query,
        "rows": 20,
        "filter": "type:journal-article",
    }
    if runtime.settings.crossref_mailto:
        params["mailto"] = runtime.settings.crossref_mailto
    data = get_response(
        runtime,
        "https://api.crossref.org/works",
        params=params,
        headers={"User-Agent": "ResearchRadar/1.0"},
    ).json()
    rows = []
    for item in (data.get("message") or {}).get("items") or []:
        titles = item.get("title") or []
        doi = item.get("DOI")
        if not titles or not doi or item.get("type") != "journal-article":
            continue
        abstract = plain_text(str(item.get("abstract") or ""))
        parts = (item.get("published") or {}).get("date-parts") or [[]]
        rows.append(
            {
                "title": str(titles[0]),
                "doi": doi,
                "url": f"https://doi.org/{doi}",
                "content": abstract,
                "kind": "paper",
                "document_type": "paper",
                "evidence": "论文摘要" if abstract else "仅元数据",
                "evidence_level": "abstract" if abstract else "metadata",
                "citable": bool(abstract),
                "published_at": "-".join(str(p).zfill(2) for p in (parts[0] or [])) or None,
            }
        )
    return rows, None


def rss(runtime: SearchRuntime, query: str, *, arxiv: bool = False) -> tuple[list[Row], None]:
    url = "https://export.arxiv.org/api/query" if arxiv else "https://news.google.com/rss/search"
    params = (
        {"search_query": f'all:"{query}"', "max_results": 5}
        if arxiv
        else {
            "q": query,
            "hl": "en-US",
            "gl": "US",
            "ceid": "US:en",
        }
    )
    feed = feedparser.parse(get_response(runtime, url, params=params).content)
    if not feed.version:
        raise SourceFailure("来源未返回有效订阅数据")
    return [
        {
            "title": str(e.get("title") or ""),
            "url": str(e.get("link") or ""),
            "content": plain_text(str(e.get("summary") or "")),
            "published_at": e.get("published"),
            "kind": "paper" if arxiv else "news",
            "evidence": "论文摘要" if arxiv else "仅元数据",
            "evidence_level": "abstract" if arxiv else "metadata",
            "citable": arxiv,
        }
        for e in feed.entries[:10]
    ], None


def semantic(runtime: SearchRuntime, query: str) -> tuple[list[Row], None]:
    key = runtime.settings.semantic_scholar_api_key.get_secret_value()
    response = get_response(
        runtime,
        "https://api.semanticscholar.org/graph/v1/paper/search",
        params={"query": query, "limit": 5, "fields": "title,url,abstract,year,externalIds"},
        headers={"x-api-key": key} if key else {},
    )
    return [
        {
            "title": p.get("title") or "",
            "url": p.get("url") or "",
            "content": p.get("abstract") or "",
            "kind": "paper",
            "doi": (p.get("externalIds") or {}).get("DOI"),
            "evidence": "论文摘要",
            "evidence_level": "abstract",
            "published_at": str(p.get("year") or "") or None,
        }
        for p in response.json().get("data", [])
        if p.get("abstract")
    ], None


def public_fetch(runtime: SearchRuntime, url: str) -> tuple[bytes, str]:
    deadline = min(runtime.deadline, time.monotonic() + 12)
    proxy = runtime.settings.topic_search_proxy or None
    with httpx.Client(
        proxy=proxy,
        trust_env=False,
        follow_redirects=False,
        timeout=8,
    ) as client:
        for _ in range(4):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SourceFailure("文档超过获取预算")
            if (urlsplit(url).hostname or "").rstrip(".").lower() == "aihot.news":
                raise SourceFailure("AIHOT 只通过公开摘要 API 读取")
            assert_public_http_url(url, resolve=True, proxy_url=proxy, trust_env=False)
            with client.stream(
                "GET",
                url,
                headers={"User-Agent": "ResearchRadar/1.0"},
                timeout=min(8.0, max(1.0, remaining)),
            ) as resp:
                assert_public_peer(resp, proxy_url=proxy, trust_env=False)
                if resp.is_redirect:
                    location = (resp.headers.get("location") or "").strip()
                    if not location:
                        raise SourceFailure("文档跳转缺少目标地址")
                    url = urljoin(url, location)
                    continue
                resp.raise_for_status()
                if resp.status_code != 200:
                    raise SourceFailure("页面需要验证或无法取得正文")
                limit = 10 * 1024 * 1024
                raw_length = (resp.headers.get("content-length") or "").strip()
                if raw_length.isdigit() and int(raw_length) > limit:
                    raise SourceFailure("文档超过大小限制")
                body = bytearray()
                for chunk in resp.iter_bytes():
                    body.extend(chunk)
                    if len(body) > limit or time.monotonic() > deadline:
                        raise SourceFailure("文档超过获取预算")
                return bytes(body), resp.headers.get("content-type", "")
    raise SourceFailure("文档跳转次数过多")


def extract_document(body: bytes, mime: str, row: Row) -> Row:
    if body.startswith(b"%PDF") or "application/pdf" in mime:
        reader = PdfReader(io.BytesIO(body))
        if reader.is_encrypted:
            return {**row, "fetch_status": "encrypted"}
        text = "\n".join(page.extract_text() or "" for page in reader.pages[:50])
        level = "document_excerpt"
    elif "html" in mime:
        sample = body[:100000].decode("utf-8", "replace").lower()
        if any(
            x in sample
            for x in (
                "checking your browser",
                "verify you are human",
                "just a moment...",
                "challenge-platform",
                "访问验证",
            )
        ):
            return {**row, "fetch_status": "challenge"}
        text = str(trafilatura.extract(body, include_comments=False, include_tables=True) or "")
        level = "web_text"
    else:
        return {**row, "fetch_status": "unsupported"}
    if len(text.strip()) < 300:
        return {**row, "fetch_status": "no_text"}
    if re.search(
        r"高度机密|仅供.{0,12}(?:客户专属|内部使用)|confidential.{0,30}client", text[:3000], re.I
    ):
        return {
            **row,
            "content": "",
            "kind": "web",
            "document_type": "restricted",
            "evidence": "仅元数据（文档限制使用）",
            "evidence_level": "metadata",
            "citable": False,
            "fetch_status": "access_restricted",
        }
    if text.count("\ufffd") > max(10, len(text) * 0.02):
        return {**row, "fetch_status": "encoding_error"}
    updated = {
        **row,
        "content": text[:12000],
        "evidence_level": level,
        "evidence": "文档正文节选" if level == "document_excerpt" else "网页正文节选",
        "fetch_status": "extracted",
        "citable": True,
    }
    # A catalog does not become evidence just because its text is downloadable.
    classified = classify(updated)
    if classified.get("document_type") == "catalog":
        return classified
    scholarly = bool(re.search(r"\bdoi\b.{0,30}10\.\d{4,9}/|\babstract\b|摘要", text[:8000], re.I))
    if (
        row.get("kind") != "news"
        and row.get("document_type") != "book"
        and scholarly
        and re.search(r"\breferences\b|参考文献|\bjournal\b|期刊", text, re.I)
    ):
        updated.update(kind="paper", document_type="paper")
        return updated
    if row.get("document_type") == "report_candidate":
        publisher = bool(
            re.search(r"发布|编制|研究院|协会|institute|association|published by", text, re.I)
        )
        structure = sum(
            bool(re.search(p, text, re.I))
            for p in (
                r"目录|contents",
                r"市场|market|产业|industry",
                r"结论|conclusion|建议|recommendation",
            )
        )
        report_title = bool(
            re.search(
                r"白皮书|行业报告|产业报告|white\s*paper|industry\s+report", row["title"], re.I
            )
        )
        if report_title and publisher and structure >= 2 and len(text) >= 2000:
            updated.update(kind="industry", evidence="报告正文节选", document_type="report")
    return updated


def collect_free_sources(
    queries: list[str],
    kinds: list[str],
    progress: Progress | None = None,
) -> tuple[list[Row], list[str]]:
    runtime = SearchRuntime()
    sources: list[Row] = []
    seen: set[str] = set()
    for query_index, query in enumerate(queries[:4]):
        for kind in dict.fromkeys(kinds):
            if runtime.remaining() <= 0:
                break
            language = "zh-CN" if re.search(r"[\u4e00-\u9fff]", query) else "en"
            search_query = query + (
                " white paper 行业报告 filetype:pdf" if kind == "industry" else ""
            )
            providers: list[tuple[str, Callable[[], tuple[list[Row], str | None]]]]
            if kind == "paper":
                providers = [
                    ("crossref", partial(crossref, runtime, query)),
                    ("semantic-scholar", partial(semantic, runtime, query)),
                    ("arxiv", partial(rss, runtime, query, arxiv=True)),
                ]
            elif kind == "news":
                providers = [
                    (
                        "duckduckgo news",
                        partial(searx, runtime, query, "duckduckgo news", "news"),
                    ),
                    ("google-news-rss", partial(rss, runtime, query)),
                ]
            else:
                providers = [
                    (e, partial(searx, runtime, search_query, e, kind))
                    for e in ("duckduckgo", "brave")
                ]
            accepted = 0
            for provider, fetch in providers:
                try:
                    rows = runtime.search(
                        provider,
                        search_query,
                        kind,
                        language,
                        fetch,
                        cache_variant="rows20" if provider == "crossref" else "",
                    )
                except Exception:
                    runtime.diagnostics.append({"provider": provider, "reason": "来源响应解析失败"})
                    rows = []
                matched = [r for r in rows if relevant(r, query)]
                for row in sorted(matched, key=lambda r: not bool(r.get("content")))[
                    : 8 if kind == "paper" else 4
                ]:
                    url = safe_article_url(str(row.get("url") or ""))
                    if not url or not row.get("title") or not relevant(row, query):
                        continue
                    row = classify({**row, "url": url, "query_index": query_index})
                    row.setdefault("citable", bool(row.get("content")))
                    keys = identity_keys(row)
                    if keys & seen:
                        sources = deduplicate([*sources, row], limit=128)
                        continue
                    seen.update(keys)
                    sources.append({**row, "id": len(sources) + 1})
                    accepted += int(row["citable"])
                    if len(sources) >= 128:
                        break
                if progress:
                    progress(balanced_sources(sources), runtime.diagnostics)
                if accepted >= 3 or len(sources) >= 128:
                    break
            if len(sources) >= 128:
                break
        if len(sources) >= 128:
            break
    sources = balanced_sources(sources)
    # Enrichment never invokes a model or bypasses document access restrictions.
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
                if extracted.get("fetch_status") == "extracted":
                    sources[index] = extracted
                    break
                sources[index] = {
                    **row,
                    "fetch_status": extracted.get("fetch_status", "unavailable"),
                }
                if extracted.get("document_type") == "restricted":
                    sources[index] = extracted
                    break
            except httpx.HTTPStatusError as exc:
                sources[index] = {
                    **row,
                    "fetch_status": (
                        "access_restricted"
                        if exc.response.status_code in {401, 402, 403}
                        else "rate_limited"
                        if exc.response.status_code == 429
                        else "unavailable"
                    ),
                }
            except Exception:
                continue
        if progress:
            progress(sources, runtime.diagnostics)
    sources = deduplicate(sources)
    if progress:
        progress(sources, runtime.diagnostics)
    warnings = list(
        dict.fromkeys(
            f"{r['provider']}：{r['reason']}" for r in runtime.diagnostics if r.get("reason")
        )
    )
    if any(s.get("cache_status") == "stale" for s in sources):
        warnings.append("部分来源暂不可用，使用七天内的缓存资料；请查看获取时间。")
    for kind in dict.fromkeys(kinds):
        if not any(s["kind"] == kind and s.get("citable") for s in sources):
            warnings.append(f"本次未获得可单独引用的{LABELS[kind]}资料，该类型的覆盖不足。")
    return sources, warnings
