import contextlib
import re
import time
from datetime import UTC, datetime
from typing import Any

import feedparser
import httpx

from app.services.arxiv_service import ArxivPaper

_ARXIV_ID_PATTERN = re.compile(r"(?P<id>\d{4}\.\d{4,5})(?:v\d+)?")
_ANNOUNCE_PATTERN = re.compile(r"Announce Type:\s*(?P<type>[\w-]+)", re.IGNORECASE)
_ABSTRACT_PATTERN = re.compile(r"Abstract:\s*(?P<abstract>.*)", re.IGNORECASE | re.DOTALL)


class ArxivRssError(RuntimeError):
    pass


def _clean(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _parse_datetime(value: object) -> datetime:
    raw = str(value or "").strip()
    if not raw:
        return datetime.now(UTC)
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def parse_rss_entry(entry: Any) -> ArxivPaper | None:
    id_match = _ARXIV_ID_PATTERN.search(str(entry.get("id", "")))
    if id_match is None:
        return None
    summary = str(entry.get("summary", ""))
    announce_match = _ANNOUNCE_PATTERN.search(summary)
    announce_type = str(entry.get("arxiv_announce_type", "")).strip().lower()
    if not announce_type and announce_match:
        announce_type = announce_match.group("type").lower()
    if announce_type not in {"new", "cross"}:
        return None

    abstract_match = _ABSTRACT_PATTERN.search(summary)
    abstract = _clean(abstract_match.group("abstract") if abstract_match else summary)
    external_id = id_match.group("id")
    categories = [
        str(tag.get("term"))
        for tag in entry.get("tags", [])
        if isinstance(tag, dict) and tag.get("term")
    ]
    creator = _clean(entry.get("dc_creator", entry.get("author", "")))
    authors = [name.strip() for name in creator.split(",") if name.strip()]
    url = f"https://arxiv.org/abs/{external_id}"
    for link in entry.get("links", []):
        if isinstance(link, dict) and link.get("rel") == "alternate":
            url = str(link.get("href", url))
            break
    return ArxivPaper(
        external_id=external_id,
        title=_clean(entry.get("title", "")),
        abstract=abstract,
        authors=authors,
        url=url,
        pdf_url=f"https://arxiv.org/pdf/{external_id}.pdf",
        categories=categories,
        published_at=_parse_datetime(entry.get("published", entry.get("updated"))),
        raw={"announce_type": announce_type, "candidate_source": "arxiv_rss"},
    )


class ArxivRssService:
    def __init__(
        self,
        user_agent: str = "research-radar/0.1",
        base_url: str = "https://rss.arxiv.org/atom",
    ) -> None:
        self._user_agent = user_agent
        self._base_url = base_url.rstrip("/")

    def fetch(self, categories: list[str], max_results: int = 200) -> list[ArxivPaper]:
        clean_categories = list(
            dict.fromkeys(value.strip() for value in categories if value.strip())
        )
        if not clean_categories:
            return []
        url = f"{self._base_url}/{'+'.join(clean_categories)}"
        last_error: httpx.HTTPError | None = None
        response: httpx.Response | None = None
        for attempt in range(3):
            try:
                response = httpx.get(
                    url,
                    headers={"User-Agent": self._user_agent},
                    timeout=60.0,
                    follow_redirects=True,
                    trust_env=True,
                )
                response.raise_for_status()
                last_error = None
                break
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt < 2:
                    delay = float(2**attempt)
                    if isinstance(exc, httpx.HTTPStatusError):
                        raw_ra = exc.response.headers.get("Retry-After")
                        if raw_ra:
                            with contextlib.suppress(ValueError):
                                delay = max(0.5, min(float(raw_ra.strip()), 15.0))
                    time.sleep(delay)
        if last_error is not None or response is None:
            raise ArxivRssError(
                f"arXiv RSS request failed after retries: {last_error}"
            ) from last_error
        feed = feedparser.parse(response.content)
        if feed.bozo and not feed.entries:
            raise ArxivRssError(f"arXiv RSS parse failed: {feed.bozo_exception}")
        papers: dict[str, ArxivPaper] = {}
        try:
            for entry in feed.entries:
                paper = parse_rss_entry(entry)
                if paper is not None:
                    papers.setdefault(paper.external_id, paper)
                if len(papers) >= max_results:
                    break
        except (TypeError, ValueError) as exc:
            raise ArxivRssError(f"arXiv RSS entry parse failed: {exc}") from exc
        return list(papers.values())
