import calendar
import contextlib
import re
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote

import feedparser
import httpx

from app.services.arxiv_service import ArxivPaper

_ARXIV_ID_PATTERN = re.compile(r"(?P<id>\d{4}\.\d{4,5})(?:v\d+)?")
_ANNOUNCE_PATTERN = re.compile(r"Announce Type:\s*(?P<type>[\w-]+)", re.IGNORECASE)
_ABSTRACT_PATTERN = re.compile(r"Abstract:\s*(?P<abstract>.*)", re.IGNORECASE | re.DOTALL)
_CATEGORY_PATTERN = re.compile(r"^[a-zA-Z0-9._-]+$")
_RETRYABLE_RSS_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
_MAX_RSS_BYTES = 5 * 1024 * 1024  # 5 MiB
_ORIGINAL_HTTPX_GET = httpx.get


class ArxivRssError(RuntimeError):
    pass


def _clean(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _parse_datetime(value: object, *, parsed_struct: Any = None) -> datetime:
    raw = str(value or "").strip()
    if raw:
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            pass
        try:
            parsed = parsedate_to_datetime(raw)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except (TypeError, ValueError):
            pass
    if parsed_struct is not None:
        try:
            ts = calendar.timegm(parsed_struct)
            return datetime.fromtimestamp(ts, tz=UTC)
        except (TypeError, ValueError, OverflowError):
            pass
    return datetime.now(UTC)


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
        published_at=_parse_datetime(
            entry.get("published") or entry.get("updated"),
            parsed_struct=entry.get("published_parsed") or entry.get("updated_parsed"),
        ),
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

    def _read_bounded_feed(self, url: str) -> bytes:
        headers = {"User-Agent": self._user_agent}
        if httpx.get is not _ORIGINAL_HTTPX_GET:
            response = httpx.get(
                url,
                headers=headers,
                timeout=60.0,
                follow_redirects=True,
                trust_env=True,
            )
            response.raise_for_status()
            raw_len = (response.headers.get("content-length") or "").strip()
            if raw_len.isdigit() and int(raw_len) > _MAX_RSS_BYTES:
                raise ArxivRssError("arXiv RSS response exceeded maximum allowed size")
            content = response.content
            if len(content) > _MAX_RSS_BYTES:
                raise ArxivRssError("arXiv RSS response exceeded maximum allowed size")
            return content
        with (
            httpx.Client(timeout=60.0, follow_redirects=True, trust_env=True) as client,
            client.stream("GET", url, headers=headers) as response,
        ):
            response.raise_for_status()
            raw_len = (response.headers.get("content-length") or "").strip()
            if raw_len.isdigit() and int(raw_len) > _MAX_RSS_BYTES:
                raise ArxivRssError("arXiv RSS response exceeded maximum allowed size")
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_bytes():
                total += len(chunk)
                if total > _MAX_RSS_BYTES:
                    raise ArxivRssError("arXiv RSS response exceeded maximum allowed size")
                chunks.append(chunk)
            return b"".join(chunks)

    def fetch(self, categories: list[str], max_results: int = 200) -> list[ArxivPaper]:
        clean_categories = list(
            dict.fromkeys(
                cleaned
                for value in categories
                if (cleaned := value.strip()) and _CATEGORY_PATTERN.fullmatch(cleaned)
            )
        )
        if not clean_categories:
            return []
        encoded = "+".join(quote(cat, safe="._-") for cat in clean_categories)
        url = f"{self._base_url}/{encoded}"
        last_error: httpx.HTTPError | None = None
        content: bytes | None = None
        for attempt in range(3):
            try:
                content = self._read_bounded_feed(url)
                last_error = None
                break
            except httpx.HTTPError as exc:
                last_error = exc
                if (
                    isinstance(exc, httpx.HTTPStatusError)
                    and exc.response.status_code not in _RETRYABLE_RSS_STATUSES
                ):
                    break
                if attempt < 2:
                    delay = float(2**attempt)
                    if isinstance(exc, httpx.HTTPStatusError):
                        raw_ra = exc.response.headers.get("Retry-After")
                        if raw_ra:
                            with contextlib.suppress(ValueError):
                                delay = max(0.5, min(float(raw_ra.strip()), 15.0))
                    time.sleep(delay)
        if last_error is not None or content is None:
            raise ArxivRssError(
                f"arXiv RSS request failed after retries: {last_error}"
            ) from last_error
        feed = feedparser.parse(content)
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
