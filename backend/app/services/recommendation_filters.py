"""Shared filters for the recommendation list and its bulk actions.

The desktop feed, the delivery history and "mark all as read" must agree on
which recommendations a filter selects. Keeping the conditions in one place
prevents a bulk action from touching papers the user cannot see.
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo

from sqlalchemy import Boolean, ColumnElement, and_, case, func, or_, select
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import InstrumentedAttribute, Session, aliased
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.functions import FunctionElement

from app.db.models import MemberFeedback, MemberRecommendation, Paper, PaperSummary
from app.db.models_zotero import ZoteroExport

ReadState = Literal["all", "unread", "read"]
TierFilter = Literal["all", "must_read", "visual", "downgraded"]
TIER_FILTERS: tuple[TierFilter, ...] = ("must_read", "visual", "downgraded")
CollectionFilter = Literal["all", "interested", "archived"]
COLLECTION_FILTERS: tuple[CollectionFilter, ...] = ("interested", "archived")


class FilterError(ValueError):
    """A filter combination that can never match and indicates a client bug."""


class _has_visual_evidence(FunctionElement[bool]):  # noqa: N801 - SQL construct
    """True when the decision snapshot recorded a PDF figure check or a paged quote."""

    type = Boolean()
    inherit_cache = True
    name = "has_visual_evidence"


@compiles(_has_visual_evidence, "postgresql")
def _visual_pg(element: _has_visual_evidence, compiler: SQLCompiler, **kw: Any) -> str:
    column = compiler.process(next(iter(element.clauses)), **kw)
    return (
        f"(jsonb_path_exists({column},"
        " '$.decision_snapshot.visual_review[*] ? "
        '(@.outcome == "confirmed" || (!exists(@.outcome) '
        '&& (!exists(@.action) || @.action != "stop")))\')'
        f" OR jsonb_path_exists({column},"
        " '$.decision_snapshot.decision.evidence[*] ? (@.page != null)'))"
    )


@compiles(_has_visual_evidence)
def _visual_generic(element: _has_visual_evidence, compiler: SQLCompiler, **kw: Any) -> str:
    # SQLite JSON1 fallback used by the in-memory regression suites.
    column = compiler.process(next(iter(element.clauses)), **kw)
    return (
        f"(EXISTS (SELECT 1 FROM json_each({column},"
        " '$.decision_snapshot.visual_review')"
        " WHERE json_extract(value, '$.outcome') = 'confirmed'"
        " OR (json_extract(value, '$.outcome') IS NULL"
        " AND coalesce(json_extract(value, '$.action'), '') != 'stop'))"
        f" OR EXISTS (SELECT 1 FROM json_each({column},"
        " '$.decision_snapshot.decision.evidence')"
        " WHERE json_type(value, '$.page') IS NOT NULL"
        " AND json_type(value, '$.page') != 'null'))"
    )


def escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def delivery_date_expr(desktop: bool) -> ColumnElement[datetime] | InstrumentedAttribute[datetime]:
    if desktop:
        return func.coalesce(MemberRecommendation.pushed_at, MemberRecommendation.recommended_at)
    return MemberRecommendation.recommended_at


def tier_condition(tier: TierFilter) -> ColumnElement[bool] | None:
    evidence = MemberRecommendation.combined_evidence
    if tier == "must_read":
        tier_value = evidence[("decision_snapshot", "decision", "tier")].as_string()
        return cast(ColumnElement[bool], tier_value == "must_read")
    if tier == "downgraded":
        reason = evidence[("decision_snapshot", "downgrade_reason")].as_string()
        return and_(reason.is_not(None), func.length(func.trim(reason)) > 0)
    if tier == "visual":
        return _has_visual_evidence(evidence)
    return None


def keyword_condition(q: str | None) -> ColumnElement[bool] | None:
    needle_text = (q or "").strip()
    if not needle_text:
        return None
    needle = f"%{escape_like(needle_text)}%"
    # An alias keeps the subquery independent of the list query's own summary join.
    summary = aliased(PaperSummary)
    summary_hit = (
        select(summary.id)
        .where(
            summary.paper_id == Paper.id,
            summary.summary_zh.ilike(needle, escape="\\"),
        )
        .exists()
    )
    return or_(
        Paper.title.ilike(needle, escape="\\"),
        Paper.abstract.ilike(needle, escape="\\"),
        summary_hit,
    )


def recommendation_conditions(
    *,
    desktop: bool,
    timezone: str,
    q: str | None = None,
    recent_days: int | None = None,
    exclude_recent_days: int | None = None,
    read_state: ReadState = "all",
    direction_id: int | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    focused: bool = False,
) -> list[ColumnElement[bool]]:
    """Conditions shared by every view of the recommendation list.

    The caller must join ``Paper`` when ``q`` is set. Tier is applied separately
    so callers can count each tier under the same base filters.
    """
    if date_from and date_to and date_from > date_to:
        raise FilterError("开始日期不能晚于结束日期")
    conditions: list[ColumnElement[bool]] = []
    delivery_date = delivery_date_expr(desktop)
    if desktop and recent_days is not None and not focused:
        from app.services.desktop_reading import recent_paper_cutoff

        conditions.append(delivery_date >= recent_paper_cutoff(recent_days, timezone))
    if desktop and exclude_recent_days is not None and not focused:
        # Delivery history lists what the home feed no longer shows, so the two never overlap.
        from app.services.desktop_reading import recent_paper_cutoff

        conditions.append(delivery_date < recent_paper_cutoff(exclude_recent_days, timezone))
    if desktop and read_state != "all" and not focused:
        from app.services.desktop_reading import paper_is_read_expr

        is_read = paper_is_read_expr(MemberRecommendation.id)
        conditions.append(is_read if read_state == "read" else ~is_read)
    if desktop and direction_id is not None:
        conditions.append(
            MemberRecommendation.direction_evidence.contains([{"direction_id": direction_id}])
        )
    if date_from:
        conditions.append(delivery_date >= date_from)
    if date_to:
        conditions.append(delivery_date <= date_to)
    keyword = keyword_condition(q)
    if keyword is not None:
        conditions.append(keyword)
    return conditions


def tier_facet_columns() -> list[ColumnElement[int]]:
    """Aggregate columns: total, then one count per entry in ``TIER_FILTERS``."""
    columns: list[ColumnElement[int]] = [func.count()]
    for tier in TIER_FILTERS:
        condition = tier_condition(tier)
        assert condition is not None
        columns.append(func.coalesce(func.sum(case((condition, 1), else_=0)), 0))
    return columns


def collection_condition(collection: CollectionFilter) -> ColumnElement[bool] | None:
    """SQL predicate for the user-facing collection tabs (interested / archived)."""
    if collection == "interested":
        mf = aliased(MemberFeedback)
        newer_dismiss = aliased(MemberFeedback)
        return (
            select(mf.id)
            .where(
                mf.member_profile_id == MemberRecommendation.member_profile_id,
                mf.paper_id == MemberRecommendation.paper_id,
                mf.action == "interested",
                ~select(newer_dismiss.id)
                .where(
                    newer_dismiss.member_profile_id == mf.member_profile_id,
                    newer_dismiss.paper_id == mf.paper_id,
                    newer_dismiss.action == "not_relevant",
                    or_(
                        newer_dismiss.created_at > mf.created_at,
                        and_(
                            newer_dismiss.created_at == mf.created_at,
                            newer_dismiss.id > mf.id,
                        ),
                    ),
                )
                .exists(),
            )
            .exists()
        )
    if collection == "archived":
        ze = aliased(ZoteroExport)
        return (
            select(ze.id)
            .where(
                ze.member_profile_id == MemberRecommendation.member_profile_id,
                ze.paper_id == MemberRecommendation.paper_id,
                ze.status.in_(("succeeded", "partial")),
                ze.item_key.is_not(None),
                func.length(func.trim(ze.item_key)) > 0,
            )
            .exists()
        )
    return None


def collection_facet_columns() -> list[ColumnElement[int]]:
    """Aggregate columns: total, then one count per entry in ``COLLECTION_FILTERS``."""
    columns: list[ColumnElement[int]] = [func.count()]
    for collection in COLLECTION_FILTERS:
        condition = collection_condition(collection)
        assert condition is not None
        columns.append(func.coalesce(func.sum(case((condition, 1), else_=0)), 0))
    return columns


def resolve_recent_window(
    session: Session,
    *,
    desktop: bool,
    timezone: str,
    recent_days: int | None,
    fallback_latest: bool,
    scope_conditions: list[ColumnElement[bool]],
    now: datetime | None = None,
) -> tuple[datetime | None, datetime | None, bool, str | None]:
    """Resolve the active time window for Today's Feed with single-day fallback.

    Returns ``(window_start, window_end, used_fallback, window_date_iso)`` in UTC.
    When ``fallback_latest`` is true and the primary window has zero recommendations,
    falls back to the local calendar day of the most recent recommendation.
    """
    if not desktop or recent_days is None:
        return None, None, False, None
    from app.services.desktop_reading import recent_paper_cutoff

    zone = ZoneInfo(timezone)
    cutoff = (
        recent_paper_cutoff(recent_days, timezone)
        if now is None
        else recent_paper_cutoff(recent_days, timezone, now=now)
    )
    cutoff_utc = cutoff.astimezone(UTC) if cutoff.tzinfo is not None else cutoff.replace(tzinfo=UTC)
    if not fallback_latest:
        return cutoff_utc, None, False, cutoff.astimezone(zone).date().isoformat()

    delivery_date = delivery_date_expr(desktop)
    has_recent = (
        session.scalar(
            select(MemberRecommendation.id)
            .where(*scope_conditions, delivery_date >= cutoff_utc)
            .limit(1)
        )
        is not None
    )
    if has_recent:
        return cutoff_utc, None, False, cutoff.astimezone(zone).date().isoformat()

    latest_dt = session.scalar(
        select(func.max(delivery_date)).where(*scope_conditions)
    )
    if latest_dt is None:
        return cutoff_utc, None, False, None
    if latest_dt.tzinfo is None:
        latest_dt = latest_dt.replace(tzinfo=UTC)
    local_day = latest_dt.astimezone(zone).date()
    day_start = datetime.combine(local_day, time.min, zone).astimezone(UTC)
    day_end = datetime.combine(local_day + timedelta(days=1), time.min, zone).astimezone(UTC)
    return day_start, day_end, True, local_day.isoformat()
