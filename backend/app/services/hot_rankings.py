"""Local hot ranking. Heat is computed from visible RSS observations, not AIHOT scores."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from urllib.parse import parse_qs, urlparse

from app.services.safe_http import safe_article_url

RULE_VERSION = "radar-hot-v1-48h-24h-6h"
WINDOW_HOURS = 48
HALF_LIFE_HOURS = 24
TREND_HOURS = 6
TOP_N = 10
MIN_PUBLISHERS = 2

_EXTRACTOR: object | None = None


def _extractor() -> object:
    global _EXTRACTOR
    if _EXTRACTOR is None:
        import tldextract

        _EXTRACTOR = tldextract.TLDExtract(
            suffix_list_urls=(),
            include_psl_private_domains=True,
            cache_dir=None,
        )
    return _EXTRACTOR


def round_half_up(value: Decimal, places: int = 1) -> Decimal:
    quantum = Decimal("1").scaleb(-places)
    return value.quantize(quantum, rounding=ROUND_HALF_UP)


def heat_from_ages(age_hours: list[float]) -> Decimal:
    total = Decimal(0)
    for age in age_hours:
        if age < 0 or age >= WINDOW_HOURS:
            continue
        total += Decimal(2) ** (Decimal(str(age)) / Decimal(-HALF_LIFE_HOURS))
    return total


def heat_index(raw: Decimal) -> Decimal:
    return round_half_up(raw * Decimal(10), 1)


def trend_label(
    current: Decimal, previous: Decimal | None, *, comparable: bool
) -> tuple[str, Decimal | None]:
    if not comparable or previous is None:
        return "unknown", None
    if previous == 0:
        return "new", None
    raw_pct = (current - previous) / previous * Decimal(100)
    pct = round_half_up(raw_pct, 1)
    if raw_pct > Decimal(10):
        direction = "up"
    elif raw_pct < Decimal(-10):
        direction = "down"
    else:
        direction = "flat"
    return direction, pct


def badges_for(
    *,
    trend: str,
    trend_pct: Decimal | None,
    new_event: bool,
    rank_new: bool,
    new_publishers: int,
    publisher_count: int,
) -> list[str]:
    badges: list[str] = []
    if new_publishers >= 3 and publisher_count > 0 and new_publishers * 2 >= publisher_count:
        badges.append("快速升温")
    elif trend_pct is not None and trend_pct > Decimal(15):
        badges.append("持续升温")
    if new_event:
        badges.append("新事件")
    if rank_new:
        badges.append("新上榜")
    if trend == "new":
        badges.append("新出现")
    return badges


def resolve_publisher(url: str | None, aliases: dict[str, str]) -> str | None:
    safe = safe_article_url(url or "")
    if not safe:
        return None
    parsed = urlparse(safe)
    try:
        host = (parsed.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
    except UnicodeError:
        return None
    if not host or host == "aihot.news":
        return None
    if host == "mp.weixin.qq.com":
        biz = parse_qs(parsed.query).get("__biz", [""])[0].strip()
        return f"account:weixin:{biz}" if biz and len(biz) <= 100 else None
    if host in {"x.com", "twitter.com"}:
        parts = [part for part in parsed.path.split("/") if part]
        if (
            len(parts) == 3
            and parts[1] == "status"
            and parts[0]
            and parts[2].isdigit()
            and parts[0].lower() not in {"i", "home", "intent"}
        ):
            account = f"account:x:{parts[0].lower()}"
            return aliases.get(account) or account
        return None
    extracted = _extractor()(safe)  # type: ignore[operator]
    registered = str(
        getattr(extracted, "top_domain_under_public_suffix", None)
        or getattr(extracted, "registered_domain", "")
        or ""
    )
    if not registered:
        return None
    alias = aliases.get(host) or aliases.get(registered.lower())
    if alias:
        return alias
    return f"domain:{registered.lower()}"


@dataclass(frozen=True, slots=True)
class Observation:
    event_id: str
    publisher_key: str | None
    source_at: datetime
    canonical_key: str
    title: str
    summary: str
    category: str
    item_id: int
    fact_id: str = ""
    feed_id: int = 0
    url: str = ""
    original_url: str | None = None
    source_name: str = ""
    provider: str = ""


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def latest_publishers(observations: list[Observation], moment: datetime) -> dict[str, datetime]:
    end = _aware(moment)
    start = end - timedelta(hours=WINDOW_HOURS)
    chosen: dict[str, datetime] = {}
    earliest: dict[str, datetime] = {}
    for item in observations:
        stamp = _aware(item.source_at)
        if stamp <= end:
            earliest[item.canonical_key] = min(earliest.get(item.canonical_key, stamp), stamp)
    for item in observations:
        if not item.publisher_key:
            continue
        source_at = earliest.get(item.canonical_key, _aware(item.source_at))
        if source_at <= start or source_at > end:
            continue
        current = chosen.get(item.publisher_key)
        if current is None or source_at > current:
            chosen[item.publisher_key] = source_at
    return chosen


def compute_event_heat(observations: list[Observation], moment: datetime) -> Decimal:
    publishers = latest_publishers(observations, moment)
    ages = [
        (_aware(moment) - source_at).total_seconds() / 3600 for source_at in publishers.values()
    ]
    return heat_from_ages(ages)


def article_count(observations: list[Observation], moment: datetime) -> int:
    end = _aware(moment)
    start = end - timedelta(hours=WINDOW_HOURS)
    keys = {
        item.canonical_key
        for item in observations
        if item.canonical_key and start < _aware(item.source_at) <= end
    }
    return len(keys)


def rank_events(
    grouped: dict[str, list[Observation]],
    moment: datetime,
    *,
    previous: dict[str, Decimal] | None = None,
    previous_ranks: dict[str, int] | None = None,
    comparable: bool = True,
    new_publisher_counts: dict[str, int] | None = None,
    limit: int = TOP_N,
) -> list[dict[str, object]]:
    scored: list[tuple[Decimal, datetime, str, int]] = []
    for event_id, observations in grouped.items():
        eligible = [item for item in observations if len(item.summary.strip()) >= 20 and item.title]
        publishers = latest_publishers(eligible, moment)
        if len(publishers) < MIN_PUBLISHERS:
            continue
        raw = compute_event_heat(eligible, moment)
        latest = max(publishers.values())
        scored.append((raw, latest, event_id, len(publishers)))
    scored.sort(key=lambda row: (-row[0], -row[1].timestamp(), row[2]))
    rows: list[dict[str, object]] = []
    for rank, (raw, latest, event_id, sources) in enumerate(scored[:limit], start=1):
        prior = previous.get(event_id) if previous else None
        trend, pct = trend_label(
            raw, prior if comparable else None, comparable=comparable and previous is not None
        )
        rank_new = False
        if (
            comparable
            and previous_ranks is not None
            and event_id not in previous_ranks
            and rank <= TOP_N
        ):
            rank_new = True
        visible = [item for item in grouped[event_id] if _aware(item.source_at) <= _aware(moment)]
        first = min(_aware(item.source_at) for item in visible)
        new_event = first > _aware(moment) - timedelta(hours=TREND_HOURS)
        sample = max(visible, key=lambda item: _aware(item.source_at))
        rows.append(
            {
                "rank": rank,
                "event_id": event_id,
                "title": sample.title,
                "summary": sample.summary[:180],
                "category": sample.category,
                "heat_raw": str(raw),
                "heat_index": str(heat_index(raw)),
                "source_count": sources,
                "report_count": article_count(grouped[event_id], moment),
                "latest_at": latest.isoformat(),
                "first_report_at": first.isoformat(),
                "trend": trend,
                "trend_pct": None if pct is None else str(pct),
                "badges": badges_for(
                    trend=trend,
                    trend_pct=pct,
                    new_event=new_event,
                    rank_new=rank_new,
                    new_publishers=(new_publisher_counts or {}).get(event_id, 0),
                    publisher_count=sources,
                ),
                "rank_new": rank_new,
                "representative_item_id": sample.item_id,
            }
        )
    return rows


def scope_hash(feed_ids: list[int], category: str, query: str) -> str:
    payload = {"category": category, "feed_ids": sorted(feed_ids), "q": query}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def rule_fingerprint(aliases: dict[str, str]) -> str:
    payload = {"aliases": aliases, "rule": RULE_VERSION}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def build_hourly_series(
    observations: list[Observation],
    moment: datetime,
    *,
    points: int = 25,
    complete_hours: set[datetime] | None = None,
) -> list[dict[str, object]]:
    end = _aware(moment).replace(minute=0, second=0, microsecond=0)
    series: list[dict[str, object]] = []
    for offset in range(points - 1, -1, -1):
        hour = end - timedelta(hours=offset)
        raw = compute_event_heat(observations, hour)
        publishers = latest_publishers(observations, hour)
        complete = complete_hours is not None and hour in complete_hours
        series.append(
            {
                "hour_at": hour.isoformat(),
                "heat_raw": str(raw) if complete else None,
                "heat_index": str(heat_index(raw)) if complete else None,
                "source_count": len(publishers),
                "complete": complete,
            }
        )
    return series


def prepare_observations(session: object, settings: object, now: datetime | None = None) -> int:
    from typing import cast

    from sqlalchemy.orm import Session

    from app.core.config import Settings
    from app.services.hot_projection import prepare_observations as prepare

    return prepare(cast(Session, session), cast(Settings, settings), now)
