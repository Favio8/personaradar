"""Entry-point regressions for explicit focus, owned search and scoped material origins."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.db.models import (
    JobRun,
    MemberBookmark,
    MemberProfile,
    NewsFeed,
    NewsItem,
    NewsMatch,
    NewsPushLog,
    Paper,
)
from app.db.models_lab_directions import LabDirection, LabDirectionMaterial
from app.db.models_libraries import LabDirectionMembership
from app.db.models_research_updates import MaterialRecommendationCandidate, MemberCurrentFocus
from app.schemas.llm import NewsAnalysis
from app.services.material_candidates import (
    material_hash,
    news_candidate_allowed,
    paper_candidate_allowed,
)
from app.services.news_pipeline import NewsPipelineService
from app.services.news_relevance import qualify_news
from app.services.pipeline import to_member_context
from app.services.profile_learning import record_feedback_event, update_inferred_profile
from app.workers import research_tasks
from tests.test_member_library_checks import LibraryDriver, library  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
def updates(
    library: LibraryDriver,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> LibraryDriver:
    library.config.member_paper_search_enabled = True
    library.config.material_candidates_enabled = True
    library.config.paper_discovery_enabled = True
    monkeypatch.setattr("app.api.routes.research_updates.get_settings", lambda: library.config)
    monkeypatch.setattr("app.workers.research_tasks.get_settings", lambda: library.config)
    monkeypatch.setattr("app.workers.research_tasks.SessionLocal", library.factory)
    monkeypatch.setattr("app.api.routes.research_updates.dispatch_research_job", lambda _: False)
    return library


def create_material(
    driver: LibraryDriver, kind: str = "blog", direction_id: int | None = None
) -> int:
    with driver.factory() as session:
        direction = session.get(LabDirection, direction_id or driver.direction)
        direction.owner_account_id = driver.accounts[0]
        material = LabDirectionMaterial(
            direction_id=direction.id,
            kind=kind,
            title="Event camera research material",
            source_kind="manual",
            dedupe_key=str(uuid4()),
            processing_status="ready",
            ai_status="skipped",
            excerpt=(
                "Event camera research describes robust vision, "
                "experiments and reusable resources. "
            )
            * 3,
            url="https://example.org/material",
            contributed_by_account_id=driver.accounts[0],
            year=2019,
        )
        session.add(material)
        session.commit()
        return material.id


def candidate_command(
    driver: LibraryDriver,
    material_id: int,
    *,
    method: str = "POST",
    key: str | None = None,
    generation: int = 0,
    person: int = 0,
) -> Any:
    with driver.factory() as session:
        material = session.get(LabDirectionMaterial, material_id)
        path = f"/lab-directions/{material.direction_id}/materials/{material.id}/candidate"
        version = material.updated_at.isoformat()
    return driver.member(
        method,
        path,
        person=person,
        json={
            "request_key": key or str(uuid4()),
            "expected_revision": generation,
            "expected_material_updated_at": version,
        },
    )


def test_explicit_focus_idempotency_expiry_and_learning_coexist(updates: LibraryDriver) -> None:
    command = {
        "keywords": ["diffusion-focus", "diffusion-focus"],
        "expected_revision": 0,
        "request_key": str(uuid4()),
    }
    first = updates.member("PUT", "/current-focus", json=command)
    assert first.status_code == 200, first.text
    assert first.json()["keywords"] == ["diffusion-focus"]
    assert updates.member("PUT", "/current-focus", json=command).json() == first.json()
    assert (
        updates.member("PUT", "/current-focus", json={**command, "keywords": ["other"]}).status_code
        == 409
    )
    with updates.factory() as session:
        profile = session.get(MemberProfile, updates.profiles[0])
        original = profile.research_direction
        record_feedback_event(session, profile.id, updates.paper, "interested", ["feedback-topic"])
        session.flush()
        update_inferred_profile(session, profile.id)
        session.commit()
        assert profile.research_direction == original
        assert "diffusion-focus" in to_member_context(profile, session, updates.config).keywords
        row = session.get(MemberCurrentFocus, profile.id)
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()
        assert "diffusion-focus" not in to_member_context(profile, session, updates.config).keywords
    assert updates.member("GET", "/current-focus").json()["active"] is False
    clear = updates.member(
        "DELETE",
        "/current-focus",
        json={"keywords": [], "expected_revision": 1, "request_key": str(uuid4())},
    )
    assert clear.status_code == 200 and clear.json()["revision"] == 2


def test_focus_concurrent_versions(updates: LibraryDriver) -> None:
    def save(index: int) -> int:
        return updates.member(
            "PUT",
            "/current-focus",
            json={
                "keywords": [f"focus-{index}"],
                "expected_revision": 0,
                "request_key": str(uuid4()),
            },
        ).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(save, range(4)))
    assert statuses.count(200) == 1 and statuses.count(409) == 3


def test_library_search_owner_scope_boolean_and_new_bookmark(updates: LibraryDriver) -> None:
    with updates.factory() as session:
        paper = Paper(
            source="arxiv",
            external_id="new-search-only",
            title="Camera SLAM",
            abstract="Event camera SLAM experiments",
            authors=[],
            url="https://example.org/new",
            categories=[],
            published_at=datetime.now(UTC),
        )
        session.add(paper)
        session.commit()
        paper_id = paper.id
    values = {
        "keywords": ["camera", "SLAM"],
        "match_mode": "all",
        "mode": "library",
        "request_key": str(uuid4()),
    }
    start = updates.member("POST", "/paper-searches", json=values)
    assert start.status_code == 202, start.text
    job_id = start.json()["id"]
    assert updates.member("POST", "/paper-searches", json=values).json()["id"] == job_id
    assert (
        updates.member(
            "POST", "/paper-searches", json={**values, "keywords": ["other"]}
        ).status_code
        == 409
    )
    research_tasks.run_member_paper_search.run(job_id)
    result = updates.member("GET", f"/paper-searches/{job_id}").json()
    assert result["status"] == "completed" and result["total"] == 1
    assert result["items"][0]["id"] == paper_id
    assert updates.member("GET", f"/paper-searches/{job_id}", person=1).status_code == 404
    assert updates.member("POST", f"/paper-searches/{job_id}/retry", person=1).status_code == 404
    assert updates.member("PUT", f"/bookmarks/{paper_id}").status_code == 200
    assert updates.member("PUT", f"/bookmarks/{paper_id}", person=1).status_code == 404
    assert updates.member("GET", "/current-focus").json()["active"] is False
    values.update(match_mode="any", request_key=str(uuid4()))
    second = updates.member("POST", "/paper-searches", json=values).json()["id"]
    research_tasks.run_member_paper_search.run(second)
    assert updates.member("GET", f"/paper-searches/{second}").json()["total"] == 2
    with updates.factory() as session:
        assert session.scalar(select(func.count()).select_from(MemberBookmark)) == 1


def test_online_partial_failure_retry_and_cross_source_identity(
    updates: LibraryDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.sources.base import PaperCandidate

    failed = [True]

    def provider(
        session: Any, settings: Any, source: str, groups: Any, mode: str, *, year: int | None = None
    ) -> Any:
        if source == "openalex" and failed[0]:
            raise TimeoutError("synthetic")
        from app.services.member_paper_search import ProviderSearchResult

        return ProviderSearchResult(
            [
                PaperCandidate(
                    source=source,
                    external_id=source + "-search",
                    doi="10.1234/identity-test",
                    title="Event camera SLAM",
                    abstract="Event camera SLAM",
                    authors=["A"],
                    url="https://example.org/shared",
                    published_at=datetime.now(UTC),
                )
            ]
        )

    monkeypatch.setattr("app.services.member_paper_search.search_provider", provider)
    monkeypatch.setattr(
        "app.services.member_paper_search.normalize_keywords",
        lambda words, _: [[word] for word in words],
    )
    start = updates.member(
        "POST",
        "/paper-searches",
        json={
            "keywords": ["camera"],
            "mode": "online",
            "sources": ["arxiv", "openalex"],
            "request_key": str(uuid4()),
        },
    )
    assert start.status_code == 202, start.text
    job_id = start.json()["id"]
    research_tasks.run_member_paper_search.run(job_id)
    result = updates.member("GET", f"/paper-searches/{job_id}").json()
    assert result["status"] == "completed" and result["total"] == 1
    assert any(row["status"] == "failed" for row in result["diagnostics"])
    failed[0] = False
    assert updates.member("POST", f"/paper-searches/{job_id}/retry").status_code == 202
    research_tasks.run_member_paper_search.run(job_id)
    result = updates.member("GET", f"/paper-searches/{job_id}").json()
    assert result["total"] == 1
    with updates.factory() as session:
        assert (
            session.scalar(select(func.count(Paper.id)).where(Paper.doi == "10.1234/identity-test"))
            == 1
        )


@pytest.mark.parametrize("kind", ["blog", "news"])
def test_manual_news_permissions_scope_and_rss_isolation(updates: LibraryDriver, kind: str) -> None:
    material_id = create_material(updates, kind)
    assert candidate_command(updates, material_id, person=1).status_code == 403
    key = str(uuid4())
    first = candidate_command(updates, material_id, key=key)
    assert first.status_code == 202, first.text
    assert candidate_command(updates, material_id, key=key).json()["id"] == first.json()["id"]
    research_tasks.run_material_candidate.run(first.json()["job_id"])
    with updates.factory() as session:
        origin = session.get(MaterialRecommendationCandidate, first.json()["id"])
        item = session.get(NewsItem, origin.news_item_id)
        assert origin.status == "ready" and item.raw["original_year"] == 2019
        owner, other = [session.get(MemberProfile, value) for value in updates.profiles]
        assert news_candidate_allowed(session, item, owner, updates.config)
        assert not news_candidate_allowed(session, item, other, updates.config)
        membership = LabDirectionMembership(
            direction_id=updates.direction, account_id=updates.accounts[1]
        )
        session.add(membership)
        session.commit()
        assert news_candidate_allowed(session, item, other, updates.config)
        membership.active = False
        session.commit()
        assert not news_candidate_allowed(session, item, other, updates.config)
        receipt = NewsPushLog(
            chat_id="a",
            news_item_id=item.id,
            status="success",
            pushed_to_open_ids=[owner.open_id],
            pushed_at=datetime.now(UTC),
        )
        session.add(receipt)
        session.commit()
        assert not news_candidate_allowed(session, item, owner, updates.config)
        receipt.status, receipt.pushed_to_open_ids = "failed", []
        session.commit()
        assert news_candidate_allowed(session, item, owner, updates.config)
        rss = Mock()
        NewsPipelineService(
            session, settings=updates.config, rss_service=rss, connect_limiter=False
        ).ingest()
        rss.fetch.assert_not_called()
    withdrawn = candidate_command(updates, material_id, method="DELETE", generation=1)
    assert withdrawn.status_code == 200 and withdrawn.json()["status"] == "withdrawn"
    with updates.factory() as session:
        item = session.scalar(select(NewsItem))
        assert not news_candidate_allowed(
            session, item, session.get(MemberProfile, updates.profiles[0]), updates.config
        )


def test_candidate_material_version_and_archival(updates: LibraryDriver) -> None:
    material_id = create_material(updates)
    with updates.factory() as session:
        material = session.get(LabDirectionMaterial, material_id)
        old_version = material.updated_at.isoformat()
        material.updated_at = datetime.now(UTC)
        material.excerpt += " Changed content."
        session.commit()
    path = f"/lab-directions/{updates.direction}/materials/{material_id}/candidate"
    stale = updates.member(
        "POST",
        path,
        json={
            "request_key": str(uuid4()),
            "expected_revision": 0,
            "expected_material_updated_at": old_version,
        },
    )
    assert stale.status_code == 409
    first = candidate_command(updates, material_id)
    research_tasks.run_material_candidate.run(first.json()["job_id"])
    with updates.factory() as session:
        origin = session.get(MaterialRecommendationCandidate, first.json()["id"])
        assert origin.content_hash == material_hash(session.get(LabDirectionMaterial, material_id))
        item = session.get(NewsItem, origin.news_item_id)
        direction = session.get(LabDirection, updates.direction)
        direction.status = "archived"
        session.commit()
        assert not news_candidate_allowed(
            session, item, session.get(MemberProfile, updates.profiles[0]), updates.config
        )


def test_manual_paper_scope_and_identity(
    updates: LibraryDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.paper_ingestion import persist_candidate
    from app.services.sources.base import PaperCandidate

    def resolve(session: Any, material: Any, settings: Any) -> Paper:
        return persist_candidate(
            session,
            PaperCandidate(
                source="arxiv",
                external_id="2411.01234",
                title="Event camera paper",
                abstract="Event camera research",
                authors=["A"],
                url="https://arxiv.org/abs/2411.01234",
                published_at=datetime.now(UTC),
            ),
            manual_origin=True,
        )

    monkeypatch.setattr("app.services.material_candidates._resolve_material_paper", resolve)
    material_id = create_material(updates, "paper")
    first = candidate_command(updates, material_id)
    research_tasks.run_material_candidate.run(first.json()["job_id"])
    with updates.factory() as session:
        origin = session.get(MaterialRecommendationCandidate, first.json()["id"])
        assert origin.status == "ready"
        paper = session.get(Paper, origin.paper_id)
        assert paper.raw["manual_only"] is True
        assert paper_candidate_allowed(
            session, paper, session.get(MemberProfile, updates.profiles[0]), updates.config
        )
        assert not paper_candidate_allowed(
            session, paper, session.get(MemberProfile, updates.profiles[1]), updates.config
        )
        assert (
            session.scalar(
                select(func.count(JobRun.id)).where(JobRun.kind == "material_paper_analysis")
            )
            == 2
        )
        from app.schemas.llm import PaperAnalysis
        from app.services.pipeline import PipelineService

        analysis_job = session.scalar(
            select(JobRun).where(JobRun.kind == "material_paper_analysis")
        )
        service = PipelineService.__new__(PipelineService)
        service._session, service._settings = session, updates.config
        service._cancel_check = lambda: False
        service._llm = Mock()
        service._llm.analyze_paper.return_value = PaperAnalysis(summary_zh="Synthetic", matches=[])
        monkeypatch.setattr("app.services.pipeline.lexical_score", lambda *args: 0)
        assert service.analyze_personalized_paper(analysis_job, paper.id)["status"] == "completed"
        service._llm.analyze_paper.assert_called_once()


@pytest.mark.parametrize("score,expected", [(59, False), (60, True)])
@pytest.mark.parametrize("lab_enabled", [False, True])
def test_news_raw_gate_all_members_and_follow_boost(
    updates: LibraryDriver, score: int, expected: bool, lab_enabled: bool
) -> None:
    updates.config.lab_recommendations_enabled = lab_enabled
    with updates.factory() as session:
        feed = NewsFeed(name="test", url="https://example.org/rss", source_kind="official_rss")
        session.add(feed)
        session.flush()
        item = NewsItem(
            feed_id=feed.id,
            external_id="gate",
            title="Event camera",
            summary="Research evidence",
            url="https://example.org/gate",
            published_at=datetime.now(UTC),
        )
        session.add(item)
        session.commit()
        profile = session.get(MemberProfile, updates.profiles[0])
        llm = Mock()
        llm.analyze_news.return_value = NewsAnalysis.model_validate(
            {
                "summary_zh": "摘要",
                "matches": [
                    {"member_profile_id": profile.id, "score": score, "reason": "有效原始依据"}
                ],
            }
        )
        service = NewsPipelineService(
            session, settings=updates.config, llm=llm, connect_limiter=False
        )
        scored = service._score_items([(item, feed)], [profile])
        session.commit()
        assert bool(service._select_group(scored)) is expected
        assert bool(service._select_for_member(scored, profile.open_id, {item.id})) is expected
        match = session.scalar(select(NewsMatch).where(NewsMatch.news_item_id == item.id))
        match.score += 15
        session.commit()
        assert (
            qualify_news(session, updates.config, profile, item, match.combined_evidence)[0]
            is expected
        )
        assert bool(service._items_from_ids([item.id], "a", open_id=profile.open_id)) is expected


def test_provider_plain_queries_and_year(
    updates: LibraryDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.member_paper_search import search_provider

    calls = []

    def search(self: Any, query: str, maximum: int, *, year: int | None = None) -> list[Any]:
        calls.append((query, year))
        if query == "SLAM":
            raise TimeoutError("synthetic")
        return []

    monkeypatch.setattr(
        "app.services.sources.semantic_scholar.SemanticScholarSource.search", search
    )
    monkeypatch.setattr(
        "app.services.member_paper_search.cached_query", lambda session, key, fetch, **kw: fetch()
    )
    with updates.factory() as session:
        result = search_provider(
            session,
            updates.config,
            "semantic_scholar",
            [["event-camera"], ["SLAM"]],
            "any",
            year=2020,
        )
        assert calls == [("event camera", 2020), ("SLAM", 2020)]
        assert not result.complete and result.errors == ["TimeoutError"]


def test_shared_material_news_origins_and_review_read_permissions(updates: LibraryDriver) -> None:
    from app.services.material_candidates import review_source_visible

    first_material = create_material(updates)
    with updates.factory() as session:
        direction = LabDirection(
            name="Second direction",
            name_key="second",
            description="Other research",
            status="active",
            profile_status="pending",
            owner_account_id=updates.accounts[1],
        )
        session.add(direction)
        session.commit()
        second_direction = direction.id
    second_material = create_material(updates, direction_id=second_direction)
    one = candidate_command(updates, first_material).json()
    two = candidate_command(updates, second_material).json()
    research_tasks.run_material_candidate.run(one["job_id"])
    research_tasks.run_material_candidate.run(two["job_id"])
    with updates.factory() as session:
        origins = [
            session.get(MaterialRecommendationCandidate, value["id"]) for value in [one, two]
        ]
        assert origins[0].news_item_id == origins[1].news_item_id
        item = session.get(NewsItem, origins[0].news_item_id)
        # Both directions currently have the same owner; an independent second origin survives.
        origins[0].status = "withdrawn"
        session.commit()
        assert news_candidate_allowed(
            session, item, session.get(MemberProfile, updates.profiles[0]), updates.config
        )
        usage = {
            "material_sources": [
                {"id": origin.id, "content_hash": origin.content_hash} for origin in origins
            ]
        }
        assert review_source_visible(session, usage, updates.accounts[1])
        direction = session.get(LabDirection, second_direction)
        direction.status = "archived"
        session.commit()
        assert not news_candidate_allowed(
            session, item, session.get(MemberProfile, updates.profiles[0]), updates.config
        )
        assert not review_source_visible(session, usage, updates.accounts[1])


def test_queued_withdrawal_and_feature_gate(updates: LibraryDriver) -> None:
    material_id = create_material(updates)
    first = candidate_command(updates, material_id).json()
    assert candidate_command(updates, material_id, method="DELETE", generation=1).status_code == 200
    assert research_tasks.run_material_candidate.run(first["job_id"])["status"] == "superseded"
    with updates.factory() as session:
        assert session.scalar(select(func.count(NewsItem.id))) == 0
    updates.config.member_paper_search_enabled = False
    assert updates.member("GET", "/paper-searches/options").status_code == 403
    assert (
        updates.member(
            "PUT", "/current-focus", json={"keywords": ["camera"], "request_key": str(uuid4())}
        ).status_code
        == 403
    )


def test_library_literal_wildcard(updates: LibraryDriver) -> None:
    started = updates.member(
        "POST",
        "/paper-searches",
        json={
            "keywords": ["%"],
            "mode": "library",
            "request_key": str(uuid4()),
        },
    ).json()
    research_tasks.run_member_paper_search.run(started["id"])
    assert updates.member("GET", f"/paper-searches/{started['id']}").json()["total"] == 0


def test_delivery_uses_valid_branch_and_snapshot(updates: LibraryDriver) -> None:
    from app.services.combined_recommendations import delivery_result, fingerprint

    with updates.factory() as session:
        profile = session.get(MemberProfile, updates.profiles[0])
        context = to_member_context(profile, session, updates.config)
        evidence = {
            "personal_score": 61,
            "personal_reason": "Current personal evidence",
            "personal_hash": fingerprint(context, personal=True),
            "lab_hits": [{"direction_id": 99999, "score": 99, "name": "Stale direction"}],
        }
        valid, reason, score = delivery_result(
            session, updates.config, profile, "camera", evidence, 60
        )
        assert valid and score == 61 and reason == "Current personal evidence"


def test_sent_news_history_preserves_qualification(updates: LibraryDriver) -> None:
    from app.services.combined_recommendations import fingerprint
    from app.services.news_relevance import POLICY_VERSION, news_input_hash

    with updates.factory() as session:
        profile = session.get(MemberProfile, updates.profiles[0])
        context = to_member_context(profile, session, updates.config)
        feed = NewsFeed(name="snapshot", url="https://example.org/snapshot/rss", enabled=True)
        session.add(feed)
        session.flush()
        item = NewsItem(
            feed_id=feed.id,
            external_id="snapshot",
            title="Event camera",
            summary="Event camera research",
            url="https://example.org/snapshot",
            published_at=datetime.now(UTC),
        )
        session.add(item)
        session.flush()
        match = NewsMatch(
            news_item_id=item.id,
            member_profile_id=profile.id,
            score=71,
            reason="Original evidence",
            matched_keywords=["camera"],
            combined_evidence={
                "personal_score": 61,
                "personal_reason": "Original evidence",
                "personal_hash": fingerprint(context, personal=True),
                "context_hash": fingerprint(context),
                "lab_hits": [],
                "relevance_check": {
                    "policy": POLICY_VERSION,
                    "content_hash": news_input_hash(item),
                },
            },
        )
        session.add(match)
        session.commit()
        service = NewsPipelineService(session, settings=updates.config, connect_limiter=False)
        items = service._items_from_ids([item.id], "a", open_id=profile.open_id)
        assert len(items) == 1 and items[0].members[0].score == 61
        log = NewsPushLog(
            chat_id="a",
            news_item_id=item.id,
            status="success",
            pushed_to_open_ids=[profile.open_id],
            pushed_at=datetime.now(UTC),
            presentation=service._presentations(items)[str(item.id)],
        )
        session.add(log)
        match.score, match.reason = 99, "Changed later"
        session.commit()
    result = updates.member("GET", "/news").json()
    assert result["items"][0]["score"] == 61
    assert result["items"][0]["reason"] == "Original evidence"
    assert result["items"][0]["qualification_recorded"]
