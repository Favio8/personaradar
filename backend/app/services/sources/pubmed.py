from __future__ import annotations

import logging
import random
import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from typing import ClassVar
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from app.services.sources.base import PaperCandidate, PaperSource

logger = logging.getLogger(__name__)

_RETRYABLE_STATUSES = {429, 500, 502, 503, 504}
_API_KEY_PARAM_RE = re.compile(r"(api_key=)[^&\s]+", re.IGNORECASE)


def _redact_url_api_key(url: str) -> str:
    if "api_key=" not in url.casefold():
        return url
    parts = urlsplit(url)
    query = [
        (k, "***" if k.casefold() == "api_key" else v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
    ]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _redact_secret(text: str, api_key: str) -> str:
    sanitized = _API_KEY_PARAM_RE.sub(r"\1***", text)
    if api_key:
        sanitized = sanitized.replace(api_key, "***")
    return sanitized


def _sanitized_request(request: httpx.Request | None) -> httpx.Request:
    if request is None:
        return httpx.Request("GET", "https://eutils.ncbi.nlm.nih.gov/entrez/eutils")
    return httpx.Request(request.method, _redact_url_api_key(str(request.url)))


class PubMedSource(PaperSource):
    source_type = "pubmed"
    _rate_lock: ClassVar[threading.Lock] = threading.Lock()
    _last_request_ts: ClassVar[float] = 0.0
    TOPIC_MAP = {
        "q-bio.NC": "neuroscience",
        "q-bio.QM": "quantitative biology",
        "eess.IV": "medical imaging",
        "cs.CV": "medical imaging",
        "q-bio.BM": "biomolecules",
        "q-bio.GN": "genomics",
    }

    def __init__(self, api_key: str = "", email: str = "", timeout: float = 15.0) -> None:
        self.base_url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
        self.api_key = (api_key or "").strip()
        self.email = re.sub(r"[\r\n]+", "", (email or "").strip())
        self.timeout = timeout

    def _auth_params(self) -> dict[str, str]:
        params: dict[str, str] = {"tool": "PersonaRadar"}
        if self.email:
            params["email"] = self.email
        if self.api_key:
            params["api_key"] = self.api_key
        return params

    def search(self, query: str, max_results: int = 10) -> list[PaperCandidate]:
        ids = self._esearch(query, max_results)
        if not ids:
            return []
        return self._efetch(ids)

    def fetch_recent(
        self, categories: list[str], since: datetime, max_results: int = 50
    ) -> list[PaperCandidate]:
        terms: list[str] = []
        for category in categories:
            clean = category.strip()
            if not clean:
                continue
            terms.append(self.TOPIC_MAP.get(clean, clean))
        if not terms:
            terms = ["medical imaging"]
        query = " OR ".join(f"({term})" for term in dict.fromkeys(terms))
        return self.search_window(query, since, max_results)

    def search_window(self, query: str, since: datetime, max_results: int) -> list[PaperCandidate]:
        since_aware = since if since.tzinfo else since.replace(tzinfo=UTC)
        now = datetime.now(UTC)
        date_filter = (
            f'("{since_aware:%Y/%m/%d}"[Date - Publication] : "{now:%Y/%m/%d}"[Date - Publication])'
        )
        full_query = f"({query}) AND {date_filter}"
        return self.search(full_query, max_results=max_results)

    def _get_with_retry(
        self, url: str, *, params: dict[str, str | int], attempts: int = 3
    ) -> httpx.Response:
        last_exc: Exception | None = None
        for attempt in range(attempts):
            self._throttle()
            try:
                response = httpx.get(url, params=params, timeout=self.timeout)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                sanitized_exc = type(exc)(_redact_secret(str(exc), self.api_key))
                last_exc = sanitized_exc
                if attempt + 1 >= attempts:
                    raise sanitized_exc from None
                delay = min(10.0, (2**attempt) * 1.2 + random.uniform(0.1, 0.5))
                time.sleep(delay)
                continue
            status = getattr(response, "status_code", None)
            if isinstance(status, int) and status in _RETRYABLE_STATUSES and attempt + 1 < attempts:
                delay = min(10.0, (2**attempt) * 1.2 + random.uniform(0.1, 0.5))
                logger.warning(
                    "PubMed HTTP %s (attempt %d/%d, api_key=%s); retrying in %.1fs",
                    status,
                    attempt + 1,
                    attempts,
                    "configured" if self.api_key else "none",
                    delay,
                )
                time.sleep(delay)
                continue
            return response
        assert last_exc is not None
        raise last_exc

    def _raise_if_error(self, response: httpx.Response) -> None:
        status = getattr(response, "status_code", None)
        body_text = getattr(response, "text", "")
        if (
            isinstance(status, int)
            and status == 400
            and self.api_key
            and isinstance(body_text, str)
            and "api key" in body_text.casefold()
        ):
            req = _sanitized_request(getattr(response, "request", None))
            raise httpx.HTTPStatusError(
                "PubMed HTTP 400: API key invalid",
                request=req,
                response=httpx.Response(400, request=req),
            )
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            req = _sanitized_request(exc.request)
            code = exc.response.status_code
            raise httpx.HTTPStatusError(
                _redact_secret(f"PubMed HTTP {code}", self.api_key),
                request=req,
                response=httpx.Response(code, request=req),
            ) from None

    def _esearch(self, query: str, max_results: int) -> list[str]:
        response = self._get_with_retry(
            f"{self.base_url}/esearch.fcgi",
            params={
                "db": "pubmed",
                "term": query,
                "retmax": max_results,
                "retmode": "json",
                "sort": "date",
                **self._auth_params(),
            },
        )
        self._raise_if_error(response)
        try:
            payload = response.json()
        except ValueError:
            logger.warning("PubMed esearch returned non-JSON response")
            return []
        if isinstance(payload, dict):
            top_error = str(payload.get("error") or payload.get("ERROR") or "")
            if top_error and "api key" in top_error.casefold():
                req = _sanitized_request(getattr(response, "request", None))
                raise httpx.HTTPStatusError(
                    "PubMed HTTP 400: API key invalid",
                    request=req,
                    response=httpx.Response(400, request=req),
                )
        result = payload.get("esearchresult") if isinstance(payload, dict) else None
        if not isinstance(result, dict):
            return []
        ids = result.get("idlist")
        if not isinstance(ids, list):
            return []
        return [str(item) for item in ids if item]

    def _efetch(self, ids: list[str]) -> list[PaperCandidate]:
        response = self._get_with_retry(
            f"{self.base_url}/efetch.fcgi",
            params={
                "db": "pubmed",
                "id": ",".join(ids),
                "retmode": "xml",
                **self._auth_params(),
            },
        )
        self._raise_if_error(response)
        return self._parse_xml(response.text)

    def _throttle(self) -> None:
        min_interval = 0.12 if self.api_key else 0.35
        with self._rate_lock:
            elapsed = time.monotonic() - PubMedSource._last_request_ts
            if elapsed < min_interval:
                time.sleep(min_interval - elapsed)
            PubMedSource._last_request_ts = time.monotonic()

    def _parse_xml(self, text: str) -> list[PaperCandidate]:
        try:
            root = ET.fromstring(text)
        except ET.ParseError as exc:
            raise RuntimeError(f"PubMed XML parse failed: {exc}") from exc
        papers: list[PaperCandidate] = []
        for article in root.findall(".//PubmedArticle"):
            parsed = self._parse_article(article)
            if parsed is not None:
                papers.append(parsed)
        return papers

    def _parse_article(self, article: ET.Element) -> PaperCandidate | None:
        pmid = self._text(article.find("./MedlineCitation/PMID"))
        if not pmid:
            return None
        title = self._text(article.find("./MedlineCitation/Article/ArticleTitle")) or ""
        abstract_nodes = article.findall("./MedlineCitation/Article/Abstract/AbstractText")
        abstract_parts = [self._text(node) for node in abstract_nodes]
        abstract = " ".join(part for part in abstract_parts if part).strip()
        authors: list[str] = []
        for author in article.findall("./MedlineCitation/Article/AuthorList/Author"):
            collective = self._text(author.find("CollectiveName"))
            if collective:
                authors.append(collective)
                continue
            last = self._text(author.find("LastName"))
            fore = self._text(author.find("ForeName")) or self._text(author.find("Initials"))
            if last and fore:
                authors.append(f"{fore} {last}")
            elif last:
                authors.append(last)
        doi = None
        for article_id in article.findall("./PubmedData/ArticleIdList/ArticleId"):
            if article_id.attrib.get("IdType") == "doi" and article_id.text:
                doi = article_id.text.strip()
                break
        published_at, date_precision = self._parse_pub_date(
            article.find("./MedlineCitation/Article/Journal/JournalIssue/PubDate")
        )
        venue = self._text(article.find("./MedlineCitation/Article/Journal/Title")) or self._text(
            article.find("./MedlineCitation/Article/Journal/ISOAbbreviation")
        )
        raw_meta: dict[str, object] = {"pmid": pmid, "venue": venue}
        if date_precision is not None:
            raw_meta["date_precision"] = date_precision
        return PaperCandidate(
            source="pubmed",
            external_id=pmid,
            title=title,
            authors=authors,
            abstract=abstract,
            url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            doi=doi,
            published_at=published_at,
            raw=raw_meta,
        )

    @staticmethod
    def _text(node: ET.Element | None) -> str:
        if node is None:
            return ""
        return "".join(node.itertext()).strip()

    @staticmethod
    def _parse_pub_date(node: ET.Element | None) -> tuple[datetime | None, str | None]:
        if node is None:
            return None, None
        year_text = "".join(node.findtext("Year") or "").strip()
        if not year_text.isdigit():
            medline = "".join(node.findtext("MedlineDate") or "").strip()
            if medline[:4].isdigit():
                year_text = medline[:4]
            else:
                return None, None
        raw_month = "".join(node.findtext("Month") or "").strip()
        raw_day = "".join(node.findtext("Day") or "").strip()
        month_map = {
            "jan": 1,
            "feb": 2,
            "mar": 3,
            "apr": 4,
            "may": 5,
            "jun": 6,
            "jul": 7,
            "aug": 8,
            "sep": 9,
            "oct": 10,
            "nov": 11,
            "dec": 12,
        }
        has_month = False
        if raw_month.isdigit():
            month = int(raw_month)
            has_month = True
        elif raw_month and raw_month[:3].lower() in month_map:
            month = month_map[raw_month[:3].lower()]
            has_month = True
        else:
            month = 1
        has_day = raw_day.isdigit()
        day = int(raw_day) if has_day else 1
        precision = "day" if (has_month and has_day) else ("month" if has_month else "year")
        try:
            return datetime(int(year_text), month, day, tzinfo=UTC), precision
        except ValueError:
            return None, None
