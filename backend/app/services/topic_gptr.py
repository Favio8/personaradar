"""Topic retrieval through the gpt-researcher library and Tavily."""

import asyncio
import logging
import os
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlsplit

from app.core.config import Settings, get_settings
from app.services.safe_http import UnsafeUrlError, assert_public_http_url, safe_article_url
from app.services.topic_sources import LABELS, plain_text

logger = logging.getLogger(__name__)
_GPTR_ENV_LOCK = threading.Lock()

_ENV_KEYS = (
    "RETRIEVER",
    "TAVILY_API_KEY",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "FAST_LLM",
    "SMART_LLM",
    "STRATEGIC_LLM",
    "EMBEDDING",
    "IMAGE_GENERATION_ENABLED",
)
_PAPER_HOSTS = (
    "arxiv.org",
    "doi.org",
    "semanticscholar.org",
    "pubmed.ncbi.nlm.nih.gov",
    "nature.com",
    "springer.com",
    "wiley.com",
    "sciencedirect.com",
    "mdpi.com",
    "acm.org",
    "ieee.org",
    "pnas.org",
)
_NEWS_HOSTS = (
    "reuters.com",
    "bbc.com",
    "bbc.co.uk",
    "nytimes.com",
    "theguardian.com",
    "apnews.com",
    "techcrunch.com",
    "news.google.com",
)


class TopicSearchConfigError(Exception):
    """Retrieval cannot start because required configuration is missing."""


_WEB_KINDS = ("web", "news", "industry")
_INDUSTRY_TITLE = re.compile(r"白皮书|行业报告|产业报告|white\s*paper|industry\s+report", re.I)


def research_query(topic: str, instructions: str) -> str:
    return f"主题：{topic}\n调研要求：{instructions}"


def _selected(kinds: list[str], names: tuple[str, ...]) -> list[str]:
    return [kind for kind in dict.fromkeys(kinds) if kind in names]


def collect_academic_papers(topic: str) -> tuple[list[dict[str, Any]], list[str]]:
    from app.services.topic_sources import _arxiv_papers, _crossref_papers

    rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    for name, search in (("Crossref", _crossref_papers), ("arXiv", _arxiv_papers)):
        try:
            found = search(topic)
        except Exception as exc:
            logger.warning("Topic paper source %s failed: %s", name, type(exc).__name__)
            warnings.append(f"{name}暂不可用")
            continue
        for row in found:
            url = safe_article_url(str(row.get("url") or ""))
            if not url:
                continue
            provider = "arxiv" if "arxiv.org" in url else "crossref"
            rows.append(
                {
                    **row,
                    "url": url,
                    "kind": "paper",
                    "provider": provider,
                    "citable": bool(str(row.get("content") or "").strip()),
                    "evidence_level": "abstract",
                }
            )
    return rows, warnings


def coverage_warnings(sources: list[dict[str, Any]], kinds: list[str]) -> list[str]:
    return [
        f"本次未获得可单独引用的{LABELS[kind]}资料，该类型的覆盖不足。"
        for kind in dict.fromkeys(kinds)
        if kind in LABELS and not any(row["kind"] == kind and row.get("citable") for row in sources)
    ]


def _renumber(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{**row, "id": index} for index, row in enumerate(rows[:64], start=1)]


def make_capped_tavily(
    limit: int,
    captured: list[dict[str, Any]] | None = None,
    paid: dict[str, Any] | None = None,
) -> type:
    from gpt_researcher.retrievers.tavily.tavily_search import TavilySearch

    budget = {"left": limit}

    class CappedTavily(TavilySearch):  # type: ignore[misc]
        def search(self, max_results: int = 10) -> list[dict[str, Any]]:
            if budget["left"] <= 0:
                return []
            from app.core.config import get_settings

            settings = get_settings()
            if not paid or not paid.get("report_id"):
                return []
            budget["left"] -= 1
            from app.db.session import SessionLocal
            from app.services.paid_search import PaidSearchBlocked, PaidSearchService

            session_factory = paid.get("session_factory") or SessionLocal
            try:
                with session_factory() as session:
                    payload = PaidSearchService(session, settings).search_tavily_with_receipt(
                        report_id=str(paid["report_id"]),
                        generation=int(paid.get("generation") or 1),
                        query=str(getattr(self, "query", "") or paid.get("topic") or ""),
                        topic=str(paid.get("topic") or ""),
                        topic_kind="general",
                    )
                    session.commit()
            except PaidSearchBlocked:
                return []
            # GPT Researcher consumes retriever results. AIHOT is consumed only by its API,
            # and every URL is validated against public-IP SSRF rules before leaving this boundary.
            results: list[dict[str, Any]] = []
            for item in payload.get("results", []):
                if not isinstance(item, dict):
                    continue
                raw_url = str(item.get("url") or item.get("href") or "")
                clean_url = safe_article_url(raw_url)
                if not clean_url:
                    continue
                if (urlsplit(clean_url).hostname or "").rstrip(".").lower() == "aihot.news":
                    continue
                try:
                    assert_public_http_url(clean_url, resolve=True)
                except UnsafeUrlError:
                    continue
                results.append(item)
            if captured is not None:
                captured.extend(results)
            return results

    return CappedTavily


def classify_url(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    if any(host == name or host.endswith("." + name) for name in _PAPER_HOSTS):
        return "paper"
    if host.startswith("news.") or any(
        host == name or host.endswith("." + name) for name in _NEWS_HOSTS
    ):
        return "news"
    return "web"


def map_sources(
    raw_sources: list[object], kinds: list[str]
) -> tuple[list[dict[str, Any]], list[str]]:
    sources: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_sources:
        if not isinstance(item, dict):
            continue
        url = safe_article_url(str(item.get("url") or item.get("href") or ""))
        if not url:
            continue
        content = plain_text(
            str(item.get("raw_content") or item.get("content") or item.get("body") or "")
        )[:4500]
        title = str(item.get("title") or "").strip() or url
        citable = bool(content.strip())
        kind = classify_url(url)
        if kind == "web" and _INDUSTRY_TITLE.search(title):
            kind = "industry"
        row = {
            "id": len(sources) + 1,
            "title": title[:500],
            "url": url,
            "kind": kind,
            "content": content,
            "evidence": "搜索摘要",
            "evidence_level": "search_snippet",
            "citable": citable,
            "provider": "tavily",
            "published_at": None,
        }
        if url in seen:
            if citable:
                for index, existing in enumerate(sources):
                    if existing["url"] == url and not existing["citable"]:
                        sources[index] = {**row, "id": existing["id"]}
            continue
        seen.add(url)
        sources.append(row)
        if len(sources) >= 64:
            break
    warnings = [
        f"本次未获得可单独引用的{LABELS[kind]}资料，该类型的覆盖不足。"
        for kind in dict.fromkeys(kinds)
        if kind in LABELS and not any(row["kind"] == kind and row["citable"] for row in sources)
    ]
    return sources, warnings


@contextmanager
def researcher_env(settings: Settings) -> Iterator[None]:
    with _GPTR_ENV_LOCK:
        previous = {key: os.environ.get(key) for key in _ENV_KEYS}
        model = settings.openai_model.strip()
        embed_model = settings.topic_embedding_model.strip()
        if ":" not in embed_model:
            embed_model = f"openai:{embed_model}"
        os.environ["RETRIEVER"] = "tavily"
        os.environ["TAVILY_API_KEY"] = settings.topic_tavily_api_key.get_secret_value()
        os.environ["OPENAI_API_KEY"] = settings.openai_api_key.get_secret_value()
        os.environ["OPENAI_BASE_URL"] = settings.openai_base_url
        os.environ["FAST_LLM"] = f"openai:{model}"
        os.environ["SMART_LLM"] = f"openai:{model}"
        os.environ["STRATEGIC_LLM"] = f"openai:{model}"
        os.environ["EMBEDDING"] = embed_model
        os.environ["IMAGE_GENERATION_ENABLED"] = "false"
        try:
            yield
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def _apply_embedding_override(researcher: Any, settings: Settings) -> None:
    base_url = settings.topic_embedding_base_url.strip()
    api_key = settings.topic_embedding_api_key.get_secret_value().strip()
    from gpt_researcher.memory.embeddings import Memory

    model = settings.topic_embedding_model.strip()
    kwargs: dict[str, str] = {"openai_api_base": base_url}
    if api_key:
        kwargs["openai_api_key"] = api_key
    researcher.memory = Memory("openai", model, **kwargs)


def _tavily_sources(
    topic: str,
    instructions: str,
    settings: Settings,
    paid: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    if not settings.openai_model.strip() or not settings.openai_base_url.strip():
        raise TopicSearchConfigError("未配置对话模型，请检查模型服务后再试")
    limit = settings.topic_tavily_max_searches
    captured: list[dict[str, Any]] = []
    with researcher_env(settings):
        from gpt_researcher import GPTResearcher

        researcher = GPTResearcher(
            query=research_query(topic, instructions),
            report_type="research_report",
            max_subtopics=max(1, min(3, limit - 1)),
            verbose=False,
        )
        researcher.retrievers = [make_capped_tavily(limit, captured, paid)]
        # Disable GPTResearcher's unguarded requests/BS4 direct scraping (SSRF bypass);
        # rely solely on Tavily's raw_content collected via PaidSearchService.
        scraper_manager = getattr(researcher, "scraper_manager", None)
        if scraper_manager is not None and hasattr(scraper_manager, "browse_urls"):

            async def _safe_browse_urls(urls: list[str]) -> list[dict[str, Any]]:
                allowed = set(urls)
                return [
                    {
                        "url": str(item.get("url") or item.get("href") or ""),
                        "raw_content": str(
                            item.get("raw_content") or item.get("content") or item.get("body") or ""
                        ),
                        "title": str(item.get("title") or ""),
                    }
                    for item in captured
                    if str(item.get("url") or item.get("href") or "") in allowed
                    and str(
                        item.get("raw_content") or item.get("content") or item.get("body") or ""
                    ).strip()
                ]

            scraper_manager.browse_urls = _safe_browse_urls
        _apply_embedding_override(researcher, settings)
        try:
            asyncio.run(researcher.conduct_research())
        except TopicSearchConfigError:
            raise
        except Exception as exc:
            logger.warning("GPT Researcher retrieval failed: %s", type(exc).__name__)
            if "embed" in str(exc).lower():
                raise TopicSearchConfigError(
                    "检索需要向量模型，请配置 embedding 接口后再试"
                ) from exc
            raise
        raw_sources = [*researcher.get_research_sources(), *captured]
    return map_sources(raw_sources, [])


def collect_with_gptr(
    topic: str,
    instructions: str,
    kinds: list[str],
    paid: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    settings = get_settings()
    want_papers = "paper" in kinds
    web_kinds = _selected(kinds, _WEB_KINDS)
    has_tavily = bool(settings.topic_tavily_api_key.get_secret_value().strip())
    rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    if want_papers:
        papers, paper_warnings = collect_academic_papers(topic)
        rows.extend(papers)
        warnings.extend(paper_warnings)
    if web_kinds and not (
        settings.topic_embedding_base_url.strip() and settings.topic_embedding_model.strip()
    ):
        logger.warning("Skipping GPT Researcher because its embedding endpoint or model is unset")
        warnings.append("未配置向量模型地址或名称，已跳过深度网页检索。")
    elif web_kinds and not has_tavily:
        if not want_papers:
            raise TopicSearchConfigError("未配置网页检索，请配置 Tavily 后再试")
        warnings.append("未配置网页检索，本次未检索网页、新闻和行业报告。")
    elif web_kinds:
        try:
            web_rows, _unused = _tavily_sources(topic, instructions, settings, paid)
        except TopicSearchConfigError:
            if not want_papers:
                raise
            warnings.append("网页检索未配置，本次仅保留论文资料。")
        except Exception as exc:
            logger.warning("Topic web retrieval failed: %s", type(exc).__name__)
            if not want_papers:
                raise
            warnings.append("网页检索失败，本次仅保留论文资料。")
        else:
            rows.extend(web_rows)
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for row in rows:
        url = str(row.get("url") or "")
        if url in seen:
            continue
        seen.add(url)
        unique.append(row)
    sources = _renumber(unique)
    warnings.extend(coverage_warnings(sources, kinds))
    return sources, list(dict.fromkeys(warnings))
