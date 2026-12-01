from datetime import timedelta
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.api.security import AdminPrincipal, MemberPrincipal, require_admin, require_member
from app.db.models import HotEventHourly, HotFeedCheckpoint, MemberNewsFeedPref, NewsFeed
from app.db.session import get_db
from app.main import app
from app.services.hot_projection import build_hot_ranking, load_hot_event, record_checkpoints

pytestmark = pytest.mark.integration


def test_diagnostics_are_visible_scope_only_and_history_does_not_gate_rank(hot_fixture):
    from app.services.hot_projection import hydrate_snapshot

    f = hot_fixture
    with f["factory"]() as session:
        full = build_hot_ranking(session, f["feeds"][:2], f["settings"], now=f["now"])
        data = hydrate_snapshot(session, full, f["settings"], f["now"])
        assert len(data["entries"]) == 1
        assert data["entries"][0]["trend"] == "unknown"
        assert data["coverage"]["diagnostics"] == {
            "recent_reports": 2,
            "events": 1,
            "qualified_events": 1,
        }
        single = build_hot_ranking(session, f["feeds"][:1], f["settings"], now=f["now"])
        data = hydrate_snapshot(session, single, f["settings"], f["now"])
        assert not data["entries"]
        assert data["coverage"]["diagnostics"]["qualified_events"] == 0
        assert [r["feed_id"] for r in data["coverage"]["details"]] == f["feeds"][:1]


def test_news_only_recovery_never_enqueues_delivery(hot_fixture, monkeypatch):
    from app.db.models import HotDelivery
    from app.workers import hot_tasks

    f = hot_fixture
    settings = f["settings"].model_copy(update={"scheduler_mode": "news_hot_only"})
    with f["factory"]() as session:
        session.add(
            HotDelivery(
                owner_key="member:other",
                client_request_id="queued-test",
                preview_token_hash="a" * 64,
                target_type="user",
                target_id="other",
            )
        )
        session.commit()
    monkeypatch.setattr(hot_tasks, "SessionLocal", f["factory"])
    monkeypatch.setattr(hot_tasks, "get_settings", lambda: settings)
    send, prepare = Mock(), Mock()
    monkeypatch.setattr(hot_tasks.send_hot_delivery, "delay", send)
    monkeypatch.setattr(hot_tasks.prepare_hot_observations, "delay", prepare)
    hot_tasks.reconcile_hot_jobs.run()
    assert hot_tasks.reconcile_hot_deliveries.run() == 0
    send.assert_not_called()
    prepare.assert_called_once()


def test_ingest_failure_isolated_and_feed_receipts(hot_fixture):
    from app.services.news_pipeline import NewsPipelineService
    from app.services.news_rss import FeedFetchResult, NewsRssError

    f = hot_fixture
    rss = Mock()
    rss.fetch_feed_result.side_effect = [
        NewsRssError("upstream 429"),
        FeedFetchResult(entries=[], not_modified=True, etag="e", checked_at=f["now"]),
        FeedFetchResult(entries=[], not_modified=False, etag=None, checked_at=f["now"]),
    ]
    with f["factory"]() as session:
        result = NewsPipelineService(
            session, settings=f["settings"], rss_service=rss, connect_limiter=False
        ).ingest()
        rows = result["feed_results"]
        assert len(rows) == 3
        assert rows[0]["status"] == "failed"
        assert rows[0]["error_code"] == "rate_limited"
        assert rows[1]["status"] == "not_modified"
        assert rows[2]["status"] == "fetched"
        assert session.get(NewsFeed, f["feeds"][1]).last_success_at == f["now"]


def test_checkpoint_hourly_projection_and_scope_revocation(hot_fixture: dict[str, Any]) -> None:
    f = hot_fixture
    with f["factory"]() as session:
        # Freeze time and record real fixture observations, never fabricate runtime history.
        for step in range(124, -1, -1):
            moment = f["now"] - timedelta(minutes=15 * step)
            for feed in session.scalars(select(NewsFeed)):
                feed.last_success_at = moment
            session.flush()
            record_checkpoints(session, f["settings"], moment)
        session.commit()
        assert session.scalar(select(func.count()).select_from(HotFeedCheckpoint)) == 375
        snapshot = build_hot_ranking(session, f["feeds"][:2], f["settings"], now=f["now"])
        session.commit()
        assert snapshot.entries[0]["heat_index"] == "15.0"
        assert "summary" not in snapshot.entries[0]
        assert session.scalar(select(func.count()).select_from(HotEventHourly)) == 25
        detail = load_hot_event(session, f["event_id"], f["feeds"][:2], f["settings"], f["now"])
        assert detail is not None
        assert len(detail["reports"]) == 2
        assert all(point["complete"] for point in detail["hourly_points"])
        assert all(r["source_name"] != "合成来源3" for r in detail["reports"])
        private = load_hot_event(session, f["event_id"], [f["feeds"][0]], f["settings"], f["now"])
        assert private is not None
        assert all(point["heat_index"] is None for point in private["hourly_points"])


def test_hot_routes_authorization_and_actual_recompute(
    hot_fixture: dict[str, Any], aihot_redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.api.routes.hot as routes
    from app.workers.hot_tasks import build_hot_scope

    f = hot_fixture
    factory = f["factory"]

    def db() -> Any:
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = db
    monkeypatch.setattr(routes, "get_settings", lambda: f["settings"])
    monkeypatch.setattr(routes, "get_redis", lambda: aihot_redis)
    enqueue = Mock()
    monkeypatch.setattr(build_hot_scope, "delay", enqueue)
    try:
        with TestClient(app) as client:
            assert client.get("/api/member/hot").status_code == 401
            app.dependency_overrides[require_member] = lambda: MemberPrincipal(
                1, "student", "hot_self"
            )
            app.dependency_overrides[require_admin] = lambda: AdminPrincipal(None, "teacher")
            first = client.get("/api/member/hot")
            assert first.status_code == 202
            second = client.get("/api/member/hot")
            assert second.json()["job_id"] == first.json()["job_id"]
            assert enqueue.call_count == 1
            assert client.post("/api/member/hot/recompute").status_code == 403
            assert client.get("/api/member/hot/events/missing").status_code == 404
            with factory() as session:
                build_hot_ranking(session, f["feeds"][:2], f["settings"], now=f["now"])
                session.commit()
            listing = client.get("/api/member/hot")
            assert listing.status_code == 200
            assert listing.headers["cache-control"] == "private, no-store"
            assert listing.json()["entries"][0]["source_count"] == 2
            with factory() as session:
                pref = session.scalar(
                    select(MemberNewsFeedPref).where(MemberNewsFeedPref.feed_id == f["feeds"][1])
                )
                pref.enabled = False
                session.commit()
            assert client.get("/api/member/hot").status_code == 202
            detail = client.get("/api/member/hot/events/" + f["event_id"]).json()
            assert len(detail["reports"]) == 1
            assert all(point["heat_index"] is None for point in detail["hourly_points"])
            assert client.post("/api/admin/hot/recompute").status_code == 202
    finally:
        app.dependency_overrides.clear()


@pytest.mark.integration
def test_prepare_over_200_and_recovery_without_duplicate_observations(aihot_db):
    from datetime import UTC, datetime

    from sqlalchemy import func, select

    from app.core.config import Settings
    from app.db.models import HotObservation, NewsFeed, NewsItem
    from app.services.hot_projection import prepare_observations

    now = datetime.now(UTC)
    with aihot_db() as session:
        feed = NewsFeed(
            name="synthetic",
            url="https://example.org/rss",
            enabled=True,
            source_kind="official_rss",
        )
        session.add(feed)
        session.flush()
        for i in range(205):
            session.add(
                NewsItem(
                    feed_id=feed.id,
                    external_id=str(i),
                    title="Synthetic document " + str(i),
                    summary="Synthetic evidence long enough to classify as a news observation.",
                    url="https://example.org/item/" + str(i),
                    published_at=now,
                    content_hash=str(i).zfill(64),
                    raw={},
                )
            )
        session.commit()
        settings = Settings(_env_file=None, event_dedup_enabled=False)
        assert prepare_observations(session, settings, now, llm=object()) == 200
        session.commit()
        assert prepare_observations(session, settings, now, llm=object()) == 5
        session.commit()
        assert prepare_observations(session, settings, now, llm=object()) == 0
        assert session.scalar(select(func.count()).select_from(HotObservation)) == 205


@pytest.mark.integration
def test_precomputed_hot_p95_100_requests_10000_observations(
    aihot_db, aihot_redis, monkeypatch, tmp_path
):
    """PRD fixed workload; HTTP handlers/SQL are real, all data is synthetic."""
    import json
    import os
    import platform
    import time
    from datetime import UTC, datetime
    from pathlib import Path
    from uuid import uuid4

    import app.api.routes.hot as routes
    from app.core.config import Settings
    from app.db.models import ContentEvent, ContentFact, HotObservation, NewsFeed, NewsItem
    from app.services.hot_projection import build_hot_ranking

    now = datetime.now(UTC).replace(microsecond=0)
    settings = Settings(_env_file=None, event_dedup_enabled=False)
    events = [str(uuid4()) for _ in range(500)]
    facts = [str(uuid4()) for _ in events]
    with aihot_db() as session:
        for i in range(50):
            session.add(
                NewsFeed(
                    id=i + 1,
                    name="Synthetic " + str(i),
                    url="https://publisher" + str(i) + ".com/rss",
                    enabled=True,
                    source_kind="official_rss",
                    last_success_at=now,
                )
            )
        for eid in events:
            session.add(ContentEvent(id=eid, title="global non-display title"))
        session.flush()
        for eid, fid in zip(events, facts, strict=True):
            session.add(
                ContentFact(
                    id=fid,
                    event_id=eid,
                    fingerprint=fid.replace("-", "").ljust(64, "0"),
                    facts={},
                    rule_version="test",
                )
            )
        session.flush()
        for start in range(0, 10000, 500):
            items, observations = [], []
            for i in range(start, start + 500):
                feed = i % 50 + 1
                fact = facts[i // 20]
                content_hash = str(i).zfill(64)
                items.append(
                    dict(
                        id=i + 1,
                        feed_id=feed,
                        external_id=str(i),
                        title="Synthetic event " + str(i // 20),
                        summary=(
                            "Synthetic published evidence with enough content "
                            "for reproducible heat calculation."
                        ),
                        url="https://publisher" + str(feed - 1) + ".com/item/" + str(i),
                        published_at=now,
                        content_hash=content_hash,
                        hot_processed_hash=content_hash,
                        event_fact_id=fact,
                        raw={},
                    )
                )
                observations.append(
                    dict(
                        news_item_id=i + 1,
                        feed_id=feed,
                        fact_id=fact,
                        canonical_key=content_hash,
                        publisher_key="domain:publisher" + str(feed - 1) + ".com",
                        source_name="Synthetic " + str(feed),
                        source_at=now,
                        time_basis="published_at",
                        category="other",
                        content_hash=content_hash,
                        eligible=True,
                    )
                )
            session.execute(NewsItem.__table__.insert(), items)
            session.execute(HotObservation.__table__.insert(), observations)
        session.commit()
        snapshot = build_hot_ranking(session, list(range(1, 51)), settings, now=now)
        session.commit()
        event = snapshot.entries[0]["event_id"]

    def db():
        with aihot_db() as session:
            yield session

    app.dependency_overrides[get_db] = db
    app.dependency_overrides[require_admin] = lambda: AdminPrincipal(None, "perf")
    monkeypatch.setattr(routes, "get_settings", lambda: settings)
    monkeypatch.setattr(routes, "get_redis", lambda: aihot_redis)
    measured = {}
    # This benchmark is explicitly for an already generated projection at frozen T.
    # Wall-clock request timings must not expire its 60-second freshness during the run.
    import app.services.hot_projection as projection
    from app.workers.hot_tasks import build_hot_scope

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz is None else now.astimezone(tz)

    monkeypatch.setattr(routes, "datetime", FrozenDatetime)
    monkeypatch.setattr(projection, "datetime", FrozenDatetime)
    monkeypatch.setattr(
        build_hot_scope, "delay", Mock(side_effect=AssertionError("unexpected job"))
    )
    try:
        with TestClient(app) as client:
            for name, path in [
                ("ranking", "/api/admin/hot"),
                ("detail", "/api/admin/hot/events/" + event),
            ]:
                timings = []
                for _ in range(100):
                    begin = time.perf_counter()
                    response = client.get(path)
                    timings.append(time.perf_counter() - begin)
                    assert response.status_code == 200
                measured[name] = {
                    "requests": 100,
                    "p95_seconds": sorted(timings)[94],
                    "max_seconds": max(timings),
                }
                assert measured[name]["p95_seconds"] <= 1
        output = (
            Path(os.environ["AIHOT_ACCEPTANCE_OUTPUT"])
            if os.environ.get("AIHOT_ACCEPTANCE_OUTPUT")
            else Path(__file__).resolve().parents[3] / ".tmp-quality" / "acceptance"
        )
        output.mkdir(parents=True, exist_ok=True)
        payload = {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "database": "isolated PostgreSQL16 Docker",
            "redis": "isolated Redis7 Docker",
            "observations": 10000,
            "events": 500,
            "feeds": 50,
            "results": measured,
        }
        (output / "hot-performance.json").write_text(
            json.dumps(payload, indent=2), encoding="utf-8"
        )
        print(json.dumps(payload))
    finally:
        app.dependency_overrides.clear()


def test_scope_concurrency_and_more_than_100_active_scopes(hot_fixture, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from uuid import uuid4

    from app.db.models import HotRankingSnapshot
    from app.services.hot_rankings import rule_fingerprint, scope_hash
    from app.workers import hot_tasks

    f = hot_fixture

    def build(_):
        with f["factory"]() as session:
            snapshot = build_hot_ranking(session, f["feeds"][:2], f["settings"], now=f["now"])
            session.commit()
            return snapshot.id

    with ThreadPoolExecutor(max_workers=6) as pool:
        ids = list(pool.map(build, range(6)))
    assert len(set(ids)) == 1
    with f["factory"]() as session:
        existing = session.get(HotRankingSnapshot, ids[0])
        for i in range(102):
            session.add(
                HotRankingSnapshot(
                    id=str(uuid4()),
                    scope_hash=scope_hash(f["feeds"][:2], "all", "synthetic-" + str(i)),
                    feed_ids=f["feeds"][:2],
                    filter={"category": "all", "q": "synthetic-" + str(i)},
                    slot_at=f["now"],
                    computed_at=f["now"],
                    rule_fingerprint=rule_fingerprint(f["settings"].hot_publisher_aliases),
                    input_version=existing.input_version,
                    entries=[],
                    coverage={},
                    status="complete",
                )
            )
        session.commit()
    monkeypatch.setattr(hot_tasks, "SessionLocal", f["factory"])
    monkeypatch.setattr(hot_tasks, "get_settings", lambda: f["settings"])
    assert hot_tasks.refresh_hot_rankings.run() >= 103
