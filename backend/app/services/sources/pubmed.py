from __future__ import annotations

import logging
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime

import httpx

from app.services.sources.base import PaperCandidate, PaperSource

logger = logging.getLogger(__name__)


class PubMedSource(PaperSource):
    source_type = "pubmed"
    TOPIC_MAP = {
        "q-bio.NC": "neuroscience",
        "q-bio.QM": "quantitative biology",
        "eess.IV": "medical imaging",
        "cs.CV": "medical imaging",
        "q-bio.BM": "biomolecules",
        "q-bio.GN": "genomics",
    }

    def __init__(self, timeout: float = 15.0) -> None:
        self.base_url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
        self.timeout = timeout
        self._last_request = 0.0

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

    def _esearch(self, query: str, max_results: int) -> list[str]:
        self._throttle()
        response = httpx.get(
            f"{self.base_url}/esearch.fcgi",
            params={
                "db": "pubmed",
                "term": query,
                "retmax": max_results,
                "retmode": "json",
                "sort": "date",
            },
            timeout=self.timeout,
        )
        response.raise_for_status()
        payload = response.json()
        result = payload.get("esearchresult") if isinstance(payload, dict) else None
        if not isinstance(result, dict):
            return []
        ids = result.get("idlist")
        if not isinstance(ids, list):
            return []
        return [str(item) for item in ids if item]

    def _efetch(self, ids: list[str]) -> list[PaperCandidate]:
        self._throttle()
        response = httpx.get(
            f"{self.base_url}/efetch.fcgi",
            params={"db": "pubmed", "id": ",".join(ids), "retmode": "xml"},
            timeout=self.timeout,
        )
        response.raise_for_status()
        return self._parse_xml(response.text)

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request
        if elapsed < 0.35:
            time.sleep(0.35 - elapsed)
        self._last_request = time.monotonic()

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
        published_at = self._parse_pub_date(
            article.find("./MedlineCitation/Article/Journal/JournalIssue/PubDate")
        )
        venue = self._text(article.find("./MedlineCitation/Article/Journal/Title")) or self._text(
            article.find("./MedlineCitation/Article/Journal/ISOAbbreviation")
        )
        return PaperCandidate(
            source="pubmed",
            external_id=pmid,
            title=title,
            authors=authors,
            abstract=abstract,
            url=f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            doi=doi,
            published_at=published_at,
            raw={"pmid": pmid, "venue": venue},
        )

    @staticmethod
    def _text(node: ET.Element | None) -> str:
        if node is None:
            return ""
        return "".join(node.itertext()).strip()

    @staticmethod
    def _parse_pub_date(node: ET.Element | None) -> datetime | None:
        if node is None:
            return None
        year_text = "".join(node.findtext("Year") or "").strip()
        if not year_text.isdigit():
            medline = "".join(node.findtext("MedlineDate") or "").strip()
            if medline[:4].isdigit():
                year_text = medline[:4]
            else:
                return None
        month_text = "".join(node.findtext("Month") or "1").strip()
        day_text = "".join(node.findtext("Day") or "1").strip()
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
        if month_text.isdigit():
            month = int(month_text)
        else:
            month = month_map.get(month_text[:3].lower(), 1)
        day = int(day_text) if day_text.isdigit() else 1
        try:
            return datetime(int(year_text), month, day, tzinfo=UTC)
        except ValueError:
            return None
