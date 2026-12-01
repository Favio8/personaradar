from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from app.core.config import Settings
from app.services.paid_search import (
    PaidSearchBlocked,
    PaidSearchService,
    build_request_hash,
    shanghai_budget_date,
)


class _Session:
    def scalar(self, *_args: object, **_kwargs: object) -> None:
        return None


def test_request_hash_ignores_time_and_key() -> None:
    left = build_request_hash(
        query="sensor",
        topic="sensor",
        search_depth="basic",
        max_results=10,
        topic_kind="general",
        include_raw_content=True,
    )
    right = build_request_hash(
        query="sensor",
        topic="sensor",
        search_depth="basic",
        max_results=10,
        topic_kind="general",
        include_raw_content=True,
    )
    assert left == right


def test_budget_zero_makes_no_http_call() -> None:
    calls: list[Any] = []

    def transport(*_args: object, **_kwargs: object) -> None:
        calls.append(True)

    settings = Settings(
        topic_tavily_api_key=SecretStr("secret"),
        topic_tavily_daily_credits=0,
    )
    service = PaidSearchService(_Session(), settings)  # type: ignore[arg-type]
    try:
        service.search_tavily_with_receipt(
            report_id="report-1",
            generation=1,
            query="sensor",
            topic="sensor",
            topic_kind="general",
            transport=transport,
        )
    except PaidSearchBlocked as exc:
        assert exc.reason == "budget_zero"
    else:
        raise AssertionError("expected budget block")
    assert calls == []


def test_shanghai_budget_date_crosses_utc_midnight() -> None:
    moment = datetime(2026, 9, 28, 16, 30, tzinfo=UTC)
    assert shanghai_budget_date(moment).isoformat() == "2026-09-29"


@pytest.mark.integration
def test_postgresql_40_concurrent_reservations_never_exceed_budget(
    aihot_db: Any, aihot_redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.services.paid_search as paid
    from app.db.models import PaidSearchDailyBudget, PaidSearchReceipt, TopicReport

    monkeypatch.setattr(paid, "assert_public_http_url", lambda url, **_: url)
    settings = Settings(
        _env_file=None, topic_tavily_api_key=SecretStr("synthetic"), topic_tavily_daily_credits=7
    )
    ids = [str(uuid4()) for _ in range(40)]
    with aihot_db() as session:
        for report_id in ids:
            session.add(
                TopicReport(
                    id=report_id,
                    owner_key="test",
                    owner_name="test",
                    topic="sensor",
                    instructions="synthetic",
                    source_types=["web"],
                    generation=1,
                )
            )
        session.commit()
    calls: list[str] = []

    def response(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        # Reservation must be committed and visible from another connection during HTTP.
        with aihot_db() as check:
            assert check.scalar(select(func.count()).select_from(PaidSearchReceipt)) > 0
        return httpx.Response(
            200,
            json={
                "results": [{"url": "https://example.com/a", "content": "summary"}],
                "usage": {"credits": 1},
            },
        )

    transport = httpx.MockTransport(response)

    def search(report_id: str) -> str:
        with aihot_db() as session:
            try:
                PaidSearchService(session, settings, aihot_redis).search_tavily_with_receipt(
                    report_id=report_id,
                    generation=1,
                    query="sensor",
                    topic="sensor",
                    topic_kind="general",
                    transport=transport,
                )
                return "success"
            except PaidSearchBlocked as exc:
                return exc.reason

    with ThreadPoolExecutor(max_workers=40) as pool:
        results = list(pool.map(search, ids))
    assert results.count("success") == 7
    assert len(calls) == 7
    with aihot_db() as session:
        budget = session.scalar(select(PaidSearchDailyBudget))
        assert (budget.reserved_credits, budget.settled_credits, budget.unknown_credits) == (
            0,
            7,
            0,
        )
        assert budget.request_count == 7
        receipt = session.scalar(
            select(PaidSearchReceipt).where(PaidSearchReceipt.status == "succeeded").limit(1)
        )
        zero = settings.model_copy(update={"topic_tavily_daily_credits": 0})
        reused = PaidSearchService(session, zero, aihot_redis).search_tavily_with_receipt(
            report_id=receipt.report_key,
            generation=1,
            query="sensor",
            topic="sensor",
            topic_kind="general",
            transport=transport,
        )
        assert reused["reused"]
        assert len(calls) == 7


@pytest.mark.integration
def test_unknown_receipt_is_durable_and_never_reposted(
    aihot_db: Any, aihot_redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.services.paid_search as paid
    from app.db.models import PaidSearchDailyBudget, PaidSearchReceipt, TopicReport

    monkeypatch.setattr(paid, "assert_public_http_url", lambda url, **_: url)
    settings = Settings(
        _env_file=None, topic_tavily_api_key=SecretStr("synthetic"), topic_tavily_daily_credits=5
    )
    report_id = str(uuid4())
    with aihot_db() as session:
        session.add(
            TopicReport(
                id=report_id,
                owner_key="test",
                owner_name="test",
                topic="sensor",
                instructions="synthetic",
                source_types=["web"],
                generation=1,
            )
        )
        session.commit()
    calls = []

    def response(request: httpx.Request) -> httpx.Response:
        calls.append(True)
        raise httpx.ReadTimeout("lost response", request=request)

    for _ in range(2):
        with aihot_db() as session, pytest.raises(PaidSearchBlocked, match="unknown"):
            PaidSearchService(session, settings, aihot_redis).search_tavily_with_receipt(
                report_id=report_id,
                generation=1,
                query="sensor",
                topic="sensor",
                topic_kind="general",
                transport=httpx.MockTransport(response),
            )
    assert len(calls) == 1
    with aihot_db() as session:
        assert session.scalar(select(PaidSearchReceipt)).status == "unknown"
        budget = session.scalar(select(PaidSearchDailyBudget))
        assert (budget.reserved_credits, budget.unknown_credits) == (0, 1)


@pytest.mark.integration
def test_both_paid_entrypoints_commit_receipts_and_reuse(aihot_db, aihot_redis, monkeypatch):
    import app.services.paid_search as paid
    import app.services.topic_sources as legacy
    from app.db.models import PaidSearchReceipt, TopicReport
    from app.services.topic_gptr import make_capped_tavily

    settings = Settings(
        _env_file=None, topic_tavily_api_key=SecretStr("synthetic"), topic_tavily_daily_credits=5
    )
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    monkeypatch.setattr(legacy, "get_settings", lambda: settings)
    monkeypatch.setattr(paid, "get_redis", lambda: aihot_redis)
    monkeypatch.setattr(paid, "assert_public_http_url", lambda url, **kwargs: url)
    calls = []

    def post(self, body, transport):
        calls.append(body)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Sensor research",
                        "url": "https://example.org/a",
                        "content": "sensor evidence",
                    }
                ],
                "usage": {"credits": 1},
            },
            request=httpx.Request("POST", paid.TAVILY_URL),
        )

    monkeypatch.setattr(PaidSearchService, "_post", post)
    ids = [str(uuid4()), str(uuid4())]
    with aihot_db() as session:
        for rid in ids:
            session.add(
                TopicReport(
                    id=rid,
                    owner_key="synthetic",
                    owner_name="synthetic",
                    topic="sensor",
                    instructions="test",
                    source_types=["web"],
                )
            )
        session.commit()
        assert legacy.search_web("sensor", "web", report_id=ids[0], generation=1, session=session)
    capped = make_capped_tavily(
        6,
        paid={"report_id": ids[1], "generation": 1, "topic": "sensor", "session_factory": aihot_db},
    )
    retriever = object.__new__(capped)
    retriever.query = "sensor"
    assert retriever.search()[0]["url"] == "https://example.org/a"
    assert retriever.search()[0]["url"] == "https://example.org/a"
    assert len(calls) == 2
    with aihot_db() as session:
        assert session.scalar(select(func.count()).select_from(PaidSearchReceipt)) == 2
