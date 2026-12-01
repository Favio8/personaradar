"""Evaluate digest metrics against thresholds and emit alerts.

The alerting pipeline runs on a Celery beat schedule (every 10 minutes) and
inspects the latest :class:`DigestMetrics` rows for the current UTC day. When
coverage drops below ``alert_coverage_threshold`` or the LLM failure rate
exceeds ``alert_llm_failure_threshold``, an :class:`AlertRecord` is persisted
and a Feishu text message is sent to ``alert_feishu_chat_id``.

A DB unique constraint ``(kind, digest_date)`` guarantees at most one alert
per kind per day, which prevents alert storms during sustained outages.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import AlertRecord, DigestMetrics
from app.services.feishu_service import FeishuService

logger = logging.getLogger(__name__)

AlertKind = Literal["coverage_drop", "llm_failure_spike", "model_downgrade", "model_recovery"]
AlertSeverity = Literal["warning", "critical"]


@dataclass(frozen=True, slots=True)
class AlertDecision:
    kind: AlertKind
    severity: AlertSeverity
    digest_date: date
    chat_id: str | None
    metric_value: float
    threshold: float
    message: str


class AlertService:
    """Reads latest DigestMetrics, applies thresholds, dedups via DB unique
    constraint, optionally pushes to Feishu."""

    def __init__(
        self,
        session: Session,
        settings: Settings | None = None,
        feishu: FeishuService | None = None,
    ) -> None:
        self._session = session
        self._settings = settings or get_settings()
        # Lazy: only constructed when a notification actually needs to go out.
        self._feishu = feishu

    def _latest_metrics_per_chat(self, target_date: date) -> list[DigestMetrics]:
        stmt = select(DigestMetrics).where(DigestMetrics.digest_date == target_date)
        return list(self._session.scalars(stmt))

    @staticmethod
    def _coverage_rate(m: DigestMetrics) -> float:
        if m.eligible_members == 0:
            return 100.0
        return 100.0 * m.covered_members / m.eligible_members

    @staticmethod
    def _llm_failure_rate(m: DigestMetrics) -> float:
        if m.llm_total == 0:
            return 0.0
        return 100.0 * m.llm_failures / m.llm_total

    def _existing_alert(self, kind: AlertKind, digest_date: date) -> AlertRecord | None:
        stmt = select(AlertRecord).where(
            AlertRecord.kind == kind,
            AlertRecord.digest_date == digest_date,
        )
        return self._session.scalar(stmt)

    def evaluate(self, target_date: date | None = None) -> list[AlertRecord]:
        """Evaluate metrics for ``target_date`` (default: today UTC) and
        persist new AlertRecord rows. Returns the newly created records."""
        target = target_date or datetime.now(UTC).date()
        threshold_cov = self._settings.alert_coverage_threshold
        threshold_llm = self._settings.alert_llm_failure_threshold
        decisions: list[AlertDecision] = []
        for metric in self._latest_metrics_per_chat(target):
            coverage = self._coverage_rate(metric)
            if coverage < threshold_cov:
                decisions.append(
                    AlertDecision(
                        kind="coverage_drop",
                        severity="warning",
                        digest_date=target,
                        chat_id=metric.chat_id,
                        metric_value=round(coverage, 2),
                        threshold=threshold_cov,
                        message=(
                            f"[覆盖率告警] 群 {metric.chat_id} 当日覆盖率 "
                            f"{coverage:.1f}% 低于阈值 {threshold_cov:.1f}%"
                            f"（covered={metric.covered_members}, "
                            f"eligible={metric.eligible_members}）"
                        ),
                    )
                )
            failure_rate = self._llm_failure_rate(metric)
            if failure_rate > threshold_llm:
                decisions.append(
                    AlertDecision(
                        kind="llm_failure_spike",
                        severity="critical",
                        digest_date=target,
                        chat_id=metric.chat_id,
                        metric_value=round(failure_rate, 2),
                        threshold=threshold_llm,
                        message=(
                            f"[LLM 失败率告警] 群 {metric.chat_id} 当日 LLM 失败率 "
                            f"{failure_rate:.1f}% 超过阈值 {threshold_llm:.1f}%"
                            f"（failures={metric.llm_failures}, "
                            f"total={metric.llm_total}）"
                        ),
                    )
                )

        created: list[AlertRecord] = []
        for decision in decisions:
            # The (kind, digest_date) unique constraint dedups per day per kind.
            if self._existing_alert(decision.kind, decision.digest_date) is not None:
                continue
            record = AlertRecord(
                kind=decision.kind,
                severity=decision.severity,
                digest_date=decision.digest_date,
                chat_id=decision.chat_id,
                metric_value=decision.metric_value,
                threshold=decision.threshold,
                message=decision.message,
                notified=False,
            )
            self._session.add(record)
            created.append(record)
        if created:
            self._session.commit()
        return created

    def notify(self, records: list[AlertRecord]) -> None:
        """Send each new alert to the configured Feishu chat. Failures are
        logged but never raise — alerts are best-effort notifications."""
        chat_id = self._settings.alert_feishu_chat_id
        if not chat_id:
            logger.info("alert_feishu_chat_id not set; skipping notification")
            return
        try:
            feishu = self._feishu or FeishuService(self._settings)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Feishu service unavailable; alerts will be persisted only: %s", exc
            )
            return
        for record in records:
            try:
                feishu.send_text(chat_id, record.message)
                record.notified = True
            except Exception as exc:  # noqa: BLE001
                logger.warning("Alert notification failed (id=%s): %s", record.id, exc)
        self._session.commit()

    def run(self, target_date: date | None = None) -> list[AlertRecord]:
        """Evaluate + notify. Entry point for the Celery beat task."""
        records = self.evaluate(target_date=target_date)
        if records:
            self.notify(records)
        return records

    @staticmethod
    def create_switch_alert(
        session: Session,
        kind: AlertKind,
        message: str,
        severity: AlertSeverity,
    ) -> AlertRecord | None:
        """Create a model switch alert deduped by kind + today's date."""
        today = datetime.now(UTC).date()
        existing = session.scalar(
            select(AlertRecord).where(
                AlertRecord.kind == kind,
                AlertRecord.digest_date == today,
            )
        )
        if existing is not None:
            return None
        record = AlertRecord(
            kind=kind,
            severity=severity,
            digest_date=today,
            chat_id=None,
            metric_value=0.0,
            threshold=0.0,
            message=message,
            notified=False,
        )
        session.add(record)
        session.flush()
        return record
