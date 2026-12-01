"""Bounded topic discovery; evidence snapshots never imply unavailable full-text access."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from html.parser import HTMLParser
from threading import Lock
from typing import Any
from urllib.parse import urlencode, urljoin, urlparse

import feedparser
import httpx

from app.core.config import get_settings
from app.services.safe_http import fetch_public_http, safe_article_url
from app.services.sources.semantic_scholar import SemanticScholarSource

LABELS = {
    "paper": "论文",
    "web": "网页",
    "news": "新闻",
    "industry": "行业报告",
    "ai_news": "近期 AI 资讯",
}
logger = logging.getLogger(__name__)
_paper_lock = Lock()
_provider_next: dict[str, float] = {}
_provider_cooldown: dict[str, float] = {}


class SearchUnavailable(Exception):
    """Only fixed, credential-free diagnostics may be put in this exception."""


def failure_reason(exc: Exception) -> str:
    if isinstance(exc, SearchUnavailable):
        return str(exc)
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code == 429:
            return "请求被限流（HTTP 429），请稍后重试或配置该来源的 API 密钥"
        if code in {401, 403}:
            return f"访问被拒绝（HTTP {code}），请检查密钥和访问权限"
        return f"服务返回 HTTP {code}"
    if isinstance(exc, httpx.TimeoutException):
        return "连接或读取超时，请检查服务端出站网络"
    if isinstance(exc, httpx.TransportError):
        return "网络或 TLS 连接失败，请检查服务端出站网络"
    return "服务响应异常，请稍后重试"


def _paper_provider(name: str, search: Callable[[], list[dict[str, Any]]]) -> list[dict[str, Any]]:
    # Bound requests across concurrent research angles in this worker process.
    with _paper_lock:
        if _provider_cooldown.get(name, 0) > time.monotonic():
            raise SearchUnavailable("限流冷却中，请稍后重试")
        time.sleep(max(0, _provider_next.get(name, 0) - time.monotonic()))
        _provider_next[name] = time.monotonic() + (3 if name == "arXiv" else 1)
        try:
            return search()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 429:
                _provider_cooldown[name] = time.monotonic() + 60
            raise


def _get(url: str, **kwargs: Any) -> httpx.Response:
    """Retry transient transport failures once; never retry throttling/auth failures."""
    for attempt in range(2):
        try:
            response = httpx.get(url, **kwargs)
            if response.status_code >= 500 and attempt == 0:
                time.sleep(1)
                continue
            return response
        except httpx.TransportError:
            if attempt:
                raise
            time.sleep(1)
    raise AssertionError("Unreachable request attempt")


class ArticleText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hidden = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript"}:
            self.hidden += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"}:
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data: str) -> None:
        if not self.hidden and data.strip():
            self.parts.append(data.strip())


def plain_text(value: str) -> str:
    parser = ArticleText()
    parser.feed(value)
    return " ".join(parser.parts)


def _semantic_papers(query: str) -> list[dict[str, Any]]:
    settings = get_settings()
    papers = SemanticScholarSource(settings.semantic_scholar_api_key.get_secret_value()).search(
        query, max_results=5
    )
    return [
        {
            "title": p.title,
            "url": p.url,
            "content": p.abstract[:4500],
            "published_at": p.published_at.isoformat() if p.published_at else None,
            "doi": p.doi,
            "evidence": "论文摘要",
            "kind": "paper",
        }
        for p in papers
        if p.abstract
    ]


def _crossref_papers(query: str) -> list[dict[str, Any]]:
    params: dict[str, str | int] = {
        "query.title": query,
        "rows": 5,
        "filter": "has-abstract:true,type:journal-article",
    }
    if get_settings().crossref_mailto:
        params["mailto"] = get_settings().crossref_mailto
    response = _get(
        "https://api.crossref.org/works",
        params=params,
        headers={"User-Agent": "ResearchRadar/1.0"},
        timeout=15,
    )
    response.raise_for_status()
    rows = []
    for item in response.json().get("message", {}).get("items", []):
        titles, doi = item.get("title"), item.get("DOI")
        abstract = plain_text(str(item.get("abstract") or ""))
        if not titles or not doi or not abstract:
            continue
        parts = item.get("published", {}).get("date-parts", [[]])[0]
        rows.append(
            {
                "title": str(titles[0]),
                "url": f"https://doi.org/{doi}",
                "doi": doi,
                "content": abstract[:4500],
                "kind": "paper",
                "evidence": "论文摘要",
                "published_at": "-".join(str(p).zfill(2) for p in parts) or None,
            }
        )
    return rows


def _arxiv_papers(query: str) -> list[dict[str, Any]]:
    # One bounded request; the SDK's requests.Session has no default timeout.
    words = re.findall(r"[\w-]+", query)[:16]
    response = _get(
        "https://export.arxiv.org/api/query",
        params={
            "search_query": " AND ".join(f'all:"{word}"' for word in words),
            "max_results": 5,
            "sortBy": "relevance",
        },
        headers={"User-Agent": get_settings().arxiv_user_agent},
        timeout=15,
    )
    response.raise_for_status()
    feed = feedparser.parse(response.content)
    if not feed.version:
        raise SearchUnavailable("arXiv 返回的内容不是有效订阅数据")
    return [
        {
            "title": plain_text(p.get("title", "")),
            "url": p.get("id", ""),
            "content": plain_text(p.get("summary", ""))[:4500],
            "kind": "paper",
            "published_at": p.get("published"),
            "evidence": "论文摘要",
        }
        for p in feed.entries
        if p.get("summary")
    ]


def search_papers(query: str) -> list[dict[str, Any]]:
    failures = []
    for name, search in (
        ("Semantic Scholar", _semantic_papers),
        ("Crossref", _crossref_papers),
        ("arXiv", _arxiv_papers),
    ):
        try:
            rows = _paper_provider(name, partial(search, query))
            matched = [row for row in rows if _matches_query(row, query)]
            if matched:
                return matched
        except Exception as exc:
            reason = failure_reason(exc)
            logger.warning("Topic provider %s failed: %s", name, type(exc).__name__)
            failures.append(f"{name}：{reason}")
    if failures:
        raise SearchUnavailable("；".join(failures))
    return []


def _bing_rss(query: str) -> httpx.Response:
    current = "https://www.bing.com/search?" + urlencode({"q": query, "format": "rss"})
    for _ in range(4):
        target = urlparse(current)
        if (
            target.scheme != "https"
            or target.hostname not in {"www.bing.com", "cn.bing.com"}
            or target.username
            or target.password
            or target.port not in {None, 443}
        ):
            raise SearchUnavailable("Bing 返回了非预期的跳转地址")
        response = _get(
            current,
            timeout=15,
            follow_redirects=False,
            headers={"User-Agent": "research-radar/0.1"},
        )
        if response.is_redirect:
            location = response.headers.get("location")
            if not location:
                raise SearchUnavailable("Bing 跳转缺少目标地址")
            current = urljoin(current, location)
            continue
        response.raise_for_status()
        if len(response.content) > 2 * 1024 * 1024:
            raise SearchUnavailable("Bing 返回内容过大")
        return response
    raise SearchUnavailable("Bing 跳转次数过多")


def _matches_query(row: dict[str, Any], query: str) -> bool:
    """Reject obvious RSS query degradation, not a semantic relevance guarantee."""
    text = (str(row.get("title", "")) + " " + str(row.get("content", ""))).casefold()
    chinese = re.findall(r"[\u4e00-\u9fff]{2,}", query)
    if chinese:
        # Preserve the core compound rather than accepting one Chinese character.
        return chinese[0] in text
    generic = {
        "the",
        "and",
        "for",
        "from",
        "with",
        "research",
        "progress",
        "latest",
        "review",
    }
    terms = list(
        dict.fromkeys(
            term for term in re.findall(r"[a-z]{3,}", query.casefold()) if term not in generic
        )
    )
    # Require the subject keywords rather than matching only "computing" or "materials".
    return (
        bool(terms)
        and all(term in text for term in terms[:2])
        and (sum(term in text for term in terms) >= max(1, (len(terms) * 3 + 3) // 4))
    )


def search_web(
    query: str,
    kind: str,
    *,
    report_id: str | None = None,
    generation: int | None = None,
    session: Any | None = None,
    topic: str = "",
) -> list[dict[str, Any]]:
    original_query = query
    suffix = {"web": "", "news": " latest research news", "industry": " industry report 报告 pdf"}
    query += suffix[kind]
    settings = get_settings()
    key = settings.topic_tavily_api_key.get_secret_value()
    rows: list[dict[str, Any]] = []
    if key:
        if session is None or not report_id or generation is None:
            raise SearchUnavailable("付费网页检索未启用")
        from app.services.paid_search import PaidSearchBlocked, PaidSearchService

        try:
            payload = PaidSearchService(session, settings).search_tavily_with_receipt(
                report_id=report_id,
                generation=generation,
                query=query,
                topic=topic or original_query,
                topic_kind="news" if kind == "news" else "general",
            )
        except PaidSearchBlocked as exc:
            raise SearchUnavailable(f"付费网页检索不可用：{exc.reason}") from exc
        rows = payload["results"]
    else:
        response = _bing_rss(query)
        feed = feedparser.parse(response.content)
        if not feed.version:
            raise SearchUnavailable("Bing 未返回有效 RSS，可能遇到验证页；请配置 Tavily")
        rows = [
            {
                "title": e.get("title", ""),
                "url": e.get("link", ""),
                "content": plain_text(e.get("summary", "")),
                "published_date": e.get("published"),
            }
            for e in feed.entries[:10]
        ]
        matched = [row for row in rows if _matches_query(row, original_query)]
        if rows and not matched:
            raise SearchUnavailable("Bing RSS 结果与检索词匹配不足，已过滤；请配置 Tavily")
        rows = matched
    return [
        {
            "title": str(row.get("title") or ""),
            "url": str(row.get("url") or ""),
            "content": plain_text(str(row.get("content") or ""))[:4500],
            "kind": kind,
            "published_at": row.get("published_date"),
            "evidence": "搜索摘要",
        }
        for row in rows[:4]
    ]


def _discover(
    query: str,
    kind: str,
    paid: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    try:
        if kind == "paper":
            rows = search_papers(query)
        elif paid:
            from app.db.session import SessionLocal

            factory = paid.get("session_factory") or SessionLocal
            with factory() as session:
                rows = search_web(
                    query,
                    kind,
                    session=session,
                    report_id=paid["report_id"],
                    generation=paid["generation"],
                    topic=paid.get("topic", ""),
                )
        else:
            rows = search_web(query, kind)
        return rows, None if rows else f"{LABELS[kind]}检索未返回资料：{query}"
    except Exception as exc:
        # Provider errors may include request credentials. Never expose raw exceptions to users.
        logger.warning("Topic discovery failed for %s: %s", kind, type(exc).__name__)
        return [], f"{LABELS[kind]}检索暂不可用（{failure_reason(exc)}）：{query}"


def collect_sources(
    queries: list[str],
    kinds: list[str],
    progress: Callable[[list[dict[str, Any]], list[dict[str, Any]]], None] | None = None,
    *,
    paid: dict[str, Any] | None = None,
    plan: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    if get_settings().topic_search_mode == "tencent":
        from app.services.topic_tencent_sources import collect_tencent_sources

        return collect_tencent_sources(queries, kinds, progress, paid=paid, plan=plan)
    if get_settings().topic_search_mode == "free":
        from app.services.topic_free_sources import collect_free_sources

        return collect_free_sources(queries, kinds, progress)
    tasks = [(query, kind) for query in queries[:4] for kind in dict.fromkeys(kinds)]
    warnings: list[str] = []
    if any(kind != "paper" for kind in kinds) and not (
        get_settings().topic_tavily_api_key.get_secret_value()
    ):
        warnings.append("网页检索使用公开 Bing RSS，覆盖率和稳定性有限，可配置 Tavily 改善。")
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda pair: _discover(pair[0], pair[1], paid=paid), tasks))
    sources: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _, warning in results:
        if warning:
            warnings.append(warning)
    # Give every research angle/source kind a slot before taking more from an earlier query.
    balanced_rows = [
        [rows[index]] for index in range(5) for rows, _ in results if index < len(rows)
    ]
    for rows in balanced_rows:
        for row in rows:
            try:
                url = safe_article_url(str(row.get("url", "")))
            except ValueError:
                continue
            title = str(row.get("title", "")).strip()
            keys = {str(row.get("doi") or "").lower(), url or ""}
            keys.discard("")
            if not url or not title or not row.get("content") or keys & seen:
                continue
            seen.update(keys)
            sources.append({**row, "url": url, "id": len(sources) + 1})
            if len(sources) >= 64:
                break
        if len(sources) >= 64:
            break

    # Best-effort public HTML enrichment; PDFs remain explicitly labelled search excerpts.
    def enrich(source: dict[str, Any]) -> dict[str, Any]:
        from urllib.parse import urlsplit

        def reject_aihot(url: str) -> str:
            if (urlsplit(url).hostname or "").lower() == "aihot.news":
                raise ValueError("AIHOT only supports the approved API collector")
            return url

        if source["kind"] == "paper" or ".pdf" in source["url"].lower():
            return source
        try:
            reject_aihot(source["url"])
            response = fetch_public_http(
                source["url"],
                headers={"User-Agent": "research-radar/0.1"},
                timeout=8,
                max_bytes=1024 * 1024,
                validate_url=reject_aihot,
            )
            if "text/html" in response.headers.get("content-type", ""):
                text = plain_text(response.text)
                if len(text) > 300:
                    source = {**source, "content": text[:4500], "evidence": "网页正文节选"}
        except Exception:
            pass
        return source

    with ThreadPoolExecutor(max_workers=3) as pool:
        sources = list(pool.map(enrich, sources))
    for kind in dict.fromkeys(kinds):
        if not any(source["kind"] == kind for source in sources):
            warnings.append(f"本次未获得可单独引用的{LABELS[kind]}资料，该类型的覆盖不足。")
    return sources, warnings
