"""OpenAlex metadata discovery through the existing synchronous HTTP stack."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models_paper_insights import PaperQueryCache
from app.services.paper_budgets import PaperWorkPaused, cached_query, fingerprint, reserve_request
from app.services.paper_ingestion import normalized_doi
from app.services.sources.base import PaperCandidate, PaperSource

_RETRYABLE_OPENALEX_STATUSES = frozenset({429, 500, 502, 503, 504})
_MAX_INLINE_RETRY_AFTER = 15.0


def abstract_text(index: object) -> str:
    if not isinstance(index, dict):
        return ""
    words = [
        (int(position), str(word))
        for word, positions in index.items()
        if isinstance(positions, list)
        for position in positions
        if isinstance(position, int)
    ]
    return " ".join(word for _, word in sorted(words))


def from_work(work: dict[str, Any]) -> PaperCandidate | None:
    external_id = str(work.get("id") or "").rsplit("/", 1)[-1]
    title = str(work.get("title") or "").strip()
    if not external_id or not title:
        return None
    primary = work.get("primary_location") or {}
    conference = next(
        (
            location
            for location in [primary, *(work.get("locations") or [])]
            if (location.get("source") or {}).get("type") == "conference"
        ),
        primary,
    )
    source = conference.get("source") or {}
    best = work.get("best_oa_location") or primary
    pdf_url = next(
        (
            location.get("pdf_url")
            for location in [best, primary, *(work.get("locations") or [])]
            if location.get("pdf_url")
        ),
        None,
    )
    publication = str(work.get("publication_date") or "")
    try:
        published = datetime.fromisoformat(publication).replace(tzinfo=UTC)
    except ValueError:
        published = None
    return PaperCandidate(
        source="openalex",
        external_id=external_id,
        title=title,
        authors=[
            str((item.get("author") or {}).get("display_name") or "")
            for item in work.get("authorships") or []
        ],
        abstract=abstract_text(work.get("abstract_inverted_index")),
        url=str(conference.get("landing_page_url") or work.get("doi") or work["id"]),
        pdf_url=pdf_url,
        doi=normalized_doi(work.get("doi")),
        published_at=published,
        raw={
            "venue": source.get("display_name"),
            "venue_id": source.get("id"),
            "venue_type": source.get("type"),
            "type": work.get("type"),
            "citation_count": work.get("cited_by_count"),
            "citation_provider": "openalex",
            "fetched_at": datetime.now(UTC).isoformat(),
            "date_precision": "day" if published else "unknown",
        },
    )


def openalex_pause_key(settings: Settings) -> str:
    key = settings.openalex_api_key.get_secret_value().strip()
    return fingerprint(["openalex_cooldown", fingerprint(key)])


class OpenAlexSource(PaperSource):
    source_type = "openalex"

    def __init__(self, session: Session, settings: Settings) -> None:
        self.session = session
        self.settings = settings

    @staticmethod
    def _get_with_retry(
        url: str, *, params: dict[str, Any], headers: dict[str, str], attempts: int = 3
    ) -> httpx.Response:
        last_exc: Exception | None = None
        for attempt in range(attempts):
            try:
                response = httpx.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=20,
                    follow_redirects=False,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt + 1 >= attempts:
                    raise
                time.sleep(min(8.0, float(2**attempt)))
                continue
            if response.status_code in _RETRYABLE_OPENALEX_STATUSES and attempt + 1 < attempts:
                if response.status_code == 429:
                    body_lower = response.text.casefold()
                    if "daily" in body_lower or "budget" in body_lower:
                        return response
                    raw_ra = response.headers.get("retry-after", "").strip()
                    if raw_ra.isdigit() and int(raw_ra) > _MAX_INLINE_RETRY_AFTER:
                        return response
                    delay = (
                        max(0.5, float(int(raw_ra)))
                        if raw_ra.isdigit()
                        else min(8.0, float(2**attempt))
                    )
                else:
                    delay = min(8.0, float(2**attempt))
                time.sleep(delay)
                continue
            return response
        assert last_exc is not None
        raise last_exc

    def query(
        self,
        query: str,
        *,
        since: datetime | None = None,
        before: datetime | None = None,
        classics: bool = False,
    ) -> list[PaperCandidate]:
        key = self.settings.openalex_api_key.get_secret_value().strip()
        max_pages = self.settings.openalex_max_pages if key else 1
        mode = "keyed" if key else "anonymous"
        limits = [self.settings.openalex_daily_requests]
        if not key:
            limits.append(self.settings.openalex_anonymous_daily_requests)
        daily_limit = min((limit for limit in limits if limit > 0), default=0)
        cooldown_key = openalex_pause_key(self.settings)
        cooldown = self.session.get(PaperQueryCache, cooldown_key, populate_existing=True)
        if cooldown is not None and cooldown.expires_at > datetime.now(UTC):
            raise PaperWorkPaused("openalex_paused", "OpenAlex 正在等待来源额度或速率恢复")
        filters = ["type:article|review|preprint|conference-paper"]
        if since:
            filters.append("from_publication_date:" + since.date().isoformat())
        if before:
            filters.append("to_publication_date:" + before.date().isoformat())
        params: dict[str, Any] = {"search": query, "filter": ",".join(filters), "per_page": 50}
        if classics:
            params["sort"] = "cited_by_count:desc"
        paused_until: list[datetime] = []

        def fetch() -> dict[str, Any]:
            cursor: str | None = "*"
            results: list[dict[str, Any]] = []
            for _ in range(max_pages):
                reserve_request(
                    self.session,
                    "openalex" if key else "openalex_anonymous",
                    daily_limit,
                    utc=True,
                )
                mailto = re.sub(r"[\r\n()]+", "", (self.settings.crossref_mailto or "").strip())
                user_agent = (
                    f"ResearchRadar/1.0 (mailto:{mailto})" if mailto else "ResearchRadar/1.0"
                )
                response = self._get_with_retry(
                    "https://api.openalex.org/works",
                    params={**params, **({"cursor": cursor} if key else {"page": 1})},
                    headers={
                        "User-Agent": user_agent,
                        **({"Authorization": "Bearer " + key} if key else {}),
                    },
                )
                if response.status_code in (401, 403, 429):
                    now = datetime.now(UTC)
                    expires = now + timedelta(minutes=1)
                    retry_after = response.headers.get("retry-after", "").strip()
                    if retry_after.isdigit():
                        expires = now + timedelta(seconds=max(1, min(int(retry_after), 86400)))
                    elif (
                        "daily" in response.text.casefold() or "budget" in response.text.casefold()
                    ):
                        expires = (now + timedelta(days=1)).replace(
                            hour=0, minute=0, second=0, microsecond=0
                        )
                    paused_until.append(expires)
                    raise PaperWorkPaused(
                        "openalex_paused", "OpenAlex 凭证、免费额度或请求速率需要检查"
                    )
                response.raise_for_status()
                payload = response.json()
                results.extend(payload.get("results") or [])
                cursor = (payload.get("meta") or {}).get("next_cursor")
                if not cursor or not payload.get("results"):
                    break
            return {"results": results}

        try:
            data = cached_query(
                self.session,
                {"provider": "openalex", "mode": mode, "pages": max_pages, **params},
                fetch,
                hours=self.settings.paper_search_cache_hours,
            )
        except PaperWorkPaused:
            if paused_until:
                expires = paused_until[-1]
                self.session.execute(
                    insert(PaperQueryCache)
                    .values(
                        key=cooldown_key,
                        owner="openalex",
                        status="paused",
                        payload={},
                        expires_at=expires,
                    )
                    .on_conflict_do_update(
                        index_elements=[PaperQueryCache.key],
                        set_={"expires_at": expires, "status": "paused"},
                    )
                )
                self.session.flush()
            raise
        candidates = [from_work(work) for work in data.get("results", []) if isinstance(work, dict)]
        result = [candidate for candidate in candidates if candidate is not None]
        for candidate in result:
            candidate.raw["api_mode"] = mode
        return result

    def search(self, query: str, max_results: int = 10) -> list[PaperCandidate]:
        return self.query(query)[:max_results]

    def fetch_recent(
        self, categories: list[str], since: datetime, max_results: int = 50
    ) -> list[PaperCandidate]:
        return self.query(" ".join(categories), since=since)[:max_results]
