"""Ingest official RSS news and prepare/push a per-chat yesterday digest."""

from __future__ import annotations

import logging
import time
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

from sqlalchemy import delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.redis import get_redis
from app.db.models import (
    FeishuChat,
    JobRun,
    MemberProfile,
    NewsFeed,
    NewsItem,
    NewsMatch,
    NewsPushLog,
)
from app.schemas.llm import MemberContext, NewsAnalysis
from app.services.aihot import _parse_dt, content_hash, is_aihot_feed_url, next_backoff
from app.services.cards import (
    NewsDigestItem,
    NewsSearchHit,
    RecommendedMember,
    build_news_digest_card,
)
from app.services.content_events import desktop_news_key
from app.services.feishu_service import FeishuService
from app.services.follow_groups import group_feed_ids
from app.services.follow_service import (
    FollowKeys,
    apply_news_follow_boost,
    follow_keys_by_open_id,
)
from app.services.jobs import JobCancelledError, mark_job_completed, mark_job_running
from app.services.llm_service import LlmService
from app.services.member_chats import open_ids_for_chat, profiles_for_chat
from app.services.news_feeds import (
    OFFICIAL_RSS,
    effective_feed_ids,
    is_official_feed,
    load_official_feeds,
    load_prefs_for_open_ids,
)
from app.services.news_relevance import POLICY_VERSION, news_input_hash, qualify_news, raw_score
from app.services.news_rss import NewsRssService, ParsedNewsEntry
from app.services.night_queue import (
    PUSH_MODE_DIRECT,
    NightQueueService,
    is_night,
    min_interval_seconds,
    news_push_mode,
)
from app.services.profile_learning import build_context_keywords
from app.services.rate_limiter import SlidingWindowLimiter
from app.services.single_user import LOCAL_CHAT, LOCAL_SCHOLAR, is_local_delivery

logger = logging.getLogger(__name__)


class NewsBudgetExhaustedError(RuntimeError):
    """Raised when news preparation reaches its model call or time budget."""


def _to_digest(
    item: NewsItem,
    feed: NewsFeed,
    members: list[RecommendedMember],
    summary_zh: str,
) -> NewsDigestItem:
    raw = dict(item.raw or {})
    withdrawn = bool(raw.get("withdrawn"))
    provider_item_id = str(raw.get("provider_item_id") or "")
    return NewsDigestItem(
        news_item_id=item.id,
        title="来源已撤回" if withdrawn else item.title,
        url=item.url,
        summary_zh="" if withdrawn else summary_zh,
        source_name=feed.name,
        members=[] if withdrawn else members,
        original_url=None if withdrawn else item.original_url,
        provider=str(raw.get("provider") or ""),
        provider_item_id=provider_item_id,
        fact_id=item.event_fact_id or "",
    )


def _collapse_same_document(items: list[NewsDigestItem]) -> list[NewsDigestItem]:
    seen: dict[str, NewsDigestItem] = {}
    order: list[str] = []
    for item in items:
        key = item.fact_id or item.provider_item_id or f"url:{item.url}"
        current = seen.get(key)
        if current is None:
            seen[key] = item
            order.append(key)
            continue
        seen[key] = replace(current, alternate_count=current.alternate_count + 1)
    return [seen[key] for key in order]


NEWS_JOB_KINDS = frozenset({"news_digest", "manual_news_digest"})


def news_content_date(push_local_date: date) -> date:
    """Content window is the calendar day before the push date."""
    return push_local_date - timedelta(days=1)


def news_dedupe_key(chat_id: str, content_date: date) -> str:
    return f"news:{chat_id}:{content_date.isoformat()}"


def content_day_bounds(content_date: date, timezone: str) -> tuple[datetime, datetime]:
    zone = ZoneInfo(timezone)
    start_local = datetime.combine(content_date, datetime.min.time(), tzinfo=zone)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(UTC), end_local.astimezone(UTC)


def item_haystack(title: str, summary: str) -> str:
    return f"{title}\n{summary}".casefold()


def negative_excluded(haystack: str, negatives: list[str]) -> bool:
    return any(keyword.strip().casefold() in haystack for keyword in negatives if keyword.strip())


def keyword_prefilter_keep(
    haystack: str,
    positives: list[str],
    negatives: list[str],
    *,
    require_positive: bool = True,
) -> bool:
    if negative_excluded(haystack, negatives):
        return False
    if not require_positive:
        return True
    clean_positives = [keyword.strip() for keyword in positives if keyword.strip()]
    if not clean_positives:
        return True
    return any(keyword.casefold() in haystack for keyword in clean_positives)


def search_news_items(
    session: Session,
    query: str,
    *,
    limit: int = 5,
    official_only: bool = True,
) -> list[NewsSearchHit]:
    clean = query.strip()
    if not clean:
        return []
    pattern = f"%{clean}%"
    filters = [
        or_(
            NewsItem.title.ilike(pattern),
            NewsItem.summary.ilike(pattern),
            NewsItem.summary_zh.ilike(pattern),
        )
    ]
    if official_only:
        filters.append(NewsFeed.source_kind == OFFICIAL_RSS)
    rows = list(
        session.execute(
            select(NewsItem, NewsFeed.name)
            .join(NewsFeed, NewsFeed.id == NewsItem.feed_id)
            .where(*filters)
            .order_by(NewsItem.published_at.desc())
            .limit(limit)
        )
    )
    hits: list[NewsSearchHit] = []
    for item, source_name in rows:
        hits.append(
            NewsSearchHit(
                title=item.title,
                url=item.url,
                source_name=str(source_name),
                published_at=item.published_at,
                summary=item.summary_zh or item.summary,
            )
        )
    return hits


class NewsPipelineService:
    def __init__(
        self,
        session: Session,
        settings: Settings | None = None,
        rss_service: NewsRssService | None = None,
        llm: LlmService | None = None,
        feishu: FeishuService | None = None,
        limiter: SlidingWindowLimiter | None = None,
        *,
        connect_limiter: bool = True,
    ) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self._rss = rss_service or NewsRssService(self._settings.news_user_agent)
        self._llm = llm
        self._feishu = feishu
        self._alternates: dict[int, list[tuple[NewsItem, NewsFeed]]] = {}
        self._lab_members: set[str] = set()
        self._active_job: JobRun | None = None
        self._phase = "preparing"
        self._model_calls = 0
        self._analysis_failures = 0
        self._prepare_deadline = 0.0
        self._limiter: SlidingWindowLimiter | None
        if limiter is not None:
            self._limiter = limiter
        elif connect_limiter:
            try:
                self._limiter = SlidingWindowLimiter(get_redis())
            except Exception:
                logger.warning("News rate limiter unavailable; pushes will not be throttled")
                self._limiter = None
        else:
            self._limiter = None

    def _ensure_llm(self) -> LlmService:
        if self._llm is None:
            self._llm = LlmService(
                self._settings.model_copy(update={"openai_max_retries": 0}),
                request_guard=self._before_model_request,
            )
        return self._llm

    def _checkpoint(self, phase: str, **counts: object) -> None:
        self._phase = phase
        if self._active_job is not None:
            self._session.refresh(self._active_job, ["status"])
            if self._active_job.status in {"cancel_requested", "cancelled"}:
                raise JobCancelledError("News job was cancelled")
            self._active_job.result = {
                **(self._active_job.result or {}),
                **counts,
                "stage": phase,
                "model_calls": self._model_calls,
                "analysis_failures": self._analysis_failures,
                "heartbeat_at": datetime.now(UTC).isoformat(),
            }
            self._session.commit()

    def _before_model_request(self) -> None:
        if self._active_job is None:
            return
        if (
            self._model_calls >= self._settings.news_prepare_max_calls
            or time.monotonic() >= self._prepare_deadline
        ):
            raise NewsBudgetExhaustedError("News preparation model budget exhausted")
        self._model_calls += 1
        self._checkpoint(self._phase)

    def _ensure_feishu(self) -> FeishuService:
        if self._feishu is None:
            self._feishu = FeishuService(self._settings)
        return self._feishu

    def ingest(
        self,
        *,
        open_id: str | None = None,
        desktop_delivery: bool = False,
        only_feeds: set[int] | None = None,
        force: bool = False,
    ) -> dict[str, object]:
        since = datetime.now(UTC) - timedelta(days=self._settings.news_lookback_days)
        query = select(NewsFeed).where(NewsFeed.enabled.is_(True))
        if open_id is not None:
            from app.services.news_feeds import effective_feed_ids_for_open_id

            visible = effective_feed_ids_for_open_id(self._session, open_id)
            query = query.where(NewsFeed.id.in_(visible))
        if only_feeds is not None:
            query = query.where(NewsFeed.id.in_(only_feeds))
        feeds = list(self._session.scalars(query))
        fetched = 0
        stored = 0
        skipped_old = 0
        backoff_feeds = 0
        failed: list[str] = []
        feed_results: list[dict[str, object]] = []
        now = datetime.now(UTC)
        for feed in feeds:
            if feed.source_kind == "lab_material":
                continue
            stats: dict[str, object] = {
                "feed_id": feed.id,
                "name": feed.name,
                "status": "deferred",
                "fetched": 0,
                "stored": 0,
                "skipped_old": 0,
                "last_success_at": feed.last_success_at.isoformat()
                if feed.last_success_at
                else None,
            }
            feed_results.append(stats)
            aihot = is_aihot_feed_url(feed.url)
            if (
                feed.next_fetch_at is not None
                and feed.next_fetch_at > now
                and (aihot or not force)
            ):
                if int(feed.fetch_failures or 0) > 0:
                    stats["status"] = "backoff"
                    backoff_feeds += 1
                continue
            interval = timedelta(
                minutes=self._settings.aihot_rss_min_interval_minutes
                if aihot else 30 if desktop_delivery else 0
            )
            try:
                result = self._rss.fetch_feed_result(feed.url, etag=feed.etag)
            except Exception as exc:
                feed.last_error = str(exc)[:4000]
                feed.last_fetched_at = now
                feed.fetch_failures = int(feed.fetch_failures or 0) + 1
                if aihot or desktop_delivery:
                    feed.next_fetch_at = next_backoff(
                        feed.fetch_failures, now, getattr(exc, "retry_after", None)
                    )
                failed.append(feed.name)
                from app.services.hot_projection import collection_error_code

                stats.update(status="failed", error_code=collection_error_code(feed.last_error))
                logger.warning("news feed failed name=%s url=%s error=%s", feed.name, feed.url, exc)
                continue
            feed.last_fetched_at = now
            feed.last_error = None
            feed.etag = result.etag
            feed.last_success_at = result.checked_at
            feed.fetch_failures = 0
            if aihot or desktop_delivery:
                feed.next_fetch_at = now + interval
            fetched += 0 if result.not_modified else len(result.entries)
            stats.update(
                status="not_modified" if result.not_modified else "fetched",
                fetched=0 if result.not_modified else len(result.entries),
                last_success_at=result.checked_at.isoformat(),
            )
            stored_before, old_before = stored, skipped_old
            for entry in result.entries:
                if entry.published_at < since:
                    skipped_old += 1
                    continue
                if self._upsert_item(
                    feed,
                    entry,
                    content_fetched_at=getattr(result, "content_fetched_at", None)
                    or result.checked_at,
                ):
                    stored += 1
            if desktop_delivery and feed.desktop_baseline_at is None:
                feed.desktop_baseline_at = datetime.now(UTC)
            stats.update(stored=stored - stored_before, skipped_old=skipped_old - old_before)
        self._session.commit()
        return {
            "feeds": len(feeds),
            "fetched": fetched,
            "stored": stored,
            "skipped_old": skipped_old,
            "failed": failed,
            "backoff_feeds": backoff_feeds,
            "feed_results": feed_results,
        }

    def _upsert_item(
        self, feed: NewsFeed, entry: ParsedNewsEntry, *, content_fetched_at: datetime | None = None
    ) -> bool:
        from app.services.source_notices import apply_ingested_notice

        existing = self._session.scalar(
            select(NewsItem).where(
                NewsItem.feed_id == feed.id,
                NewsItem.external_id == entry.external_id,
            )
        )
        digest = content_hash(entry.title, entry.summary, entry.url, entry.original_url)
        if existing is not None:
            existing.desktop_key = desktop_news_key(entry.original_url or entry.url, existing.id)
            if existing.content_hash != digest:
                existing.title = entry.title
                existing.summary = entry.summary
                existing.original_url = entry.original_url
                existing.url = entry.url
                existing.content_hash = digest
                existing.summary_zh = ""
                existing.hot_processed_hash = None
                existing.raw = dict(entry.raw)
                self._session.execute(
                    delete(NewsMatch).where(NewsMatch.news_item_id == existing.id)
                )
            elif (existing.raw or {}).get("category_labels") != entry.raw.get("category_labels"):
                existing.raw = {
                    **(existing.raw or {}),
                    "category_labels": entry.raw.get("category_labels", []),
                }
            apply_ingested_notice(self._session, existing, content_fetched_at)
            return False
        try:
            with self._session.begin_nested():
                item = NewsItem(
                    feed_id=feed.id,
                    external_id=entry.external_id,
                    title=entry.title,
                    summary=entry.summary,
                    url=entry.url,
                    author=entry.author,
                    published_at=entry.published_at,
                    raw=dict(entry.raw),
                    original_url=entry.original_url,
                    content_hash=digest,
                )
                self._session.add(item)
                self._session.flush()
                item.desktop_key = desktop_news_key(entry.original_url or entry.url, item.id)
                apply_ingested_notice(self._session, item, content_fetched_at)
        except IntegrityError:
            return False
        return True

    def prepare(
        self, job: JobRun, *, include_previous_day: bool = False,
        only_items: list[int] | None = None,
    ) -> dict[str, object]:
        self._active_job = job
        self._model_calls = 0
        self._analysis_failures = 0
        self._prepare_deadline = time.monotonic() + self._settings.news_prepare_timeout_seconds
        mark_job_running(job)
        self._session.commit()
        chat = self._session.scalar(select(FeishuChat).where(FeishuChat.chat_id == job.chat_id))
        if chat is None:
            raise ValueError(f"Chat {job.chat_id} does not exist")
        if self._settings.single_user_mode != (chat.chat_id == LOCAL_CHAT):
            raise ValueError("News digest target is outside the configured delivery scope")
        content_date = job.digest_date or news_content_date(
            datetime.now(ZoneInfo(chat.timezone)).date()
        )
        job.digest_date = content_date
        start, end = content_day_bounds(content_date, chat.timezone)
        if include_previous_day:
            start, _ = content_day_bounds(content_date - timedelta(days=1), chat.timezone)
        query = (
            select(NewsItem, NewsFeed)
            .join(NewsFeed, NewsFeed.id == NewsItem.feed_id)
            .where(
                NewsFeed.enabled.is_(True),
                or_(
                    (NewsItem.published_at >= start) & (NewsItem.published_at < end),
                    (NewsFeed.source_kind == "lab_material")
                    & (NewsItem.published_at <= datetime.now(UTC)),
                ),
            )
            .order_by(NewsItem.published_at.desc())
        )
        if only_items is not None:
            query = query.where(NewsItem.id.in_(only_items))
        fetched = self._session.execute(query)
        all_day_rows: list[tuple[NewsItem, NewsFeed]] = [(item, feed) for item, feed in fetched]
        self._checkpoint("collecting", candidates=len(all_day_rows))
        profiles = profiles_for_chat(self._session, chat.chat_id)
        local = is_local_delivery(self._settings, chat.chat_id)
        if local:
            profiles = [profile for profile in profiles if profile.open_id == LOCAL_SCHOLAR]
        mode = PUSH_MODE_DIRECT if local else news_push_mode(chat)
        if mode == PUSH_MODE_DIRECT:
            chat_payload, prepared, prefiltered, candidates = self._prepare_direct(
                all_day_rows,
                profiles,
                content_date=content_date,
                chat_id=chat.chat_id,
            )
        else:
            group_ids = group_feed_ids(self._session, chat.chat_id)
            group_rows = [
                (item, feed)
                for item, feed in all_day_rows
                if is_official_feed(feed) or feed.id in group_ids
            ]
            candidate_rows = self._group_rows(self._prefilter(group_rows, profiles))
            scored = self._score_items(candidate_rows, profiles)
            selected = self._select_group(scored)
            candidates = len(group_rows)
            prefiltered = len(candidate_rows)
            prepared = len(selected)
            chat_payload = {
                "mode": mode,
                "news_item_ids": [item.news_item_id for item in selected],
                "members": {},
                "content_date": content_date.isoformat(),
                "candidates": candidates,
                "prefiltered": prefiltered,
                "presentations": self._presentations(selected),
            }
        result: dict[str, object] = {
            "chats": {chat.chat_id: chat_payload},
            "candidates": candidates,
            "prefiltered": prefiltered,
            "prepared": prepared,
            "qualified_pairs": prepared,
            "model_calls": self._model_calls,
            "analysis_failures": self._analysis_failures,
            "stage": "prepared",
            "empty_reason": (
                "no_content"
                if not all_day_rows
                else "model_failed"
                if not prepared and self._analysis_failures
                else "filtered"
                if not prepared
                else None
            ),
        }
        job.result = {**job.result, **result}
        self._session.commit()
        return result

    def _prepare_direct(
        self,
        all_day_rows: list[tuple[NewsItem, NewsFeed]],
        profiles: list[MemberProfile],
        *,
        content_date: date,
        chat_id: str | None = None,
    ) -> tuple[dict[str, object], int, int, int]:
        official_feeds = load_official_feeds(self._session, enabled_only=True)
        group_ids = group_feed_ids(self._session, chat_id) if chat_id else set()
        prefs_by_open_id = load_prefs_for_open_ids(
            self._session, [profile.open_id for profile in profiles]
        )
        union_rows: dict[int, tuple[NewsItem, NewsFeed]] = {}
        allowed_ids: dict[str, set[int]] = {}
        for profile in profiles:
            feed_ids = (
                effective_feed_ids(
                    official_feeds=official_feeds,
                    prefs=prefs_by_open_id.get(profile.open_id, []),
                )
                | group_ids
            )
            member_rows = [(item, feed) for item, feed in all_day_rows if item.feed_id in feed_ids]
            kept = self._prefilter(member_rows, [profile])
            allowed_ids[profile.open_id] = {item.id for item, _feed in kept}
            for item, feed in kept:
                union_rows[item.id] = (item, feed)
        # Extract facts once for the shared candidate pool. Project each cluster
        # back into the member's visible scope before choosing a representative.
        self._checkpoint("grouping", prefiltered=len(union_rows))
        grouped = self._group_rows(list(union_rows.values())[: self._settings.news_llm_cap])
        clusters = [[(item, feed), *self._alternates.get(item.id, [])] for item, feed in grouped]
        selected_rows: dict[int, tuple[NewsItem, NewsFeed]] = {}
        for profile in profiles:
            visible = allowed_ids[profile.open_id]
            representatives: set[int] = set()
            for cluster in clusters:
                permitted = [row for row in cluster if row[0].id in visible]
                if permitted:
                    item, feed = permitted[0]
                    representatives.add(item.id)
                    selected_rows[item.id] = (item, feed)
                    self._alternates[item.id] = [row for row in cluster if row[0].id != item.id]
            allowed_ids[profile.open_id] = representatives
        union_rows = selected_rows
        self._checkpoint("matching", deduped=len(union_rows))
        scored = self._score_items(list(union_rows.values()), profiles)
        members_payload: dict[str, dict[str, object]] = {}
        prepared = 0
        union_ids: list[int] = []
        seen: set[int] = set()
        for profile in profiles:
            selected = self._select_for_member(
                scored, profile.open_id, allowed_ids.get(profile.open_id, set())
            )
            ids = [item.news_item_id for item in selected]
            # Recompute visible alternates: the same representative can serve different scopes.
            visible_feeds = (
                effective_feed_ids(
                    official_feeds=official_feeds, prefs=prefs_by_open_id.get(profile.open_id, [])
                )
                | group_ids
            )
            visible_selected = [
                replace(
                    item,
                    alternate_item_ids=tuple(
                        other.id
                        for other, feed in all_day_rows
                        if other.event_fact_id
                        and other.event_fact_id == item.fact_id
                        and other.id != item.news_item_id
                        and feed.id in visible_feeds
                        and not (other.raw or {}).get("withdrawn")
                    ),
                )
                for item in selected
            ]
            members_payload[profile.open_id] = {
                "news_item_ids": ids,
                "presentations": self._presentations(visible_selected),
            }
            prepared += len(ids)
            for news_id in ids:
                if news_id not in seen:
                    seen.add(news_id)
                    union_ids.append(news_id)
        chat_payload = {
            "mode": PUSH_MODE_DIRECT,
            "news_item_ids": union_ids,
            "members": members_payload,
            "content_date": content_date.isoformat(),
            "candidates": len(all_day_rows),
            "prefiltered": len(union_rows),
        }
        return chat_payload, prepared, len(union_rows), len(all_day_rows)

    def _group_rows(self, rows: list[tuple[NewsItem, NewsFeed]]) -> list[tuple[NewsItem, NewsFeed]]:
        managed = [row for row in rows if row[1].source_kind == "lab_material"]
        if managed:
            public = [row for row in rows if row[1].source_kind != "lab_material"]
            return [*self._group_rows(public), *managed]
        from app.core.redis import get_redis
        from app.services.content_events import ContentRecord, group_with_llm, persist_fact_groups

        if not rows:
            return []
        records = [
            ContentRecord(
                key=str(item.id),
                title=item.title,
                summary=item.summary,
                url=item.url,
                original_url=item.original_url,
                published_at=item.published_at,
                content_updated_at=_parse_dt(str((item.raw or {}).get("fetched_at") or ""))
                or item.created_at,
                provider_item_id=str((item.raw or {}).get("provider_item_id") or "") or None,
                story_id=str((item.raw or {}).get("provider_story_id") or "") or None,
            )
            for item, _ in rows
        ]
        self._session.commit()
        groups = group_with_llm(records, self._ensure_llm(), self._settings, cache=get_redis())
        assigned = persist_fact_groups(self._session, records, groups)
        by_id = {str(item.id): (item, feed) for item, feed in rows}
        result = []
        for group in groups:
            item, feed = by_id[group.representative_key]
            for key in group.member_keys:
                by_id[key][0].event_fact_id = assigned[key]
            self._alternates[item.id] = [
                by_id[key] for key in group.member_keys if key != group.representative_key
            ]
            result.append((item, feed))
        return result

    @staticmethod
    def _presentations(items: list[NewsDigestItem]) -> dict[str, dict[str, object]]:
        return {
            str(item.news_item_id): {
                "representative_id": item.news_item_id,
                "alternate_item_ids": list(item.alternate_item_ids),
                "fact_id": item.fact_id,
                "group_version": "content-events-v1",
                "qualifications": {
                    member.open_id: {
                        "score": member.combined_evidence.get(
                            "effective_raw_score", raw_score(member.combined_evidence, member.score)
                        ),
                        "ranking_score": member.combined_evidence.get(
                            "effective_rank_score", member.score
                        ),
                        "reason": member.reason,
                        "context_hash": member.combined_evidence.get("context_hash"),
                        "content_hash": cast(
                            dict[str, Any], member.combined_evidence.get("relevance_check") or {}
                        ).get("content_hash"),
                    }
                    for member in item.members
                },
            }
            for item in items
        }

    def _prefilter(
        self,
        rows: list[tuple[NewsItem, NewsFeed]],
        profiles: list[MemberProfile],
    ) -> list[tuple[NewsItem, NewsFeed]]:
        per_member_negatives = [build_context_keywords(profile)[2] for profile in profiles]
        kept: list[tuple[NewsItem, NewsFeed]] = []
        for item, feed in rows:
            if (item.raw or {}).get("withdrawn") or (item.raw or {}).get("correction_pending"):
                continue
            haystack = item_haystack(item.title, item.summary)
            if not profiles or any(
                keyword_prefilter_keep(haystack, [], neg, require_positive=False)
                for neg in per_member_negatives
            ):
                kept.append((item, feed))
        return kept

    def _score_items(
        self,
        rows: list[tuple[NewsItem, NewsFeed]],
        profiles: list[MemberProfile],
    ) -> list[NewsDigestItem]:
        if not rows:
            return []
        from app.services.pipeline import to_member_context

        contexts = (
            [to_member_context(profile, self._session, self._settings) for profile in profiles]
            if profiles
            else []
        )
        self._lab_members = {c.open_id for c in contexts if c.lab_directions}
        llm_rows = rows[: self._settings.news_llm_cap]
        if not contexts:
            return [
                _to_digest(item, feed, [], item.summary_zh or item.summary)
                for item, feed in llm_rows[: self._settings.news_max_items]
            ]
        scored: list[NewsDigestItem] = []
        llm = self._ensure_llm()
        follow_keys = (
            follow_keys_by_open_id(self._session, [profile.open_id for profile in profiles])
            if self._settings.member_follows_enabled
            else {}
        )
        for item, feed in llm_rows:
            members: list[RecommendedMember] = []
            summary_zh = item.summary_zh or item.summary
            from app.services.material_candidates import news_candidate_allowed

            item_contexts = [
                context
                for context in contexts
                if any(
                    profile.id == context.member_profile_id
                    and news_candidate_allowed(self._session, item, profile, self._settings)
                    for profile in profiles
                )
            ]
            if llm is not None and item_contexts:
                batch_size = self._settings.discovery_analyze_max_members
                for offset in range(0, len(item_contexts), batch_size):
                    batch = item_contexts[offset : offset + batch_size]
                    member_ids = {context.member_profile_id for context in batch}
                    batch_profiles = [profile for profile in profiles if profile.id in member_ids]
                    try:
                        analysis = llm.analyze_news(item.title, item.summary, feed.name, batch)
                        summary_zh = analysis.summary_zh
                        item.summary_zh = analysis.summary_zh
                        members.extend(
                            self._persist_matches(
                                item,
                                analysis,
                                batch_profiles,
                                contexts=batch,
                                follow_keys=follow_keys,
                            )
                        )
                    except (JobCancelledError, NewsBudgetExhaustedError):
                        raise
                    except Exception:
                        self._analysis_failures += 1
                        logger.exception("news LLM failed item=%s batch=%s", item.id, offset)
            alternate_rows = self._alternates.get(item.id, [])
            scored.append(
                replace(
                    _to_digest(item, feed, members, summary_zh),
                    alternate_count=len(alternate_rows),
                    alternate_item_ids=tuple(other.id for other, _ in alternate_rows),
                    alternate_links=tuple(
                        (source.name, other.original_url or other.url)
                        for other, source in alternate_rows
                    ),
                )
            )
        return scored

    def _select_group(self, scored: list[NewsDigestItem]) -> list[NewsDigestItem]:
        if not scored:
            return []
        scored = [
            replace(
                item,
                members=[
                    member
                    for member in item.members
                    if raw_score(member.combined_evidence, member.score)
                    >= self._settings.news_threshold
                ],
            )
            for item in scored
        ]
        scored = [item for item in scored if item.members]
        ranked = list(enumerate(scored))
        ranked.sort(
            key=lambda pair: (
                -int(any(member.joint for member in pair[1].members)),
                -max((member.score for member in pair[1].members), default=0),
                pair[0],
            )
        )
        return _collapse_same_document([item for _index, item in ranked])[
            : self._settings.news_max_items
        ]

    def _select_for_member(
        self,
        scored: list[NewsDigestItem],
        open_id: str,
        allowed_ids: set[int],
    ) -> list[NewsDigestItem]:
        picked: list[tuple[int, int, NewsDigestItem]] = []
        for index, item in enumerate(scored):
            if item.news_item_id not in allowed_ids:
                continue
            mine = [member for member in item.members if member.open_id == open_id]
            mine.sort(key=lambda member: member.score, reverse=True)
            score = mine[0].score if mine else 0
            if score <= 0:
                continue
            combined = mine[0].combined_evidence if mine else {}
            if not self._settings.lab_recommendations_enabled and combined:
                score = int(str(combined.get("personal_score") or 0))
                if score < self._settings.news_threshold:
                    continue
            if raw_score(combined, score) < self._settings.news_threshold:
                continue
            visible = [member for member in mine if member.score > 0]
            picked.append((score, index, replace(item, members=visible)))
        picked.sort(
            key=lambda pair: (-int(any(m.joint for m in pair[2].members)), -pair[0], pair[1])
        )
        ordered = [item for _score, _index, item in picked]
        return _collapse_same_document(ordered)[: self._settings.news_max_items]

    def _persist_matches(
        self,
        item: NewsItem,
        analysis: NewsAnalysis,
        profiles: list[MemberProfile],
        contexts: list[MemberContext] | None = None,
        follow_keys: dict[str, FollowKeys] | None = None,
    ) -> list[RecommendedMember]:
        by_id = {profile.id: profile for profile in profiles}
        members: list[RecommendedMember] = []
        for match in analysis.matches:
            profile = by_id.get(match.member_profile_id)
            if profile is None:
                continue
            score, reason = match.score, match.reason
            combined: dict[str, Any] = {}
            if self._settings.lab_recommendations_enabled:
                from app.services.combined_recommendations import combine
                from app.services.pipeline import to_member_context

                context = next(
                    (c for c in (contexts or []) if c.member_profile_id == profile.id), None
                )
                context = context or to_member_context(profile, self._session, self._settings)
                from app.services.combined_recommendations import fingerprint

                self._session.refresh(profile)
                if fingerprint(context) != fingerprint(
                    to_member_context(profile, self._session, self._settings)
                ):
                    continue
                score, reason, combined = combine(
                    context,
                    match,
                    item_haystack(item.title, item.summary),
                    self._settings.news_threshold,
                    personal_score=match.personal_score
                    if match.personal_score is not None
                    else (0 if context.lab_directions else match.score),
                )
            else:
                from app.services.combined_recommendations import combine
                from app.services.pipeline import to_member_context

                context = next(
                    (c for c in (contexts or []) if c.member_profile_id == profile.id), None
                )
                context = context or to_member_context(profile, self._session, self._settings)
                score, reason, combined = combine(
                    context,
                    match,
                    item_haystack(item.title, item.summary),
                    self._settings.news_threshold,
                    personal_score=match.personal_score
                    if match.personal_score is not None
                    else match.score,
                )
            _, _, negatives = build_context_keywords(profile)
            if negative_excluded(item_haystack(item.title, item.summary), negatives):
                score, reason = 0, "命中个人排除"
                combined = {}
            elif self._settings.member_follows_enabled:
                keys = (follow_keys or {}).get(profile.open_id)
                if keys is not None:
                    score, reason, combined, _follow_hit = apply_news_follow_boost(
                        author=item.author,
                        title=item.title,
                        summary=item.summary,
                        keys=keys,
                        score=score,
                        reason=reason,
                        combined_evidence=combined,
                    )
            combined["relevance_check"] = {
                "policy": POLICY_VERSION,
                "content_hash": news_input_hash(item),
                "raw_score": raw_score(combined),
                "rank_boost": score - raw_score(combined),
            }
            row = self._session.scalar(
                select(NewsMatch).where(
                    NewsMatch.news_item_id == item.id,
                    NewsMatch.member_profile_id == profile.id,
                )
            )
            if row is None:
                row = NewsMatch(
                    news_item_id=item.id,
                    member_profile_id=profile.id,
                    score=score,
                    reason=reason,
                    matched_keywords=list(match.matched_keywords),
                )
                self._session.add(row)
            else:
                row.score = score
                row.reason = reason
                row.matched_keywords = list(match.matched_keywords)
            row.combined_evidence = combined
            members.append(
                RecommendedMember(
                    open_id=profile.open_id,
                    score=score,
                    reason=reason,
                    joint=combined.get("match_class") == "joint",
                    combined_evidence=combined,
                )
            )
        return members

    def _chat_job_payload(self, job: JobRun, chat_id: str) -> dict[str, object]:
        chats_payload = job.result.get("chats")
        if not isinstance(chats_payload, dict):
            return {}
        payload = chats_payload.get(chat_id)
        return payload if isinstance(payload, dict) else {}

    def _parse_id_list(self, raw: object) -> list[int]:
        if not isinstance(raw, list):
            return []
        ids: list[int] = []
        for value in raw:
            if isinstance(value, int) and not isinstance(value, bool):
                ids.append(value)
            elif isinstance(value, str) and value.isdigit():
                ids.append(int(value))
        return ids

    def _chat_open_ids(self, chat_id: str) -> list[str]:
        return open_ids_for_chat(self._session, chat_id)

    def _ensure_push_log(self, job: JobRun, chat_id: str, news_item_id: int) -> NewsPushLog:
        log = self._session.scalar(
            select(NewsPushLog).where(
                NewsPushLog.job_id == job.id,
                NewsPushLog.chat_id == chat_id,
                NewsPushLog.news_item_id == news_item_id,
            )
        )
        if log is None:
            log = NewsPushLog(
                chat_id=chat_id,
                news_item_id=news_item_id,
                job_id=job.id,
                status="pending",
            )
            self._session.add(log)
        return log

    def _items_from_ids(
        self,
        ids: list[int],
        chat_id: str,
        *,
        open_id: str | None = None,
        presentations: object = None,
    ) -> list[NewsDigestItem]:
        if not ids:
            return []
        fetched = self._session.execute(
            select(NewsItem, NewsFeed)
            .join(NewsFeed, NewsFeed.id == NewsItem.feed_id)
            .where(NewsItem.id.in_(ids))
        )
        by_id = {item.id: (item, feed) for item, feed in fetched}
        from app.services.news_feeds import effective_feed_ids_for_open_id

        allowed_feeds = (
            effective_feed_ids_for_open_id(self._session, open_id)
            if open_id
            else {f.id for f in load_official_feeds(self._session, enabled_only=True)}
        )
        allowed_feeds |= group_feed_ids(self._session, chat_id)
        profile_rows = profiles_for_chat(self._session, chat_id)
        profiles = {profile.id: profile for profile in profile_rows}
        feeds_for_members = load_official_feeds(self._session, enabled_only=True)
        member_prefs = load_prefs_for_open_ids(self._session, [p.open_id for p in profile_rows])
        bound_feeds = group_feed_ids(self._session, chat_id)
        items: list[NewsDigestItem] = []
        for news_id in ids:
            pair = by_id.get(news_id)
            if pair is None:
                continue
            item, feed = pair
            if (
                not feed.enabled
                or feed.id not in allowed_feeds
                or (item.raw or {}).get("withdrawn")
                or (item.raw or {}).get("correction_pending")
            ):
                continue
            matches = list(
                self._session.scalars(select(NewsMatch).where(NewsMatch.news_item_id == item.id))
            )
            stale_profiles = [
                profiles[match.member_profile_id]
                for match in matches
                if match.member_profile_id in profiles
                and (open_id is None or profiles[match.member_profile_id].open_id == open_id)
                and qualify_news(
                    self._session,
                    self._settings,
                    profiles[match.member_profile_id],
                    item,
                    match.combined_evidence or {},
                )[2]
            ]
            if stale_profiles:
                try:
                    self._score_items([(item, feed)], stale_profiles)
                    self._session.commit()
                except JobCancelledError:
                    raise
                except Exception:
                    self._session.rollback()
                    self._analysis_failures += 1
                    logger.exception("News evidence refresh deferred item=%s", item.id)
                matches = list(
                    self._session.scalars(
                        select(NewsMatch)
                        .where(NewsMatch.news_item_id == item.id)
                        .execution_options(populate_existing=True)
                    )
                )
            members = []
            for match in matches:
                profile = profiles.get(match.member_profile_id)
                if (
                    profile is None
                    or not profile.enabled
                    or match.score <= 0
                    or (open_id is not None and profile.open_id != open_id)
                ):
                    continue
                reason = match.reason
                _, _, negatives = build_context_keywords(profile)
                if negative_excluded(item_haystack(item.title, item.summary), negatives):
                    continue
                score = match.score
                recipient_feeds = (
                    effective_feed_ids(
                        official_feeds=feeds_for_members,
                        prefs=member_prefs.get(profile.open_id, []),
                    )
                    | bound_feeds
                )
                if item.feed_id not in recipient_feeds:
                    continue
                allowed, reason, needs_fresh, qualified_score = qualify_news(
                    self._session, self._settings, profile, item, match.combined_evidence or {}
                )
                if not allowed:
                    match.combined_evidence = {
                        **(match.combined_evidence or {}),
                        "delivery_check": {
                            "status": "waiting_reanalysis" if needs_fresh else "filtered",
                            "reason": reason,
                            "threshold": self._settings.news_threshold,
                            "raw_score": raw_score(match.combined_evidence or {}),
                        },
                    }
                    continue
                members.append(
                    RecommendedMember(
                        open_id=profile.open_id,
                        score=qualified_score,
                        reason=reason,
                        joint=self._settings.lab_recommendations_enabled
                        and (match.combined_evidence or {}).get("match_class") == "joint",
                        combined_evidence={
                            **(match.combined_evidence or {}),
                            "effective_raw_score": qualified_score,
                            "effective_rank_score": score,
                        },
                    )
                )
            if not members:
                continue
            presentation = (
                presentations.get(str(item.id), {}) if isinstance(presentations, dict) else {}
            )
            alternate_ids = self._parse_id_list(presentation.get("alternate_item_ids"))
            alternates = list(
                self._session.execute(
                    select(NewsItem, NewsFeed)
                    .join(NewsFeed, NewsFeed.id == NewsItem.feed_id)
                    .where(
                        NewsItem.id.in_(alternate_ids or [-1]),
                        NewsFeed.id.in_(allowed_feeds or [-1]),
                        NewsFeed.enabled.is_(True),
                    )
                )
            )
            visible_alternates = [
                (other, source)
                for other, source in alternates
                if not other.raw.get("withdrawn") and not other.raw.get("correction_pending")
            ]
            visible_alternates = self._prefilter(
                visible_alternates,
                [
                    profile
                    for profile in profiles.values()
                    if open_id is None or profile.open_id == open_id
                ],
            )
            items.append(
                replace(
                    _to_digest(item, feed, members, item.summary_zh or item.summary),
                    alternate_count=len(visible_alternates),
                    alternate_item_ids=tuple(other.id for other, _ in visible_alternates),
                    alternate_links=tuple(
                        (source.name, other.original_url or other.url)
                        for other, source in visible_alternates
                    ),
                )
            )
        return items

    def push(self, job: JobRun, *, force: bool = False) -> dict[str, object]:
        self._session.refresh(job, ["status"])
        if job.status in {"cancel_requested", "cancelled"}:
            raise JobCancelledError("News job was cancelled")
        chat_id = job.chat_id
        if not chat_id:
            raise ValueError("News digest job requires chat_id")
        chat = self._session.scalar(select(FeishuChat).where(FeishuChat.chat_id == chat_id))
        if chat is None:
            raise ValueError(f"Chat {chat_id} does not exist")
        if self._settings.single_user_mode != (chat_id == LOCAL_CHAT):
            raise ValueError("News digest target is outside the configured delivery scope")
        local = is_local_delivery(self._settings, chat_id)
        prior = job.result.get("push")
        if (
            not force
            and isinstance(prior, dict)
            and prior.get("summary_sent")
            and prior.get("status") not in {"rate_limited", "night_queued", "partial"}
        ):
            return job.result

        if not local and not force and is_night(chat):
            NightQueueService(self._session).enqueue(
                chat_id=chat_id,
                job_id=str(job.id),
                message_type="news_digest",
                payload={"job_id": str(job.id)},
            )
            self._session.commit()
            push_result = {"count": 0, "status": "night_queued", "summary_sent": False}
            merged = {**job.result, "push": push_result}
            job.result = merged
            self._session.commit()
            return merged

        if not local and not force and self._limiter is not None:
            window = min_interval_seconds(chat)
            allowed, wait = self._limiter.allow(f"chat:{chat_id}:news", window=window)
            if not allowed:
                from app.workers.tasks import retry_push

                dedupe_key = f"news_push_retry:{job.id}"
                scheduled = bool(
                    self._limiter.redis.set(dedupe_key, "1", nx=True, ex=int(wait) + 30)
                )
                if scheduled:
                    retry_push.apply_async(kwargs={"job_id": str(job.id)}, countdown=wait)
                push_result = {
                    "count": 0,
                    "status": "rate_limited",
                    "wait_seconds": wait,
                    "summary_sent": False,
                }
                merged = {**job.result, "push": push_result}
                job.result = merged
                self._session.commit()
                return merged
            delete_fn = getattr(self._limiter.redis, "delete", None)
            if callable(delete_fn):
                try:
                    delete_fn(f"news_push_retry:{job.id}")
                except Exception:
                    logger.warning("Failed to clear news_push_retry key for job %s", job.id)

        job.result = {
            **job.result,
            "stage": "delivering",
            "heartbeat_at": datetime.now(UTC).isoformat(),
        }
        self._session.commit()
        payload = self._chat_job_payload(job, chat_id)
        mode = str(payload.get("mode") or news_push_mode(chat))
        if local or mode == PUSH_MODE_DIRECT:
            return self._push_direct(job, chat, payload)

        items = self._items_from_ids(
            self._parse_id_list(payload.get("news_item_ids")),
            chat_id,
            presentations=payload.get("presentations"),
        )
        if not items:
            push_result = {"count": 0, "reason": "empty", "summary_sent": False}
            merged = {**job.result, "push": push_result}
            mark_job_completed(job, merged)
            self._session.commit()
            return merged
        return self._push_group(job, chat, items)

    def _push_group(
        self,
        job: JobRun,
        chat: FeishuChat,
        items: list[NewsDigestItem],
        *,
        recipients: list[str] | None = None,
    ) -> dict[str, object]:
        chat_id = chat.chat_id
        content_date = job.digest_date or news_content_date(
            datetime.now(ZoneInfo(chat.timezone)).date()
        )
        recipient_ids = recipients if recipients is not None else self._chat_open_ids(chat_id)
        logs = [self._ensure_push_log(job, chat_id, item.news_item_id) for item in items]
        for log, item in zip(logs, items, strict=True):
            log.presentation = self._presentations([item])[str(item.news_item_id)]
        self._session.commit()
        try:
            request_id = str(uuid5(NAMESPACE_URL, f"news:group:{job.id}:{chat_id}"))
            message_id = self._ensure_feishu().send_card(
                chat_id,
                build_news_digest_card(
                    items,
                    content_date=content_date,
                    mention_threshold=self._settings.news_mention_threshold,
                ),
                request_id=request_id,
            )
        except Exception as exc:
            self._session.rollback()
            for log in logs:
                refreshed = self._session.get(NewsPushLog, log.id)
                if refreshed is not None:
                    refreshed.status = "failed"
                    refreshed.error = str(exc)[:4000]
            self._session.commit()
            raise
        now = datetime.now(UTC)
        for log in logs:
            log.status = "success"
            log.message_id = message_id
            log.pushed_at = now
            existing = list(log.pushed_to_open_ids or [])
            log.pushed_to_open_ids = list(dict.fromkeys([*existing, *recipient_ids]))
            log.error = None
        push_result = {
            "count": len(items),
            "status": "sent",
            "message_id": message_id or "",
            "summary_sent": True,
        }
        merged = {**job.result, "push": push_result}
        mark_job_completed(job, merged)
        self._session.commit()
        return merged

    def _push_direct(
        self,
        job: JobRun,
        chat: FeishuChat,
        payload: dict[str, object],
    ) -> dict[str, object]:
        chat_id = chat.chat_id
        members_raw = payload.get("members")
        members_payload = members_raw if isinstance(members_raw, dict) else {}
        content_date = job.digest_date or news_content_date(
            datetime.now(ZoneInfo(chat.timezone)).date()
        )
        local = is_local_delivery(self._settings, chat_id)
        feishu = None if local else self._ensure_feishu()
        delivered: dict[int, set[str]] = {}
        message_ids: list[str] = []
        dm_ok: list[str] = []
        dm_failed: list[str] = []
        last_error: Exception | None = None

        for open_id, member_data in members_payload.items():
            if not isinstance(open_id, str) or not isinstance(member_data, dict):
                continue
            if local and open_id != LOCAL_SCHOLAR:
                continue
            ids = self._parse_id_list(member_data.get("news_item_ids"))
            items = self._items_from_ids(
                ids, chat_id, open_id=open_id, presentations=member_data.get("presentations")
            )
            sent_ids = set(
                self._session.scalars(
                    select(NewsPushLog.news_item_id).where(
                        NewsPushLog.chat_id == chat_id,
                        NewsPushLog.news_item_id.in_(ids),
                        NewsPushLog.pushed_to_open_ids.contains([open_id]),
                    )
                )
            )
            items = [item for item in items if item.news_item_id not in sent_ids]
            if not items:
                continue
            for item in items:
                log = self._ensure_push_log(job, chat_id, item.news_item_id)
                presentation = dict(log.presentation or {})
                raw_recipients = presentation.get("recipients")
                recipients = dict(raw_recipients) if isinstance(raw_recipients, dict) else {}
                recipients[open_id] = self._presentations([item])[str(item.news_item_id)]
                log.presentation = {**presentation, "recipients": recipients}
            self._session.commit()
            try:
                message_id = None
                if feishu is not None:
                    request_id = str(uuid5(NAMESPACE_URL, f"news:dm:{job.id}:{chat_id}:{open_id}"))
                    message_id = feishu.send_card_to_user(
                        open_id,
                        build_news_digest_card(
                            items,
                            content_date=content_date,
                            mention_threshold=self._settings.news_mention_threshold,
                            personal=True,
                        ),
                        request_id=request_id,
                    )
            except Exception as exc:
                logger.warning("news DM failed chat=%s member=%s: %s", chat_id, open_id, exc)
                last_error = exc
                dm_failed.append(open_id)
                for item in items:
                    if delivered.get(item.news_item_id):
                        continue
                    log = self._ensure_push_log(job, chat_id, item.news_item_id)
                    log.status = "failed"
                    log.error = str(exc)[:4000]
                self._session.commit()
                continue
            dm_ok.append(open_id)
            if message_id:
                message_ids.append(message_id)
            now = datetime.now(UTC)
            for item in items:
                delivered.setdefault(item.news_item_id, set()).add(open_id)
                log = self._ensure_push_log(job, chat_id, item.news_item_id)
                log.status = "success"
                log.message_id = message_id
                log.pushed_at = now
                log.error = None
                existing = list(log.pushed_to_open_ids or [])
                log.pushed_to_open_ids = list(dict.fromkeys([*existing, open_id]))
            self._session.commit()

        if not delivered and not dm_ok:
            if last_error is not None:
                raise last_error
            push_result = {"count": 0, "reason": "empty", "summary_sent": False}
            merged = {**job.result, "push": push_result}
            mark_job_completed(job, merged)
            self._session.commit()
            return merged

        push_result = {
            "count": len(delivered),
            "sent_pairs": sum(len(recipients) for recipients in delivered.values()),
            "recipients_sent": len(dm_ok),
            "status": "published" if local else ("partial" if dm_failed else "sent"),
            "message_id": message_ids[0] if message_ids else "",
            "message_ids": message_ids,
            "dm_ok": dm_ok,
            "dm_failed": dm_failed,
            "summary_sent": True,
        }
        merged = {**job.result, "push": push_result}
        mark_job_completed(job, merged)
        self._session.commit()
        return merged

    def run(
        self, job: JobRun, *, force: bool = False, include_previous_day: bool = False
    ) -> dict[str, object]:
        prepared = self.prepare(job, include_previous_day=include_previous_day)
        prepared_count = prepared.get("prepared")
        if not isinstance(prepared_count, int) or prepared_count <= 0:
            push_result = {"count": 0, "reason": "empty", "summary_sent": False}
            merged = {**job.result, "push": push_result}
            mark_job_completed(job, merged)
            self._session.commit()
            return merged
        return self.push(job, force=force)
