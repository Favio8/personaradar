import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from app.core.config import Settings
from app.db.models import PaidSearchDailyBudget, PaidSearchReceipt, TopicReport
from app.services.paid_search import (
    PaidSearchBlocked,
    read_paid_search_budget,
    reconcile_paid_searches,
)
from app.services.tencent_search import (
    TencentSearchError,
    TencentSearchService,
    api_key_search,
    configured,
    parse_response,
)
from app.services.topic_tencent_sources import collect_tencent_sources, query_schedule


def config(**overrides):
    return Settings(
        _env_file=None,
        topic_search_mode="tencent",
        topic_tencent_api_key=SecretStr("sk-synthetic-secret"),
        **overrides,
    )


def response(query="in-sensor computing materials"):
    return {
        "Pages": [
            json.dumps(
                {
                    "title": query,
                    "url": "https://example.org/" + str(uuid4()),
                    "content": query + ": sensor devices and architecture research.",
                }
            )
        ],
        "RequestId": "synthetic-request",
        "Version": "standard",
    }


@pytest.mark.parametrize(
    "secret", ["", "  ", "YOUR_API_KEY", "<填入密钥>", "replace_me", "sk-abc****def"]
)
def test_empty_or_placeholder_credentials_never_dispatch(secret):
    settings = config().model_copy(update={"topic_tencent_api_key": SecretStr(secret)})
    assert not configured(settings)
    with (
        patch("app.services.tencent_search.api_key_search") as call,
        pytest.raises(PaidSearchBlocked, match="missing_key"),
    ):
        TencentSearchService(MagicMock(), settings).search(
            report_id="r", generation=1, query="q", topic="topic", kind="web", runtime=MagicMock()
        )
    call.assert_not_called()


def test_api_key_http_contract_uses_bearer_and_response_envelope():
    calls = []

    def respond(request):
        calls.append(request)
        assert str(request.url) == "https://api.wsa.cloud.tencent.com/SearchPro"
        assert request.method == "POST"
        assert request.headers["Authorization"] == "Bearer sk-synthetic-secret"
        assert "charset=utf-8" in request.headers["Content-Type"]
        assert "X-TC-Action" not in request.headers
        assert json.loads(request.content) == {
            "Query": "感算一体 材料",
            "Mode": 0,
            "Industry": "news",
        }
        return httpx.Response(200, json={"Response": response()})

    payload = api_key_search(
        config(),
        {"Query": "感算一体 材料", "Mode": 0, "Industry": "news"},
        transport=httpx.MockTransport(respond),
    )
    assert payload["RequestId"] == "synthetic-request"
    assert len(calls) == 1


@pytest.mark.parametrize(
    "status,expected",
    [
        (401, "UnauthorizedOperation"),
        (429, "RequestLimitExceeded"),
        (503, "ServerNetworkError"),
        (302, "ServerNetworkError"),
    ],
)
def test_http_failures_do_not_retry_or_follow_redirects(status, expected):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(
            status,
            headers={"Location": "https://example.org/secret-sink", "Retry-After": "120"},
            text="sk-synthetic-secret must not leak",
        )

    with pytest.raises(TencentSearchError) as caught:
        api_key_search(config(), {"Query": "sensor"}, transport=httpx.MockTransport(respond))
    assert caught.value.code == expected and len(calls) == 1
    assert caught.value.retry_after == 120
    assert "sk-synthetic-secret" not in str(caught.value)


@pytest.mark.parametrize("wrapped", [True, False])
def test_http_200_business_error_ignores_message_and_retains_request_id(wrapped):
    def respond(request):
        payload = {
            "Error": {"Code": "UnauthorizedOperation", "Message": "sk-synthetic-secret"},
            "RequestId": "r-1",
        }
        return httpx.Response(200, json={"Response": payload} if wrapped else payload)

    with pytest.raises(TencentSearchError) as caught:
        api_key_search(config(), {"Query": "sensor"}, transport=httpx.MockTransport(respond))
    assert caught.value.code == "UnauthorizedOperation"
    assert caught.value.request_id == "r-1"
    assert "sk-synthetic-secret" not in str(caught.value)


def test_partial_json_pages_keep_valid_excerpt_and_reject_unsafe_link():
    payload = response()
    payload["Pages"] += [
        "broken",
        json.dumps({"url": "http://localhost/private", "title": "private"}),
    ]
    parsed = parse_response(payload)
    assert parsed["partial"] and len(parsed["results"]) == 1
    assert parsed["request_id"] == "synthetic-request"
    with pytest.raises(ValueError):
        parse_response({"Pages": None})


def test_four_dimensions_are_covered_before_supplementary_requests():
    queries = [f"in-sensor computing dimension {i}" for i in range(4)]
    schedule = query_schedule(queries, ["paper", "web", "news", "industry"], 8)
    assert schedule[:4] == [(i, query, "web") for i, query in enumerate(queries)]
    assert len(schedule) == 8
    assert {kind for _, _, kind in schedule} == {"web", "news", "industry"}
    assert {i for i, _, _ in schedule[4:]} == set(range(4))
    assert query_schedule(queries, ["paper"], 8) == []
    assert {kind for _, _, kind in query_schedule(queries[:1], ["web", "news", "industry"], 8)} == {
        "web",
        "news",
        "industry",
    }


def test_collector_labels_dynamic_content_as_search_excerpt_and_merges_warnings():
    settings = config()
    runtime = MagicMock()
    runtime.remaining.return_value = 60
    runtime.diagnostics = []
    queries = [f"in-sensor computing dimension {i}" for i in range(4)]
    calls = []

    def search(**kwargs):
        calls.append(kwargs)
        return {**parse_response(response(kwargs["query"])), "receipt_id": "r", "reused": False}

    with (
        patch("app.services.topic_tencent_sources.get_settings", return_value=settings),
        patch("app.services.topic_tencent_sources.SearchRuntime", return_value=runtime),
        patch("app.services.topic_tencent_sources.SessionLocal"),
        patch.object(TencentSearchService, "search", side_effect=search),
        patch("app.services.topic_tencent_sources.public_fetch", side_effect=ValueError("no body")),
    ):
        sources, warnings = collect_tencent_sources(
            queries,
            ["web", "news", "industry"],
            paid={"report_id": "report", "generation": 1, "topic": "感算一体"},
        )
    assert len(calls) == 8
    assert {s["query_index"] for s in sources} == set(range(4))
    assert all(s["evidence_level"] == "search_snippet" for s in sources)
    assert not any(s["kind"] == "industry" for s in sources)
    assert any("行业报告" in warning for warning in warnings)


def add_report(factory):
    rid = str(uuid4())
    with factory() as session:
        session.add(
            TopicReport(
                id=rid,
                owner_key="synthetic",
                owner_name="synthetic",
                topic="sensor",
                instructions="synthetic",
                source_types=["web"],
                generation=1,
            )
        )
        session.commit()
    return rid


@pytest.mark.integration
def test_unlimited_paper_search_clears_old_daily_block_and_records_usage(aihot_db, aihot_redis):
    from zoneinfo import ZoneInfo

    from app.db.models import JobRun
    from app.db.models_paper_insights import PaperDailyUsage

    settings = config()
    rid = str(uuid4())
    day = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    runtime = MagicMock()
    runtime.source_slot.side_effect = lambda _: nullcontext()
    with aihot_db() as session:
        session.add(
            JobRun(id=rid, kind="paper_discovery", status="running", parameters={}, result={})
        )
        session.add(PaperDailyUsage(purpose="paper_tencent", usage_date=day, count=20))
        session.add(
            PaidSearchDailyBudget(
                provider="tencent",
                budget_date=day,
                limit_credits=500,
                settled_credits=500,
                blocked_reason="daily_budget",
            )
        )
        session.commit()
        with patch("app.services.tencent_search.api_key_search", return_value=response()):
            for index in range(5):
                TencentSearchService(session, settings, aihot_redis).search(
                    scope_id=rid,
                    scope_kind="paper_discovery",
                    generation=1,
                    query=f"query {index}",
                    topic="sensor",
                    kind="web",
                    runtime=runtime,
                )
        budget = read_paid_search_budget(session, settings)
        assert budget["unlimited"] is True and budget["remaining"] is None
        assert budget["blocked_reason"] is None
        assert budget["settled"] == 505
        assert session.scalar(select(PaperDailyUsage.count)) == 25


@pytest.mark.integration
def test_40_concurrent_tencent_reservations_and_provider_isolation(aihot_db, aihot_redis):
    settings = config(topic_tencent_daily_calls=7)
    ids = [add_report(aihot_db) for _ in range(40)]
    runtime = MagicMock()
    runtime.source_slot.side_effect = lambda _: nullcontext()
    calls = []

    def sdk(_settings, body):
        calls.append(body)
        with aihot_db() as check:
            assert check.scalar(select(func.count()).select_from(PaidSearchReceipt)) > 0
        return response()

    with aihot_db() as session:
        session.add(
            PaidSearchDailyBudget(
                provider="tavily", budget_date=date.today(), limit_credits=10, settled_credits=5
            )
        )
        session.commit()

    def search(rid):
        with aihot_db() as session:
            try:
                TencentSearchService(session, settings, aihot_redis).search(
                    report_id=rid,
                    generation=1,
                    query="sensor",
                    topic="sensor",
                    kind="web",
                    runtime=runtime,
                )
                return "success"
            except PaidSearchBlocked as exc:
                return exc.reason

    with (
        patch("app.services.tencent_search.api_key_search", side_effect=sdk),
        ThreadPoolExecutor(max_workers=40) as pool,
    ):
        outcomes = list(pool.map(search, ids))
    assert outcomes.count("success") == 7 and len(calls) == 7
    with aihot_db() as session:
        budget = read_paid_search_budget(session, settings)
        assert budget["provider"] == "tencent" and budget["unit"] == "calls"
        assert budget["settled"] == 7 and budget["remaining"] == 0
        tavily = session.scalar(
            select(PaidSearchDailyBudget).where(PaidSearchDailyBudget.provider == "tavily")
        )
        assert tavily.settled_credits == 5


@pytest.mark.integration
@pytest.mark.parametrize(
    "code,reason,state",
    [
        ("UnauthorizedOperation", "credentials", "failed"),
        ("RequestLimitExceeded", "provider_cooldown", "failed"),
        ("ClientNetworkError", "unknown", "unknown"),
    ],
)
def test_tencent_errors_are_sanitized_and_unknown_is_not_reposted(
    aihot_db, aihot_redis, code, reason, state
):
    settings = config()
    rid = add_report(aihot_db)
    runtime = MagicMock()
    runtime.source_slot.side_effect = lambda _: nullcontext()
    kwargs = dict(
        report_id=rid, generation=1, query="sensor", topic="sensor", kind="web", runtime=runtime
    )
    with patch(
        "app.services.tencent_search.api_key_search",
        side_effect=TencentSearchError(code, "request-id"),
    ) as call:
        with aihot_db() as session, pytest.raises(PaidSearchBlocked, match=reason):
            TencentSearchService(session, settings, aihot_redis).search(**kwargs)
        with aihot_db() as session:
            receipt = session.scalar(select(PaidSearchReceipt))
            assert receipt.status == state
            assert receipt.provider_request_id == "request-id"
            assert "synthetic-secret" not in str(receipt.response) + str(receipt.error_code)
        if state == "unknown":
            with aihot_db() as session, pytest.raises(PaidSearchBlocked, match="unknown"):
                TencentSearchService(session, settings, aihot_redis).search(**kwargs)
            assert call.call_count == 1


@pytest.mark.integration
def test_successful_tencent_receipt_reused_without_charge(aihot_db, aihot_redis):
    settings = config()
    rid = add_report(aihot_db)
    runtime = MagicMock()
    runtime.source_slot.side_effect = lambda _: nullcontext()
    with (
        patch("app.services.tencent_search.api_key_search", return_value=response()) as call,
        aihot_db() as session,
    ):
        service = TencentSearchService(session, settings, aihot_redis)
        kwargs = dict(
            report_id=rid, generation=1, query="sensor", topic="sensor", kind="web", runtime=runtime
        )
        assert not service.search(**kwargs)["reused"]
        assert service.search(**kwargs)["reused"]
        assert call.call_count == 1
        assert read_paid_search_budget(session, settings)["settled"] == 1


@pytest.mark.integration
def test_shared_tencent_admission_spaces_independent_runtimes(aihot_redis, monkeypatch):
    from app.services import topic_search_runtime as shared

    settings = config(topic_tencent_interval=0.1)
    monkeypatch.setattr(shared, "get_settings", lambda: settings)
    starts = []

    def enter(_):
        runtime = shared.SearchRuntime(client=aihot_redis)
        with runtime.source_slot("tencent"):
            starts.append(time.monotonic())
            time.sleep(0.02)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(enter, range(6)))
    starts.sort()
    assert all(right - left >= 0.09 for left, right in zip(starts, starts[1:], strict=False))
    assert aihot_redis.zcard(shared.PREFIX + "active") == 0
    assert not aihot_redis.exists(shared.PREFIX + "tencent:active")


@pytest.mark.integration
def test_known_rejection_clears_reconciled_unknown_reservation(aihot_db, aihot_redis):
    settings = config()
    rid = add_report(aihot_db)
    runtime = MagicMock()
    runtime.source_slot.side_effect = lambda _: nullcontext()

    def reject(_settings, _body):
        with aihot_db() as session:
            receipt = session.scalar(select(PaidSearchReceipt))
            receipt.requested_at = datetime.now(UTC) - timedelta(minutes=3)
            session.commit()
            assert reconcile_paid_searches(session) == 1
            session.commit()
        raise TencentSearchError("UnauthorizedOperation", "late-request")

    with (
        patch("app.services.tencent_search.api_key_search", side_effect=reject),
        aihot_db() as session,
    ):
        with pytest.raises(PaidSearchBlocked, match="credentials"):
            TencentSearchService(session, settings, aihot_redis).search(
                report_id=rid,
                generation=1,
                query="sensor",
                topic="sensor",
                kind="web",
                runtime=runtime,
            )
        budget = read_paid_search_budget(session, settings)
        assert budget["reserved"] == 0 and budget["unknown"] == 0 and budget["settled"] == 0
