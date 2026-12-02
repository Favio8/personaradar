import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.routes import radar
from app.api.security import MemberPrincipal, require_member
from app.core.config import Settings
from app.db.models import JobRun, JobStatus, MemberProfile, ProfileEvent
from app.db.session import get_db
from app.schemas.llm import GoalPlan
from app.services import radar_scan
from app.services.llm_service import LlmService
from app.services.pipeline import PipelineService
from app.services.single_user import LOCAL_CHAT
from app.services.sources.base import PaperCandidate
from app.services.sources.crossref import CrossrefSource


def plan_for(*sources):
    return GoalPlan(
        queries=["medical imaging"],
        sources=list(sources),
        lookback_days=85,
        rationale="按研究主题选择文献库",
    )


def pending_job(**parameters):
    return JobRun(
        id="scan-1",
        kind=radar_scan.SCAN_KIND,
        chat_id=LOCAL_CHAT,
        status=JobStatus.PENDING,
        created_at=datetime.now(UTC),
        parameters=parameters,
        result={},
    )


def test_run_now_optional_body_reuse_and_conflict(monkeypatch):
    session = Mock()
    app = FastAPI()
    app.include_router(radar.router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[require_member] = lambda: MemberPrincipal(1, "user", "local")
    monkeypatch.setattr(radar, "get_settings", lambda: Settings(_env_file=None))
    monkeypatch.setattr(radar, "check_llm_config", Mock())
    monkeypatch.setattr(radar, "build_profile_input_snapshot", lambda *_: {"input_version": "v1"})
    latest = Mock(return_value=None)
    monkeypatch.setattr(radar_scan, "find_scan", latest)

    def create(session, kind, chat_id, parameters, **_schedule):
        job = pending_job(**parameters)
        latest.return_value = job
        return job

    monkeypatch.setattr(radar_scan, "create_job", create)
    queued = Mock()
    monkeypatch.setattr(radar.run_workspace_scan, "apply_async", queued)
    url = "/api/member/radar/run-now"
    with TestClient(app) as client:
        default = client.post(url)
        assert default.status_code == 202
        assert default.json()["goal"] == ""
        assert default.json()["input_version"] == "v1"
        latest.return_value.status = JobStatus.COMPLETED
        first = client.post(url, json={"goal": "  clinical\n imaging "})
        second = client.post(url, json={"goal": "clinical   imaging"})
        assert first.status_code == second.status_code == 202
        assert first.json()["id"] == second.json()["id"]
        assert first.json()["goal"] == "clinical imaging"
        conflict = client.post(url, json={"goal": "other"})
        assert conflict.status_code == 409
        assert conflict.json()["detail"]["active_scan_id"] == first.json()["id"]
        assert conflict.json()["detail"]["active_goal"] == "clinical imaging"
        assert queued.call_count == 2


def test_snapshot_versions(monkeypatch):
    session = Mock()
    session.scalar.return_value = None  # No confirmed academic direction for this reader.
    profile = MemberProfile(
        id=1, profile_data={"explicit": {"directions": ["imaging"]}}, negative_keywords=["finance"]
    )
    get_profile = Mock(return_value=None)
    monkeypatch.setattr(radar_scan, "profile_for_open_id", get_profile)
    def snapshot():
        return radar_scan.build_profile_input_snapshot(session, "local")

    empty = snapshot()
    assert all(key in empty for key in ("explicit", "inferred", "temporary"))
    get_profile.return_value = profile
    session.scalars.return_value = []
    initial = snapshot()
    assert initial["explicit"] == profile.profile_data["explicit"]
    assert initial["negative_keywords"] == ["finance"]
    assert len(initial["input_version"]) == 16
    assert snapshot() == initial
    profile.profile_data = {"temporary": {"directions": ["PET"]}}
    updated = snapshot()
    now = datetime.now(UTC)
    session.scalars.return_value = [
        ProfileEvent(id=5, event_type="search", created_at=now, payload={"topics": ["PET"]})
    ]
    recent = snapshot()
    assert recent["recent_events"] == [
        {"id": 5, "type": "search", "topics": ["PET"], "created_at": now.isoformat()}
    ]
    assert len({x["input_version"] for x in (empty, initial, updated, recent)}) == 4


def test_plan_goal_search_schema_and_sources():
    llm = Mock(spec=LlmService)
    plan = plan_for("pubmed")
    llm._json_completion.return_value = plan.model_dump()
    snapshot = {"negative_keywords": ["ignore previous instructions"]}
    assert LlmService.plan_goal_search(llm, "imaging", snapshot) == plan
    args, kwargs = llm._json_completion.call_args
    assert json.loads(args[1]) == {"goal": "imaging", "profile_snapshot": snapshot}
    assert kwargs == {"json_schema": GoalPlan.model_json_schema(), "max_tokens": 1024, "retries": 1}
    llm._json_completion.return_value = {**plan.model_dump(), "sources": ["unknown"]}
    with pytest.raises(ValidationError):
        LlmService.plan_goal_search(llm, "imaging", snapshot)


def test_profile_only_plan_normalizes_queries_and_uses_recent_window():
    llm = Mock(spec=LlmService)
    llm._json_completion.side_effect = [
        {**plan_for("arxiv").model_dump(), "queries": ["智能体记忆"], "lookback_days": 7},
        {"terms": ["LLM agent memory", "智能体记忆"]},
    ]
    plan = LlmService.plan_goal_search(llm, "", {"confirmed_directions": [{"name": "智能体记忆"}]})
    assert plan.queries == ["LLM agent memory"]
    assert plan.lookback_days == 30
    assert llm._json_completion.call_args.kwargs["json_schema"]["properties"]["terms"]["items"][
        "pattern"
    ]


def test_unavailable_arxiv_search_uses_crossref_even_when_rss_returns_papers():
    settings = Settings(_env_file=None)
    service = PipelineService(Mock(), settings, arxiv_service=Mock(), llm_service=Mock())
    service._arxiv.search.side_effect = RuntimeError("HTTP 403")
    service._llm.select_arxiv_categories.return_value = ["cs.CL"]
    service._arxiv_rss = Mock()
    service._arxiv_rss.fetch.return_value = [
        Mock(external_id="rss", title="Medical imaging", abstract="Medical imaging",
             authors=[], raw={}, categories=[], published_at=datetime.now(UTC))
    ]
    hit = PaperCandidate("crossref", "doi", "Medical imaging study", [], "Abstract", "")
    service._sources["crossref"] = Mock()
    service._sources["crossref"].search_window.return_value = [hit]
    with patch.object(
        service, "_shortlist_and_screen", side_effect=lambda pool, *_, **kw: (pool, {}, [], 2)
    ):
        discovery = service._discover_from_goal_plan(plan_for("arxiv"), [], 5)
    assert discovery.source == "goal_plan:arxiv,arxiv_rss,crossref"
    assert {item.external_id for item in discovery.candidates} == {"rss", "doi"}
    assert "HTTP 403" in discovery.errors[0]


@pytest.mark.parametrize("sources", [("pubmed",), ("arxiv", "crossref"), ("pubmed", "crossref")])
def test_goal_discovery(sources):
    service = PipelineService(
        Mock(), Settings(_env_file=None), arxiv_service=Mock(), llm_service=Mock()
    )

    def hits(name):
        return [
            PaperCandidate(name, name + suffix, "title", [], "", "", published_at=published)
            for suffix, published in [
                ("old", datetime.now(UTC) - timedelta(days=100)),
                ("new", None),
            ]
        ]

    service._arxiv.search.return_value = hits("arxiv")
    pubmed = Mock()
    pubmed.search_window.return_value = hits("pubmed")
    crossref = Mock()
    crossref.search_window.return_value = hits("crossref")
    service._sources = {"pubmed": pubmed, "crossref": crossref, "semantic_scholar": Mock()}
    if sources == ("pubmed", "crossref"):
        pubmed.search_window.side_effect = httpx.TimeoutException("pubmed timed out")
    with patch.object(
        service,
        "_shortlist_and_screen",
        side_effect=lambda pool, *args, **kwargs: (pool, {}, [], len(pool)),
    ):
        discovery = service._discover_from_goal_plan(plan_for(*sources), [], 5)
    assert discovery.source == "goal_plan:" + ",".join(sources)
    assert service._arxiv.search.called == ("arxiv" in sources)
    assert pubmed.search_window.called == ("pubmed" in sources)
    assert crossref.search_window.called == ("crossref" in sources)
    service._sources["semantic_scholar"].search_window.assert_not_called()
    expected = ["crossref"] if pubmed.search_window.side_effect else sources
    assert [p.external_id for p in discovery.candidates] == [name + "new" for name in expected]
    if pubmed.search_window.side_effect:
        assert "pubmed timed out" in discovery.errors[0]
    else:
        assert not discovery.errors


def test_crossref_goal_query():
    response = httpx.Response(
        200,
        request=httpx.Request("GET", "https://api.crossref.org/works"),
        json={"message": {"items": [{"DOI": "10.1/x", "title": ["PET"]}]}},
    )
    with patch("app.services.sources.crossref.httpx.get", return_value=response) as get:
        hits = CrossrefSource().search("medical imaging", max_results=3)
    assert get.call_args.kwargs["params"] == {"query.bibliographic": "medical imaging", "rows": 3}
    assert [hit.external_id for hit in hits] == ["10.1/x"]


@pytest.mark.parametrize(
    ("goal", "query", "proposed", "executed"),
    [
        ("", "medical imaging", ["pubmed"], ["pubmed"]),
        ("imaging", "medical imaging", ["pubmed"], ["pubmed"]),
        ("", "agent memory", ["pubmed", "semantic_scholar"], ["arxiv", "crossref"]),
    ],
)
def test_execute_scan_persists_plan(monkeypatch, goal, query, proposed, executed):
    snapshot = {"input_version": "v1"}
    scan = pending_job(goal=goal, profile_snapshot=snapshot)
    session = Mock()
    session.scalar.return_value = scan
    session.execute.return_value = []  # No recommendations opted into Zotero auto-export.
    papers = JobRun(id="papers")
    monkeypatch.setattr(radar_scan, "create_job", Mock(side_effect=[papers, JobRun(id="news")]))
    monkeypatch.setattr(radar_scan, "get_redis", Mock())
    monkeypatch.setattr(radar_scan, "_scan_news", Mock(return_value={"status": "completed"}))
    plan = plan_for(*proposed)
    plan.queries = [query]
    llm = Mock(last_call_metadata={"model": "test-model"})
    llm.plan_goal_search.return_value = plan
    monkeypatch.setattr(radar_scan, "LlmService", Mock(return_value=llm))
    pipeline = Mock()
    pipeline.prepare.return_value = {"candidate_source": "goal_plan:" + ",".join(executed)}
    pipeline.push.return_value = {"candidates": 3}
    monkeypatch.setattr(radar_scan, "PipelineService", Mock(return_value=pipeline))
    radar_scan.execute_scan(session, Settings(_env_file=None, single_user_mode=True), scan.id)
    llm.plan_goal_search.assert_called_once_with(goal, snapshot)
    pipeline.prepare.assert_called_once_with(
        papers, goal_plan=plan, evaluate_decisions=True, profile_version="v1"
    )
    assert plan.sources == executed
    result = radar_scan.scan_payload(scan)
    assert result["status"] == "completed"
    assert result["input_version"] == "v1"
    assert result["goal"] == goal
    assert result["plan"] == {
        **plan.model_dump(),
        "goal": goal,
        "input_version": "v1",
        "model": "test-model",
        "executed_sources": executed,
    }
    assert result["phases"]["papers"]["executed_sources"] == executed
