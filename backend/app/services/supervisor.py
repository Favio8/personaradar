"""Supervisor board aggregations (per chat or multi-chat fleet, sync)."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import Row, func, select, text
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import (
    DigestMetrics,
    FeishuChat,
    MemberChatSubscription,
    MemberFeedback,
    MemberProfile,
    MemberRecommendation,
    Paper,
    PaperComment,
    PaperMatch,
    SupervisorWeeklyReport,
)
from app.services.member_names import resolve_member_names

logger = logging.getLogger(__name__)

COVERAGE_LOOKBACK_DAYS = 30
WEEK_LOOKBACK_DAYS = 7
ALL_SCOPE = "all"
CHAT_SCOPE = "chat"
MAX_WEEKLY_COMMENTS = 15
COMMENT_CONTENT_LIMIT = 80


def normalize_chat_ids(chat_id: str | Sequence[str]) -> list[str]:
    if isinstance(chat_id, str):
        return [chat_id] if chat_id else []
    return [str(item) for item in chat_id if item]


class SupervisorService:
    def __init__(self, session: Session, settings: Settings | None = None) -> None:
        self.session = session
        self._settings = settings or get_settings()

    def _week_ago(self) -> datetime:
        return datetime.now(UTC) - timedelta(days=WEEK_LOOKBACK_DAYS)

    def _week_window(
        self, window: tuple[datetime, datetime] | None
    ) -> tuple[datetime, datetime]:
        if window is not None:
            return window
        return self._week_ago(), datetime.now(UTC)

    def _coverage_since(self) -> datetime:
        return datetime.now(UTC) - timedelta(days=COVERAGE_LOOKBACK_DAYS)

    def list_enabled_chat_ids(self) -> list[str]:
        return list(
            self.session.scalars(
                select(FeishuChat.chat_id)
                .where(FeishuChat.enabled.is_(True))
                .order_by(FeishuChat.id)
            )
        )

    def chat_name_map(self, chat_ids: Sequence[str]) -> dict[str, str]:
        if not chat_ids:
            return {}
        rows = self.session.execute(
            select(FeishuChat.chat_id, FeishuChat.chat_name).where(
                FeishuChat.chat_id.in_(list(chat_ids))
            )
        ).all()
        return {
            str(cid): (name or "").strip() or str(cid) for cid, name in rows
        }

    def list_chat_fleet_summary(
        self, *, enabled_only: bool = True
    ) -> list[dict[str, object]]:
        """Per-direction-group health: members, last digest, coverage."""
        query = select(FeishuChat).order_by(FeishuChat.id)
        if enabled_only:
            query = query.where(FeishuChat.enabled.is_(True))
        chats = list(self.session.scalars(query))
        if not chats:
            return []

        chat_ids = [c.chat_id for c in chats]
        member_counts = {
            str(cid): int(cnt)
            for cid, cnt in self.session.execute(
                select(
                    MemberChatSubscription.chat_id,
                    func.count(MemberChatSubscription.member_profile_id),
                )
                .join(
                    MemberProfile,
                    MemberProfile.id == MemberChatSubscription.member_profile_id,
                )
                .where(
                    MemberChatSubscription.chat_id.in_(chat_ids),
                    MemberChatSubscription.enabled.is_(True),
                    MemberProfile.enabled.is_(True),
                )
                .group_by(MemberChatSubscription.chat_id)
            ).all()
        }

        # Latest digest_metrics row per chat_id (by digest_date, then id).
        metrics_rows = list(
            self.session.scalars(
                select(DigestMetrics)
                .where(DigestMetrics.chat_id.in_(chat_ids))
                .order_by(
                    DigestMetrics.chat_id,
                    DigestMetrics.digest_date.desc(),
                    DigestMetrics.id.desc(),
                )
            )
        )
        latest_metric: dict[str, DigestMetrics] = {}
        for row in metrics_rows:
            if row.chat_id not in latest_metric:
                latest_metric[row.chat_id] = row

        items: list[dict[str, object]] = []
        for chat in chats:
            cfg_raw = chat.direction_config
            cfg: dict[str, object] = cfg_raw if isinstance(cfg_raw, dict) else {}
            metric = latest_metric.get(chat.chat_id)
            eligible = int(metric.eligible_members) if metric else 0
            covered = int(metric.covered_members) if metric else 0
            rate = round(100.0 * covered / eligible, 1) if eligible else None
            push_time = chat.push_time
            push_time_str = (
                push_time.strftime("%H:%M:%S")
                if hasattr(push_time, "strftime")
                else str(push_time)
            )
            keywords_raw = cfg.get("keywords")
            keywords = (
                [str(item) for item in keywords_raw]
                if isinstance(keywords_raw, list)
                else []
            )
            template_raw = cfg.get("template_id")
            items.append(
                {
                    "id": chat.id,
                    "chat_id": chat.chat_id,
                    "chat_name": chat.chat_name,
                    "enabled": bool(chat.enabled),
                    "template_id": str(template_raw) if template_raw else None,
                    "direction_keywords": keywords,
                    "member_count": member_counts.get(chat.chat_id, 0),
                    "push_time": push_time_str,
                    "last_digest_at": (
                        metric.created_at.isoformat()
                        if metric is not None and metric.created_at is not None
                        else None
                    ),
                    "last_digest_date": (
                        metric.digest_date.isoformat() if metric is not None else None
                    ),
                    "last_eligible_members": eligible if metric else None,
                    "last_covered_members": covered if metric else None,
                    "last_coverage_rate": rate,
                    "last_job_id": metric.job_id if metric else None,
                }
            )
        return items

    def get_overview(
        self,
        chat_id: str | Sequence[str],
        *,
        window: tuple[datetime, datetime] | None = None,
    ) -> dict[str, object]:
        chat_ids = normalize_chat_ids(chat_id)
        since, until = self._week_window(window)
        new_papers = (
            self.session.scalar(
                select(func.count(Paper.id)).where(
                    Paper.created_at >= since, Paper.created_at < until
                )
            )
            or 0
        )
        if not chat_ids:
            return {
                "new_papers": int(new_papers),
                "recommended": 0,
                "interactions": 0,
                "interaction_rate": 0.0,
                "chat_count": 0,
            }
        recommended = (
            self.session.scalar(
                select(func.count(MemberRecommendation.id)).where(
                    MemberRecommendation.chat_id.in_(chat_ids),
                    MemberRecommendation.recommended_at >= since,
                    MemberRecommendation.recommended_at < until,
                    MemberRecommendation.status == "pushed",
                )
            )
            or 0
        )
        interactions = (
            self.session.scalar(
                select(func.count(MemberFeedback.id)).where(
                    MemberFeedback.chat_id.in_(chat_ids),
                    MemberFeedback.created_at >= since,
                    MemberFeedback.created_at < until,
                )
            )
            or 0
        )
        return {
            "new_papers": int(new_papers),
            "recommended": int(recommended),
            "interactions": int(interactions),
            "interaction_rate": round(interactions / max(recommended, 1) * 100, 1),
            "chat_count": len(chat_ids),
        }

    def get_coverage_matrix(self, chat_id: str | Sequence[str]) -> dict[str, object]:
        """Member × keyword heatmap from recent matches."""
        chat_ids = normalize_chat_ids(chat_id)
        if not chat_ids:
            return {"members": [], "topics": [], "matrix": []}
        since = self._coverage_since()
        multi = len(chat_ids) > 1
        names = self.chat_name_map(chat_ids) if multi else {}

        rows = self.session.execute(
            select(
                MemberProfile.id,
                MemberChatSubscription.chat_id,
                MemberProfile.name,
                MemberProfile.open_id,
                PaperMatch.matched_keywords,
                PaperMatch.score,
            )
            .join(
                MemberChatSubscription,
                MemberChatSubscription.member_profile_id == MemberProfile.id,
            )
            .join(PaperMatch, PaperMatch.member_profile_id == MemberProfile.id)
            .where(
                MemberChatSubscription.chat_id.in_(chat_ids),
                MemberChatSubscription.enabled.is_(True),
                MemberProfile.enabled.is_(True),
                PaperMatch.created_at >= since,
            )
        ).all()

        scores: dict[str, dict[str, list[int]]] = {}
        for _pid, profile_chat_id, name, open_id, keywords, score in rows:
            base = (name or "").strip() or open_id or f"member-{_pid}"
            if multi:
                group = names.get(str(profile_chat_id), str(profile_chat_id))
                member_key = f"{group} · {base}"
            else:
                member_key = base
            bucket = scores.setdefault(member_key, {})
            for kw in keywords or []:
                token = str(kw).strip()
                if not token:
                    continue
                bucket.setdefault(token, []).append(int(score))

        members = sorted(scores.keys())
        topic_freq: dict[str, int] = {}
        for by_kw in scores.values():
            for kw, vals in by_kw.items():
                topic_freq[kw] = topic_freq.get(kw, 0) + len(vals)
        topics = sorted(topic_freq.keys(), key=lambda t: (-topic_freq[t], t))[:30]

        matrix: list[list[float]] = []
        for member in members:
            row: list[float] = []
            by_kw = scores.get(member, {})
            for topic in topics:
                vals = by_kw.get(topic, [])
                row.append(round(sum(vals) / len(vals), 1) if vals else 0.0)
            matrix.append(row)

        return {"members": members, "topics": topics, "matrix": matrix}

    def get_cross_topics(
        self,
        chat_id: str | Sequence[str],
        *,
        window: tuple[datetime, datetime] | None = None,
    ) -> list[dict[str, object]]:
        chat_ids = normalize_chat_ids(chat_id)
        if not chat_ids:
            return []
        since, until = self._week_window(window)
        threshold = self._settings.recommendation_threshold
        rows = self.session.execute(
            select(
                PaperMatch.paper_id,
                func.count(func.distinct(MemberChatSubscription.id)).label("cnt"),
            )
            .join(MemberProfile, PaperMatch.member_profile_id == MemberProfile.id)
            .join(
                MemberChatSubscription,
                MemberChatSubscription.member_profile_id == MemberProfile.id,
            )
            .where(
                MemberChatSubscription.chat_id.in_(chat_ids),
                MemberChatSubscription.enabled.is_(True),
                MemberProfile.enabled.is_(True),
                PaperMatch.created_at >= since,
                PaperMatch.created_at < until,
                PaperMatch.score >= threshold,
            )
            .group_by(PaperMatch.paper_id)
            .having(func.count(func.distinct(MemberChatSubscription.id)) >= 2)
            .order_by(text("cnt desc"))
            .limit(10)
        ).all()

        paper_ids = [int(paper_id) for paper_id, _cnt in rows]
        papers = {
            p.id: p
            for p in self.session.scalars(select(Paper).where(Paper.id.in_(paper_ids))).all()
        } if paper_ids else {}

        name_rows: Sequence[Row[tuple[int, str | None, str, str]]] = []
        if paper_ids:
            name_rows = self.session.execute(
                select(
                    PaperMatch.paper_id,
                    MemberProfile.name,
                    MemberProfile.open_id,
                    MemberChatSubscription.chat_id,
                )
                .join(MemberProfile, PaperMatch.member_profile_id == MemberProfile.id)
                .join(
                    MemberChatSubscription,
                    MemberChatSubscription.member_profile_id == MemberProfile.id,
                )
                .where(
                    MemberChatSubscription.chat_id.in_(chat_ids),
                    MemberChatSubscription.enabled.is_(True),
                    MemberProfile.enabled.is_(True),
                    PaperMatch.paper_id.in_(paper_ids),
                    PaperMatch.created_at >= since,
                    PaperMatch.created_at < until,
                    PaperMatch.score >= threshold,
                )
            ).all()
        multi = len(chat_ids) > 1
        names = self.chat_name_map(chat_ids) if multi else {}
        names_by_paper: dict[int, list[str]] = {}
        for paper_id, name, open_id, profile_chat_id in name_rows:
            base = (name or "").strip() or open_id
            if multi:
                group = names.get(str(profile_chat_id), str(profile_chat_id))
                label = f"{group} · {base}"
            else:
                label = base
            names_by_paper.setdefault(int(paper_id), [])
            if label not in names_by_paper[int(paper_id)]:
                names_by_paper[int(paper_id)].append(label)

        result: list[dict[str, object]] = []
        for paper_id, cnt in rows:
            paper = papers.get(int(paper_id))
            if paper is None:
                continue
            result.append(
                {
                    "paper_id": int(paper_id),
                    "title": paper.title,
                    "url": paper.url,
                    "members": names_by_paper.get(int(paper_id), []),
                    "member_count": int(cnt),
                }
            )
        return result

    def get_direction_gaps(
        self,
        chat_id: str | Sequence[str],
        *,
        window: tuple[datetime, datetime] | None = None,
    ) -> list[dict[str, object]]:
        chat_ids = normalize_chat_ids(chat_id)
        if not chat_ids:
            return []
        since, until = self._week_window(window)
        covered_rows = self.session.execute(
            select(Paper.categories)
            .join(PaperMatch, PaperMatch.paper_id == Paper.id)
            .join(MemberProfile, PaperMatch.member_profile_id == MemberProfile.id)
            .join(
                MemberChatSubscription,
                MemberChatSubscription.member_profile_id == MemberProfile.id,
            )
            .where(
                MemberChatSubscription.chat_id.in_(chat_ids),
                MemberChatSubscription.enabled.is_(True),
                MemberProfile.enabled.is_(True),
                PaperMatch.score >= self._settings.recommendation_threshold,
                PaperMatch.created_at >= since,
                PaperMatch.created_at < until,
            )
            .limit(500)
        ).all()
        covered: set[str] = set()
        for (categories,) in covered_rows:
            for cat in categories or []:
                if cat:
                    covered.add(str(cat))

        paper_rows = self.session.scalars(
            select(Paper)
            .where(Paper.created_at >= since, Paper.created_at < until)
            .limit(2000)
        ).all()
        hot: dict[str, int] = {}
        for paper in paper_rows:
            for cat in paper.categories or []:
                if cat:
                    hot[str(cat)] = hot.get(str(cat), 0) + 1

        ranked = sorted(hot.items(), key=lambda item: (-item[1], item[0]))[:20]
        return [
            {
                "direction": cat,
                "paper_count_7d": cnt,
                "severity": "high" if cnt >= 20 else "medium",
            }
            for cat, cnt in ranked
            if cat not in covered
        ]

    def get_seminar_picks(
        self,
        chat_id: str | Sequence[str],
        *,
        window: tuple[datetime, datetime] | None = None,
    ) -> list[dict[str, object]]:
        return self.get_cross_topics(chat_id, window=window)[:5]

    def get_comments(
        self,
        chat_id: str | Sequence[str],
        *,
        window: tuple[datetime, datetime] | None = None,
    ) -> list[dict[str, object]]:
        """Member paper comments in the window, grouped by paper (newest paper first)."""
        chat_ids = normalize_chat_ids(chat_id)
        if not chat_ids:
            return []
        since, until = self._week_window(window)
        rows = self.session.execute(
            select(
                PaperComment.paper_id,
                PaperComment.content,
                PaperComment.sentiment,
                PaperComment.created_at,
                MemberProfile.name,
                Paper.title,
                Paper.url,
                MemberProfile.open_id,
            )
            .join(MemberProfile, MemberProfile.id == PaperComment.member_profile_id)
            .join(Paper, Paper.id == PaperComment.paper_id)
            .where(
                PaperComment.chat_id.in_(chat_ids),
                PaperComment.created_at >= since,
                PaperComment.created_at < until,
            )
            .order_by(PaperComment.created_at.desc(), PaperComment.id.desc())
        ).all()

        missing_names = {
            open_id
            for _, _, _, _, name, _, _, open_id in rows
            if not str(name or "").strip() and open_id
        }
        fallback_names = resolve_member_names(self.session, missing_names)

        groups: dict[int, dict[str, object]] = {}
        for index, (
            paper_id, content, sentiment, created_at, name, title, url, open_id
        ) in enumerate(rows):
            if index >= MAX_WEEKLY_COMMENTS:
                break
            group = groups.get(int(paper_id))
            if group is None:
                group = {
                    "paper_id": int(paper_id),
                    "title": str(title or ""),
                    "url": str(url or ""),
                    "comments": [],
                }
                groups[int(paper_id)] = group
            clean = " ".join(str(content or "").split())
            if len(clean) > COMMENT_CONTENT_LIMIT:
                clean = f"{clean[: COMMENT_CONTENT_LIMIT - 1]}…"
            cast_comments = group["comments"]
            if isinstance(cast_comments, list):
                cast_comments.append(
                    {
                        "member_name": (name or "").strip()
                        or fallback_names.get(open_id or "")
                        or "组员",
                        "content": clean,
                        "sentiment": sentiment,
                        "created_at": created_at.isoformat() if created_at else None,
                    }
                )
        return list(groups.values())

    def generate_weekly_report(self, chat_id: str) -> dict[str, object]:
        # Report the most recent completed calendar week (last Mon–Sun),
        # not the current one, so the header never points into the future.
        today = date.today()
        week_start = today - timedelta(days=today.weekday() + 7)
        week_end = week_start + timedelta(days=6)
        window = (
            datetime.combine(week_start, time.min, tzinfo=UTC),
            datetime.combine(week_end, time.min, tzinfo=UTC) + timedelta(days=1),
        )
        report_data: dict[str, object] = {
            "summary": self.get_overview(chat_id, window=window),
            "cross_topics": self.get_cross_topics(chat_id, window=window),
            "gaps": self.get_direction_gaps(chat_id, window=window),
            "seminar_picks": self.get_seminar_picks(chat_id, window=window),
            "comments": self.get_comments(chat_id, window=window),
            "generated_at": datetime.now(UTC).isoformat(),
        }
        summary = report_data["summary"]
        if isinstance(summary, dict):
            comments = report_data["comments"]
            summary["comment_count"] = (
                sum(len(group.get("comments") or []) for group in comments)
                if isinstance(comments, list)
                else 0
            )
        existing = self.session.scalar(
            select(SupervisorWeeklyReport).where(
                SupervisorWeeklyReport.chat_id == chat_id,
                SupervisorWeeklyReport.week_start == week_start,
            )
        )
        if existing is not None:
            existing.report_data = report_data
            existing.week_end = week_end
        else:
            self.session.add(
                SupervisorWeeklyReport(
                    chat_id=chat_id,
                    week_start=week_start,
                    week_end=week_end,
                    report_data=report_data,
                )
            )
        self.session.flush()
        return {
            "chat_id": chat_id,
            "week_start": week_start.isoformat(),
            "week_end": week_end.isoformat(),
            "report_data": report_data,
        }

    def generate_weekly_reports_for_chats(
        self, chat_ids: Sequence[str]
    ) -> dict[str, object]:
        reports = [self.generate_weekly_report(cid) for cid in chat_ids]
        sections: list[dict[str, Any]] = []
        names = self.chat_name_map(chat_ids)
        for report in reports:
            cid = str(report["chat_id"])
            raw_data = report.get("report_data")
            data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
            sections.append(
                {
                    "chat_id": cid,
                    "chat_name": names.get(cid, cid),
                    "week_start": report["week_start"],
                    "week_end": report["week_end"],
                    "summary": data.get("summary") or {},
                    "seminar_picks": data.get("seminar_picks") or [],
                }
            )
        return {
            "scope": ALL_SCOPE,
            "reports": reports,
            "sections": sections,
            "chat_count": len(reports),
        }

    def list_reports(
        self, chat_id: str | Sequence[str], *, limit: int = 12
    ) -> list[dict[str, object]]:
        chat_ids = normalize_chat_ids(chat_id)
        if not chat_ids:
            return []
        rows = list(
            self.session.scalars(
                select(SupervisorWeeklyReport)
                .where(SupervisorWeeklyReport.chat_id.in_(chat_ids))
                .order_by(SupervisorWeeklyReport.week_start.desc())
                .limit(limit)
            )
        )
        names = self.chat_name_map(chat_ids) if len(chat_ids) > 1 else {}
        return [
            {
                "id": row.id,
                "chat_id": row.chat_id,
                "chat_name": names.get(row.chat_id) if names else None,
                "week_start": row.week_start.isoformat(),
                "week_end": row.week_end.isoformat(),
                "pushed_at": row.pushed_at.isoformat() if row.pushed_at else None,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "report_data": row.report_data or {},
            }
            for row in rows
        ]
