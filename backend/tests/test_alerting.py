from datetime import UTC, date, datetime
from typing import Any

from app.core.config import Settings
from app.db.models import AlertRecord, DigestMetrics
from app.services.alerting import AlertService


class _FakeScalarResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def __iter__(self) -> Any:
        return iter(self._rows)


class _FakeSession:
    """In-memory session stub for AlertService unit tests.

    Holds DigestMetrics rows for `evaluate` to read and AlertRecord rows for
    dedup checks. `scalar()` inspects the whereclause literal values to match
    an existing AlertRecord by (kind, digest_date).
    """

    def __init__(self, metrics: list[DigestMetrics]) -> None:
        self._metrics = metrics
        self.alerts: list[AlertRecord] = []
        self.added: list[AlertRecord] = []
        self.commits = 0

    def scalars(self, stmt: Any) -> _FakeScalarResult:
        text = str(stmt)
        if "digest_metrics" in text:
            return _FakeScalarResult(list(self._metrics))
        # select(AlertRecord) for dedup or list
        return _FakeScalarResult(list(self.alerts))

    def scalar(self, stmt: Any) -> AlertRecord | None:
        # Render SQL with literal binds so we can match kind/date values.
        try:
            rendered = stmt.compile(compile_kwargs={"literal_binds": True})
        except Exception:  # noqa: BLE001
            return None
        text = str(rendered)
        if "alert_records" not in text:
            return None
        kind_match: str | None = None
        for candidate in ("coverage_drop", "llm_failure_spike"):
            if candidate in text:
                kind_match = candidate
                break
        date_match: date | None = None
        for alert_date in sorted({a.digest_date for a in self.alerts}, reverse=True):
            if str(alert_date) in text:
                date_match = alert_date
                break
        for alert in self.alerts:
            if kind_match is not None and alert.kind != kind_match:
                continue
            if date_match is not None and alert.digest_date != date_match:
                continue
            return alert
        return None

    def add(self, obj: AlertRecord) -> None:
        self.added.append(obj)
        self.alerts.append(obj)

    def commit(self) -> None:
        self.commits += 1


class _FakeFeishu:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, str]] = []
        self._fail = fail

    def send_text(self, chat_id: str, text: str) -> str | None:
        if self._fail:
            raise RuntimeError("feishu down")
        self.calls.append((chat_id, text))
        return "msg_id_fake"


def _metric(
    chat_id: str,
    digest_date: date,
    *,
    eligible: int,
    covered: int,
    llm_total: int,
    llm_failures: int,
) -> DigestMetrics:
    return DigestMetrics(
        id=0,
        job_id=f"job-{chat_id}",
        chat_id=chat_id,
        digest_date=digest_date,
        eligible_members=eligible,
        covered_members=covered,
        explore_impressions=0,
        llm_total=llm_total,
        llm_failures=llm_failures,
        created_at=datetime.now(UTC),
    )


def _settings(
    *,
    coverage_threshold: float = 50.0,
    llm_failure_threshold: float = 30.0,
    alert_chat_id: str = "oc_alert",
) -> Settings:
    return Settings(
        app_env="test",
        admin_session_secret="x",  # type: ignore[arg-type]
        alert_feishu_chat_id=alert_chat_id,
        alert_coverage_threshold=coverage_threshold,
        alert_llm_failure_threshold=llm_failure_threshold,
    )


def _make_service(
    metrics: list[DigestMetrics],
    *,
    settings: Settings | None = None,
    feishu: Any | None = None,
) -> tuple[AlertService, _FakeSession]:
    session = _FakeSession(metrics)
    service = AlertService(
        session,  # type: ignore[arg-type]
        settings=settings or _settings(),
        feishu=feishu,
    )
    return service, session


TARGET = date(2026, 7, 18)


def test_no_alert_when_metrics_healthy() -> None:
    # 80% coverage, 5% failure — both within bounds.
    metric = _metric(
        "oc_a", TARGET, eligible=10, covered=8, llm_total=20, llm_failures=1
    )
    service, session = _make_service([metric])
    records = service.evaluate(target_date=TARGET)
    assert records == []
    assert session.added == []


def test_coverage_drop_alert_when_below_threshold() -> None:
    # 30% < 50% threshold.
    metric = _metric(
        "oc_a", TARGET, eligible=10, covered=3, llm_total=20, llm_failures=1
    )
    service, _ = _make_service([metric])
    records = service.evaluate(target_date=TARGET)
    assert len(records) == 1
    rec = records[0]
    assert rec.kind == "coverage_drop"
    assert rec.severity == "warning"
    assert rec.metric_value == 30.0
    assert rec.threshold == 50.0
    assert "覆盖率告警" in rec.message


def test_llm_failure_spike_alert_when_above_threshold() -> None:
    # 50% > 30% threshold.
    metric = _metric(
        "oc_a", TARGET, eligible=10, covered=9, llm_total=20, llm_failures=10
    )
    service, _ = _make_service([metric])
    records = service.evaluate(target_date=TARGET)
    assert len(records) == 1
    rec = records[0]
    assert rec.kind == "llm_failure_spike"
    assert rec.severity == "critical"
    assert rec.metric_value == 50.0
    assert "LLM 失败率告警" in rec.message


def test_both_alerts_for_same_metric_row() -> None:
    # 30% coverage AND 50% failure — both crossed.
    metric = _metric(
        "oc_a", TARGET, eligible=10, covered=3, llm_total=20, llm_failures=10
    )
    service, _ = _make_service([metric])
    records = service.evaluate(target_date=TARGET)
    assert len(records) == 2
    kinds = {r.kind for r in records}
    assert kinds == {"coverage_drop", "llm_failure_spike"}


def test_dedup_same_day_same_kind() -> None:
    metric = _metric(
        "oc_a", TARGET, eligible=10, covered=3, llm_total=20, llm_failures=1
    )
    service, _ = _make_service([metric])
    first = service.evaluate(target_date=TARGET)
    assert len(first) == 1
    # Second evaluate on the same date should not produce a new record.
    second = service.evaluate(target_date=TARGET)
    assert second == []


def test_zero_eligible_members_does_not_alert() -> None:
    # eligible=0 → coverage treated as 100%, no alert.
    metric = _metric(
        "oc_a", TARGET, eligible=0, covered=0, llm_total=20, llm_failures=1
    )
    service, _ = _make_service([metric])
    records = service.evaluate(target_date=TARGET)
    assert records == []


def test_zero_llm_total_does_not_alert() -> None:
    # llm_total=0 → failure rate treated as 0%, no alert.
    metric = _metric(
        "oc_a", TARGET, eligible=10, covered=9, llm_total=0, llm_failures=0
    )
    service, _ = _make_service([metric])
    records = service.evaluate(target_date=TARGET)
    assert records == []


def test_notify_skips_when_chat_id_empty() -> None:
    metric = _metric(
        "oc_a", TARGET, eligible=10, covered=3, llm_total=20, llm_failures=1
    )
    feishu = _FakeFeishu()
    settings = _settings(alert_chat_id="")
    service, _ = _make_service([metric], settings=settings, feishu=feishu)
    records = service.run(target_date=TARGET)
    assert len(records) == 1
    assert feishu.calls == []
    assert records[0].notified is False


def test_notify_swallows_feishu_failure() -> None:
    metric = _metric(
        "oc_a", TARGET, eligible=10, covered=3, llm_total=20, llm_failures=1
    )
    feishu = _FakeFeishu(fail=True)
    service, _ = _make_service([metric], feishu=feishu)
    records = service.run(target_date=TARGET)
    assert len(records) == 1
    # notify must not raise; record.notified stays False.
    assert records[0].notified is False


def test_notify_marks_records_notified_on_success() -> None:
    metric = _metric(
        "oc_a", TARGET, eligible=10, covered=3, llm_total=20, llm_failures=1
    )
    feishu = _FakeFeishu()
    service, _ = _make_service([metric], feishu=feishu)
    records = service.run(target_date=TARGET)
    assert len(records) == 1
    assert records[0].notified is True
    assert len(feishu.calls) == 1
    assert feishu.calls[0][0] == "oc_alert"
    assert "覆盖率告警" in feishu.calls[0][1]
