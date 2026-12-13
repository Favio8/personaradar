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
from app.schemas.llm import GoalPlan, SearchRevision
from app.services import radar_scan
from app.services.arxiv_service import ArxivPaper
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
    monkeypatch.setattr(
        radar_scan,
        "find_in_flight_scan",
        lambda *_a, **_kw: (
            latest.return_value
            if latest.return_value is not None
            and radar_scan.scan_status(latest.return_value) in radar_scan.IN_FLIGHT_SCAN_STATES
            else None
        ),
    )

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


def test_prepared_scheduled_scan_does_not_block_manual_scan_with_or_without_goal(monkeypatch):
    session = Mock()
    future_slot = datetime.now(UTC) + timedelta(minutes=20)
    prepared = JobRun(
        id="scheduled-prepared",
        kind=radar_scan.SCAN_KIND,
        chat_id="local_workspace",
        status=JobStatus.RUNNING,
        scheduled_for=future_slot,
        parameters={"owner_account_id": 1, "goal": "", "include_news": False},
        result={"papers": {"status": "prepared"}},
        created_at=datetime.now(UTC) - timedelta(minutes=10),
        started_at=datetime.now(UTC) - timedelta(minutes=10),
    )
    assert radar_scan.scan_status(prepared) == "prepared"
    session.scalars.return_value = [prepared]

    created_jobs: list[JobRun] = []

    def create(session, kind, chat_id, parameters, **schedule):
        job = pending_job(**parameters)
        job.scheduled_for = schedule.get("scheduled_for")
        created_jobs.append(job)
        return job

    monkeypatch.setattr(radar_scan, "create_job", create)

    # Manual scan with empty goal creates a new immediate scan instead of returning prepared.
    manual_empty, created_empty = radar_scan.request_scan(
        session, 1, goal="", include_news=False
    )
    assert created_empty is True
    assert manual_empty.id != prepared.id
    assert manual_empty.scheduled_for is None

    # Manual scan with explicit goal also succeeds without 409 conflict.
    manual_goal, created_goal = radar_scan.request_scan(
        session, 1, goal="event camera", include_news=False
    )
    assert created_goal is True
    assert manual_goal.id != prepared.id
    assert manual_goal.parameters["goal"] == "event camera"

    # However, while a scheduled scan is actively running (not yet prepared), manual scan conflicts
    # instead of silently attaching to a scheduled scan that won't publish until its slot.
    running_scheduled = JobRun(
        id="scheduled-running",
        kind=radar_scan.SCAN_KIND,
        chat_id="local_workspace",
        status=JobStatus.RUNNING,
        scheduled_for=future_slot,
        parameters={"owner_account_id": 1, "goal": "", "include_news": False},
        result={"papers": {"status": "running"}},
        created_at=datetime.now(UTC) - timedelta(seconds=30),
        started_at=datetime.now(UTC) - timedelta(seconds=30),
    )
    session.scalars.return_value = [running_scheduled]
    with pytest.raises(radar_scan.ScanGoalConflictError):
        radar_scan.request_scan(session, 1, goal="", include_news=False)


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
    assert len({x["constraints_version"] for x in (initial, updated, recent)}) == 1
    profile.negative_keywords = ["different exclusion"]
    assert snapshot()["constraints_version"] != recent["constraints_version"]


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


@pytest.mark.parametrize(("goal", "source"), [
    ("Start with a recent Crossref search. Inspect arXiv:1706.03762.", "crossref"),
    ("先用 PubMed 找肺部成像论文", "pubmed"),
    ("Search only Semantic Scholar.", "semantic_scholar"),
    ("Read arXiv:1706.03762.", "arxiv"),
])
def test_plan_uses_explicit_first_source(goal, source):
    llm = Mock(spec=LlmService)
    llm._json_completion.return_value = plan_for("arxiv").model_dump()
    assert LlmService.plan_goal_search(llm, goal, {}, single_source=True).sources == [source]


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
    assert discovery.failed_sources == ("arxiv",)


def test_goal_retry_uses_only_the_failed_source():
    service = PipelineService(
        Mock(), Settings(_env_file=None), arxiv_service=Mock(), llm_service=Mock()
    )
    service._arxiv_rss = Mock()
    service._arxiv.search.side_effect = RuntimeError("HTTP 429")
    service._sources["crossref"] = Mock()
    with patch.object(service, "_shortlist_and_screen", return_value=([], {}, [], 0)):
        discovery = service._discover_from_goal_plan(
            plan_for("arxiv", "crossref"), [], 5, retry_sources=["arxiv"]
        )
    assert discovery.source == "goal_plan:arxiv"
    assert discovery.failed_sources == ("arxiv",)
    service._arxiv_rss.fetch.assert_not_called()
    service._sources["crossref"].search_window.assert_not_called()


@pytest.mark.parametrize("exclusive", [False, True])
def test_explicit_first_source_then_exact_reference_when_allowed(exclusive):
    tag = "openbmb/minicpm-v4.7:1b"
    settings = Settings(
        _env_file=None, llm_provider="ollama", ollama_base_url="http://127.0.0.1:11434",
        minicpm_text_model=tag, minicpm_vision_model=tag,
    )
    arxiv, llm = Mock(), Mock()
    arxiv.search.return_value = []
    arxiv.lookup.return_value = ArxivPaper(
        external_id="1706.03762", title="Attention Is All You Need", abstract="Reference",
        authors=[], url="https://arxiv.org/abs/1706.03762", pdf_url=None,
        categories=[], published_at=datetime(2017, 6, 12, tzinfo=UTC), raw={},
    )
    service = PipelineService(Mock(), settings, arxiv_service=arxiv, llm_service=llm)
    crossref = Mock()
    crossref.search_window.return_value = []
    service._sources["crossref"] = crossref
    source_request = "Use only Crossref." if exclusive else "Start with a recent Crossref search."
    result = service._discover_from_goal_plan(
        plan_for("arxiv"), [], 5, goal=f"{source_request} Check Table 2 of arXiv:1706.03762",
    )
    crossref.search_window.assert_called_once()
    arxiv.search.assert_not_called()
    llm.revise_goal_search.assert_not_called()
    assert result.search_steps[0]["source"] == "crossref"
    if exclusive:
        assert not result.candidates
        assert result.search_steps[1]["outcome"] == "stopped"
        arxiv.lookup.assert_not_called()
    else:
        assert [p.external_id for p in result.candidates] == ["1706.03762"]
        assert result.search_steps[1]["action"] == "lookup_reference"
        arxiv.lookup.assert_called_once_with("1706.03762")


@pytest.mark.parametrize("valid_revision", [True, False])
def test_zero_candidates_execute_a_distinct_followup(valid_revision):
    hit = PaperCandidate("pubmed", "123", "PET imaging", [], "Clinical PET imaging.", "")
    llm = Mock(last_call_metadata={"model": "test-model"})
    llm.revise_goal_search.return_value = SearchRevision(
        action="search", source="pubmed" if valid_revision else "crossref",
        query="clinical PET imaging" if valid_revision else "PET attenuation correction!",
        reason="首轮未命中，扩大检索",
    )
    service = PipelineService(Mock(), Settings(_env_file=None), llm_service=llm)
    crossref, pubmed = Mock(), Mock()
    crossref.search_window.side_effect = [[], [hit]]
    pubmed.search_window.return_value = [hit]
    service._sources = {"crossref": crossref, "pubmed": pubmed}
    plan = plan_for("crossref")
    plan.queries = ["PET attenuation correction", "PET imaging"]
    with patch.object(
        service, "_shortlist_and_screen",
        side_effect=lambda pool, *_, **kw: (pool, {}, [], len(pool)),
    ):
        result = service._discover_from_goal_plan(plan, [], 5, goal="Find PET imaging studies")
    assert result.candidates == [hit]
    assert llm.revise_goal_search.call_args.args[0]["first_result"]["admitted"] == 0
    first, second = result.search_steps
    assert first["admitted"] == 0
    assert second["outcome"] == "matched"
    if valid_revision:
        assert second["source"] == "pubmed"
        assert second["model"] == "test-model"
    else:
        assert second["query"] == "PET imaging"
        assert second["strategy"] == "planned_query"
        pubmed.search_window.assert_not_called()


def test_legacy_retry_identifies_only_provider_errors_from_the_child_receipt():
    scan = pending_job()
    scan.status = JobStatus.COMPLETED
    scan.result = {
        "partial": True, "plan": plan_for("arxiv").model_dump(),
        "papers": {"status": "partial"}, "news": {"status": "skipped"},
    }
    session = Mock()
    session.scalar.return_value = ["arxiv: upstream timeout", "screening: invalid response"]
    assert radar_scan.failed_paper_sources(session, scan) == ["arxiv"]


def test_running_cancellation_preserves_completed_phases(monkeypatch):
    scan = pending_job(include_news=True)
    session = Mock()
    session.scalar.return_value = scan
    session.scalars.return_value = []
    paper = JobRun(id="papers")
    news = JobRun(id="news")
    monkeypatch.setattr(radar_scan, "create_job", Mock(side_effect=[paper, news]))
    monkeypatch.setattr(
        radar_scan, "_cancel_requested",
        lambda *_args, **_kwargs: scan.status == JobStatus.CANCEL_REQUESTED,
    )
    monkeypatch.setattr(
        radar_scan, "_scan_papers", Mock(return_value={"status": "completed", "published": 2}),
    )

    def cancel(*_args, **_kwargs):
        scan.status = JobStatus.CANCEL_REQUESTED
        raise radar_scan.JobCancelledError()

    monkeypatch.setattr(radar_scan, "_scan_news", cancel)
    radar_scan.execute_scan(session, Settings(_env_file=None, single_user_mode=True), scan.id)
    assert radar_scan.scan_status(scan) == "cancelled"
    assert scan.result["papers"] == {"status": "completed", "published": 2}
    assert scan.result["news"]["status"] == "cancelled"
    assert radar_scan.retry_phases(scan) == ["news"]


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
    ("goal", "query", "proposed", "executed", "candidates"),
    [
        ("", "medical imaging", ["pubmed"], ["pubmed"], 0),
        ("imaging", "medical imaging", ["pubmed"], ["pubmed"], 3),
        ("tau PET tracers", "tau PET tracers", ["pubmed"], ["pubmed"], 0),
        ("agent memory", "agent memory", ["arxiv"], ["arxiv", "crossref"], 3),
    ],
)
def test_execute_scan_persists_plan(monkeypatch, goal, query, proposed, executed, candidates):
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
    pipeline.prepare.return_value = {
        "candidate_source": "goal_plan:" + ",".join(executed), "candidates": candidates,
        "prepared": candidates,
    }
    pipeline.push.return_value = {"candidates": candidates}
    monkeypatch.setattr("app.services.pipeline.PipelineService", Mock(return_value=pipeline))
    radar_scan.execute_scan(session, Settings(_env_file=None, single_user_mode=True), scan.id)
    llm.plan_goal_search.assert_called_once_with(
        goal, snapshot, **({"single_source": True} if goal else {}),
    )
    pipeline.prepare.assert_called_once_with(
        papers, goal_plan=plan, evaluate_decisions=True, profile_version="v1",
        constraints_version="", **({"goal": goal} if goal else {}),
    )
    assert plan.sources == proposed
    result = radar_scan.scan_payload(scan)
    assert result["status"] == ("partial" if goal and not candidates else "completed")
    if goal and not candidates:
        assert "未找到符合研究目标的论文" in result["phases"]["papers"]["retrieval_note"]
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


def test_scheduled_papers_prepare_without_pushing_until_the_slot(tmp_path, monkeypatch):
    from app.services.daily_scan import DailyScanInput, save_preferences

    now = datetime(2026, 12, 2, 0, 45, tzinfo=UTC)
    slot = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz is None else now.astimezone(tz)

    settings = Settings(
        _env_file=None, desktop_managed=True, single_user_mode=True,
        workspace_settings_dir=tmp_path, schedule_timezone="Asia/Shanghai",
    )
    db = Mock()
    db.execute.return_value = []
    save_preferences(db, settings, DailyScanInput(enabled=True), now - timedelta(hours=2))
    monkeypatch.setattr(radar_scan, "datetime", Clock)
    monkeypatch.setattr(radar_scan, "get_redis", Mock())
    model = Mock(last_call_metadata={"model": "fixture"})
    model.plan_goal_search.return_value = plan_for("arxiv")
    monkeypatch.setattr(radar_scan, "LlmService", Mock(return_value=model))
    prepared = {"candidate_source": "goal_plan:arxiv", "candidates": 2}
    runner = Mock()
    runner.prepare.return_value = prepared
    runner.push.return_value = {"push": {radar_scan.LOCAL_CHAT: {"count": 1}}}
    monkeypatch.setattr("app.services.pipeline.PipelineService", Mock(return_value=runner))
    notice = Mock()
    monkeypatch.setattr(radar_scan, "_record_paper_delivery", notice)
    scan = pending_job(profile_snapshot={"input_version": "v1"})
    scan.scheduled_for = slot
    job = JobRun(id="prepared-job", parameters={}, result=prepared)
    early = radar_scan._scan_papers(db, settings, job, scan=scan)
    assert early["status"] == "prepared"
    assert early["prepared_job_id"] == job.id
    runner.push.assert_not_called()
    notice.assert_not_called()
    now = slot
    due = radar_scan._scan_papers(db, settings, job, scan=scan, prepared_before=True)
    assert due["published"] == 1
    runner.push.assert_called_once_with(job, prepared)
    notice.assert_called_once_with(db, settings, job, scan)


def test_failed_desktop_notice_after_push_keeps_the_delivery(tmp_path, monkeypatch):
    from app.services.daily_scan import DailyScanInput, save_preferences

    now = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz is None else now.astimezone(tz)

    settings = Settings(
        _env_file=None, desktop_managed=True, single_user_mode=True,
        workspace_settings_dir=tmp_path, schedule_timezone="Asia/Shanghai",
    )
    db = Mock()
    db.execute.return_value = []
    save_preferences(db, settings, DailyScanInput(enabled=True), now - timedelta(hours=2))
    monkeypatch.setattr(radar_scan, "datetime", Clock)
    monkeypatch.setattr(radar_scan, "get_redis", Mock())
    model = Mock(last_call_metadata={"model": "fixture"})
    model.plan_goal_search.return_value = plan_for("arxiv")
    monkeypatch.setattr(radar_scan, "LlmService", Mock(return_value=model))
    runner = Mock()
    runner.prepare.return_value = {"candidate_source": "goal_plan:arxiv", "candidates": 2}
    runner.push.return_value = {"push": {radar_scan.LOCAL_CHAT: {"count": 2}}}
    monkeypatch.setattr("app.services.pipeline.PipelineService", Mock(return_value=runner))
    monkeypatch.setattr(
        radar_scan, "_record_paper_delivery", Mock(side_effect=RuntimeError("disk full"))
    )
    scan = pending_job(profile_snapshot={"input_version": "v1"})
    scan.scheduled_for = now
    job = JobRun(id="job", parameters={}, result={})

    result = radar_scan._scan_papers(db, settings, job, scan=scan)

    runner.push.assert_called_once()
    db.rollback.assert_called()
    assert result["published"] == 2
    assert result["status"] == "partial"
    assert "桌面通知未完成" in result["retrieval_note"]


def test_changed_directions_during_the_lead_prepare_again_instead_of_failing(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from app.services import desktop_delivery
    from app.services.daily_scan import DailyScanInput, save_preferences

    now = datetime(2026, 12, 2, 0, 45, tzinfo=UTC)
    slot = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz is None else now.astimezone(tz)

    settings = Settings(
        _env_file=None, desktop_managed=True, single_user_mode=True,
        workspace_settings_dir=tmp_path, schedule_timezone="Asia/Shanghai",
    )
    db = Mock()
    db.execute.return_value = []
    save_preferences(db, settings, DailyScanInput(enabled=True), now - timedelta(hours=2))
    directions = {"ids": [1]}
    monkeypatch.setattr(
        desktop_delivery, "read_delivery",
        lambda _settings: SimpleNamespace(paper_directions=directions["ids"], archive_rule=None),
    )
    monkeypatch.setattr(radar_scan, "datetime", Clock)
    monkeypatch.setattr(radar_scan, "get_redis", Mock())
    model = Mock(last_call_metadata={"model": "fixture"})
    model.plan_goal_search.return_value = plan_for("arxiv")
    monkeypatch.setattr(radar_scan, "LlmService", Mock(return_value=model))
    first = {"candidate_source": "goal_plan:arxiv", "candidates": 2}
    second = {"candidate_source": "goal_plan:arxiv", "candidates": 3}
    runner = Mock()
    runner.prepare.side_effect = [first, second]
    runner.push.return_value = {"push": {radar_scan.LOCAL_CHAT: {"count": 1}}}
    monkeypatch.setattr("app.services.pipeline.PipelineService", Mock(return_value=runner))
    monkeypatch.setattr(radar_scan, "_record_paper_delivery", Mock())
    scan = pending_job(profile_snapshot={"input_version": "v1"})
    scan.scheduled_for = slot
    job = JobRun(id="prepared-job", parameters={}, result={})

    assert radar_scan._scan_papers(db, settings, job, scan=scan)["status"] == "prepared"
    assert job.parameters["delivery_direction_ids"] == [1]

    directions["ids"] = [1, 2]
    now = slot
    due = radar_scan._scan_papers(db, settings, job, scan=scan, prepared_before=True)

    assert due["published"] == 1
    assert runner.prepare.call_count == 2
    assert runner.prepare.call_args.kwargs["delivery_direction_ids"] == {1, 2}
    # Re-preparation creates a fresh child JobRun so DigestMetrics.job_id cannot collide.
    reprepared_job = runner.prepare.call_args.args[0]
    assert reprepared_job.id != job.id
    assert reprepared_job.parameters["delivery_direction_ids"] == [1, 2]
    assert reprepared_job.parameters["reprepared_from"] == job.id
    assert scan.result["papers"]["prepared_job_id"] == reprepared_job.id
    runner.push.assert_called_once_with(reprepared_job, second)


def test_desktop_keeps_legacy_news_requests_off_the_paper_scan(monkeypatch):
    from app.workers.radar_tasks import run_desktop_news

    scan = pending_job(include_news=True)
    session = Mock()
    session.scalar.return_value = scan
    monkeypatch.setattr(radar_scan, "create_job", Mock(return_value=JobRun(id="papers")))
    monkeypatch.setattr(run_desktop_news, "apply_async", Mock())
    paper = Mock(return_value={"status": "completed", "published": 1})
    previous = Mock(side_effect=AssertionError("News must not hold the paper worker"))
    monkeypatch.setattr(radar_scan, "_scan_papers", paper)
    monkeypatch.setattr(radar_scan, "_scan_news", previous)
    settings = Settings(_env_file=None, single_user_mode=True, desktop_managed=True)
    radar_scan.execute_scan(session, settings, scan.id)
    assert scan.result["papers"]["published"] == 1
    assert scan.result["news"]["status"] == "skipped"
    run_desktop_news.apply_async.assert_called_once()
    previous.assert_not_called()


def test_prepared_scheduled_push_skips_papers_already_pushed_by_manual_scan(monkeypatch):
    from app.db.models import MemberProfile, MemberRecommendation, Paper
    from app.services.pipeline import PipelineService

    paper = Paper(
        id=42,
        source="arxiv",
        external_id="2601.00042",
        title="Event Camera",
        abstract="Abstract text.",
    )
    profile = MemberProfile(id=7, open_id="local", name="Reader", primary_chat_id="local_workspace")
    rec = MemberRecommendation(
        id=101,
        job_id="scheduled-job",
        chat_id="local_workspace",
        member_profile_id=7,
        paper_id=42,
        score=88,
        reason="Match",
        status="selected",
        content_lane="recent",
        combined_evidence={},
    )
    session = Mock()
    session.get.return_value = JobRun(id="scheduled-job", parameters={})
    session.scalars.side_effect = [[paper], []]
    # Execute calls in _build_digest_items: rec_rows, already_pushed_pairs, match_types
    res_rec = Mock()
    res_rec.all.return_value = [(rec, profile)]
    res_pushed = Mock()
    res_pushed.all.return_value = [(42, 7)]
    res_types = Mock()
    res_types.all.return_value = []
    session.execute.side_effect = [res_rec, res_pushed, res_types]

    service = PipelineService(
        session,
        Settings(_env_file=None, single_user_mode=True, desktop_managed=True),
        llm_service=Mock(),
        feishu_service=Mock(),
    )
    items = service._build_digest_items(
        "scheduled-job", "local_workspace", [42], personalized=True, include_pushed=False
    )
    assert items == []
    assert rec.status == "skipped"
    assert rec.combined_evidence["delivery_blocked_reason"] == "已在其他扫描中推送"


def test_scan_papers_acquires_redis_lock_with_scan_id_token(monkeypatch):
    scan = pending_job(goal="", profile_snapshot={"input_version": "v1"})
    scan.id = "scan-lock-token-1"
    job = JobRun(id="child-job-1", parameters={}, result={})
    db = Mock()
    db.execute.return_value = []
    redis_client = Mock()
    lock = Mock()
    lock.acquire.return_value = True
    redis_client.lock.return_value = lock
    monkeypatch.setattr(radar_scan, "get_redis", Mock(return_value=redis_client))
    llm = Mock(last_call_metadata={"model": "test-model"})
    llm.plan_goal_search.return_value = plan_for("arxiv")
    monkeypatch.setattr(radar_scan, "LlmService", Mock(return_value=llm))
    pipeline = Mock()
    pipeline.prepare.return_value = {"candidate_source": "goal_plan:arxiv", "candidates": 1}
    pipeline.push.return_value = {"push": {LOCAL_CHAT: {"count": 1}}}
    monkeypatch.setattr("app.services.pipeline.PipelineService", Mock(return_value=pipeline))

    radar_scan._scan_papers(
        db, Settings(_env_file=None, single_user_mode=True), job, scan=scan
    )
    lock.acquire.assert_called_once_with(token="scan-lock-token-1")
    lock.release.assert_called_once()
    assert "heartbeat_at" in scan.result


def test_plan_cache_query_matches_top_level_papers_candidates_path(monkeypatch):
    from sqlalchemy import JSON, BigInteger, Integer, MetaData, create_engine
    from sqlalchemy.dialects.postgresql import ARRAY, JSONB
    from sqlalchemy.orm import Session

    engine = create_engine("sqlite://")
    meta = MetaData()
    table = JobRun.__table__.to_metadata(meta)
    for col in table.columns:
        if isinstance(col.type, (ARRAY, JSONB)):
            col.type = JSON()
        elif isinstance(col.type, BigInteger):
            col.type = Integer()
    try:
        meta.create_all(engine)
        settings = Settings(
            _env_file=None,
            desktop_managed=True,
            single_user_mode=True,
            llm_provider="ollama",
            minicpm_text_model="test-model",
        )
        cache_key = radar_scan.cache_fingerprint(
            ["personal-search-plan-v2", "", "v1", [], "ollama", "test-model"]
        )
        cached_plan = plan_for("arxiv")
        now = datetime.now(UTC)
        with Session(engine) as session:
            prior = JobRun(
                id="prior-scan",
                kind=radar_scan.SCAN_KIND,
                chat_id=LOCAL_CHAT,
                status=JobStatus.COMPLETED.value,
                created_at=now - timedelta(hours=1),
                parameters={"owner_account_id": 1, "goal": "", "profile_snapshot": {}},
                result={
                    "plan": {**cached_plan.model_dump(), "cache_key": cache_key},
                    "papers": {"status": "completed", "candidates": 4, "published": 2},
                },
            )
            current_scan = JobRun(
                id="current-scan",
                kind=radar_scan.SCAN_KIND,
                chat_id=LOCAL_CHAT,
                status=JobStatus.RUNNING.value,
                created_at=now,
                started_at=now,
                parameters={
                    "owner_account_id": 1,
                    "goal": "",
                    "profile_snapshot": {"input_version": "v1"},
                },
                result={},
            )
            child = JobRun(
                id="current-child",
                kind="manual_digest",
                chat_id=LOCAL_CHAT,
                status=JobStatus.RUNNING.value,
                created_at=now,
                started_at=now,
                parameters={"scan_id": "current-scan"},
                result={},
            )
            session.add_all([prior, current_scan, child])
            session.commit()

            monkeypatch.setattr(radar_scan, "get_redis", Mock())
            llm = Mock(last_call_metadata={"model": "test-model"})
            llm.model_in_use.return_value = "test-model"
            monkeypatch.setattr(radar_scan, "LlmService", Mock(return_value=llm))
            pipeline = Mock()
            pipeline.prepare.return_value = {"candidate_source": "goal_plan:arxiv", "candidates": 2}
            pipeline.push.return_value = {"push": {LOCAL_CHAT: {"count": 1}}}
            monkeypatch.setattr(
                "app.services.pipeline.PipelineService", Mock(return_value=pipeline)
            )
            monkeypatch.setattr(
                "app.services.zotero_export.enqueue_auto_must_read_exports",
                lambda *_a, **_kw: [],
            )

            radar_scan._scan_papers(session, settings, child, scan=current_scan)
            llm.plan_goal_search.assert_not_called()
            assert current_scan.result["plan"]["cache_hit"] is True
    finally:
        engine.dispose()


def test_reconcile_stuck_jobs_handles_heartbeat_cancel_requested_and_lock_release(monkeypatch):
    from sqlalchemy import JSON, BigInteger, Integer, MetaData, create_engine
    from sqlalchemy.dialects.postgresql import ARRAY, JSONB
    from sqlalchemy.orm import sessionmaker

    from app.workers import tasks

    engine = create_engine("sqlite://")
    meta = MetaData()
    table = JobRun.__table__.to_metadata(meta)
    for col in table.columns:
        if isinstance(col.type, (ARRAY, JSONB)):
            col.type = JSON()
        elif isinstance(col.type, BigInteger):
            col.type = Integer()
    try:
        meta.create_all(engine)
        now = datetime.now(UTC)
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        with factory() as session:
            session.add_all([
                JobRun(
                    id="scan-active",
                    kind=radar_scan.SCAN_KIND,
                    chat_id=LOCAL_CHAT,
                    status=JobStatus.RUNNING.value,
                    created_at=now - timedelta(minutes=20),
                    started_at=now - timedelta(minutes=20),
                    parameters={},
                    result={"heartbeat_at": (now - timedelta(minutes=1)).isoformat()},
                ),
                JobRun(
                    id="scan-stale",
                    kind=radar_scan.SCAN_KIND,
                    chat_id=LOCAL_CHAT,
                    status=JobStatus.RUNNING.value,
                    created_at=now - timedelta(minutes=20),
                    started_at=now - timedelta(minutes=20),
                    parameters={},
                    result={"heartbeat_at": (now - timedelta(minutes=18)).isoformat()},
                ),
                JobRun(
                    id="scan-stale-child",
                    kind="manual_digest",
                    chat_id=LOCAL_CHAT,
                    status=JobStatus.RUNNING.value,
                    created_at=now - timedelta(minutes=19),
                    started_at=now - timedelta(minutes=19),
                    parameters={"scan_id": "scan-stale"},
                    result={},
                ),
                JobRun(
                    id="scan-cancel",
                    kind=radar_scan.SCAN_KIND,
                    chat_id=LOCAL_CHAT,
                    status=JobStatus.CANCEL_REQUESTED.value,
                    created_at=now - timedelta(minutes=20),
                    started_at=now - timedelta(minutes=20),
                    parameters={"include_news": False},
                    result={"heartbeat_at": (now - timedelta(minutes=18)).isoformat()},
                ),
                JobRun(
                    id="scan-prepared",
                    kind=radar_scan.SCAN_KIND,
                    chat_id=LOCAL_CHAT,
                    status=JobStatus.RUNNING.value,
                    created_at=now - timedelta(minutes=20),
                    started_at=now - timedelta(minutes=20),
                    scheduled_for=now + timedelta(minutes=10),
                    parameters={},
                    result={"papers": {"status": "prepared"}},
                ),
            ])
            session.commit()

        released: list[tuple[str | None, str]] = []
        monkeypatch.setattr(tasks, "SessionLocal", factory)
        monkeypatch.setattr(
            tasks,
            "_release_personalized_slot",
            lambda chat_id, job_id: released.append((chat_id, job_id)),
        )
        monkeypatch.setattr(
            "app.core.config.get_settings",
            lambda: Settings(_env_file=None, stuck_job_timeout_minutes=15),
        )

        outcome = tasks.reconcile_stuck_jobs()
        assert "scan-stale" in outcome["reconciled"]
        assert "scan-cancel" in outcome["reconciled"]
        assert "scan-active" not in outcome["reconciled"]
        assert "scan-prepared" not in outcome["reconciled"]

        with factory() as session:
            assert session.get(JobRun, "scan-active").status == JobStatus.RUNNING.value
            assert session.get(JobRun, "scan-prepared").status == JobStatus.RUNNING.value
            assert session.get(JobRun, "scan-stale").status == JobStatus.FAILED.value
            assert session.get(JobRun, "scan-stale-child").status == JobStatus.FAILED.value
            assert session.get(JobRun, "scan-cancel").status == JobStatus.CANCELLED.value

        assert (LOCAL_CHAT, "scan-stale") in released
        assert (LOCAL_CHAT, "scan-cancel") in released
    finally:
        engine.dispose()


def test_request_scan_conflicts_when_active_scan_is_cancel_requested(monkeypatch):
    session = Mock()
    dying = JobRun(
        id="dying-scan",
        kind=radar_scan.SCAN_KIND,
        chat_id=LOCAL_CHAT,
        status=JobStatus.CANCEL_REQUESTED,
        created_at=datetime.now(UTC) - timedelta(seconds=20),
        started_at=datetime.now(UTC) - timedelta(seconds=15),
        parameters={"owner_account_id": 1, "goal": "agent memory", "include_news": False},
        result={},
    )
    monkeypatch.setattr(radar_scan, "find_in_flight_scan", lambda *_a, **_kw: dying)
    with pytest.raises(radar_scan.ScanGoalConflictError) as exc_info:
        radar_scan.request_scan(session, 1, goal="agent memory", include_news=False)
    assert exc_info.value.active_scan_id == "dying-scan"


def test_dispatch_scan_marks_failed_on_redis_error(monkeypatch):
    from fastapi import HTTPException
    from redis.exceptions import ConnectionError as RedisConnectionError

    job = pending_job(owner_account_id=1, goal="", include_news=False)
    session = Mock()
    session.get.return_value = job
    monkeypatch.setattr(
        radar.run_workspace_scan,
        "apply_async",
        Mock(side_effect=RedisConnectionError("redis down")),
    )
    with pytest.raises(HTTPException) as exc_info:
        radar._dispatch_scan(session, job, created=True)
    assert exc_info.value.status_code == 503
    assert job.status == JobStatus.FAILED.value
    assert job.error


def test_execute_scan_uses_scheduled_date_and_all_skipped_is_not_partial(monkeypatch):
    # Pre-midnight local time (Dec 2 23:50 Shanghai) preparing for Dec 3 00:10 Shanghai slot.
    scheduled_for = datetime(2026, 12, 2, 16, 10, tzinfo=UTC)
    scan = pending_job(include_news=False)
    scan.scheduled_for = scheduled_for
    session = Mock()
    session.scalar.return_value = scan

    created_dates: list[object] = []

    def fake_create_job(_session, kind, chat_id, digest_date=None, parameters=None):
        created_dates.append(digest_date)
        return JobRun(id="papers-child", kind=kind, chat_id=chat_id, digest_date=digest_date)

    monkeypatch.setattr(radar_scan, "create_job", fake_create_job)
    monkeypatch.setattr(radar_scan, "_cancel_requested", lambda *_a, **_kw: False)
    # Simulate papers phase returning "skipped" while news is also skipped.
    monkeypatch.setattr(
        radar_scan,
        "_scan_papers",
        Mock(return_value={"status": "skipped", "retrieval_note": "已关闭"}),
    )
    settings = Settings(
        _env_file=None,
        single_user_mode=True,
        desktop_managed=True,
        schedule_timezone="Asia/Shanghai",
    )
    radar_scan.execute_scan(session, settings, scan.id)
    assert created_dates == [scheduled_for.astimezone(radar_scan.ZoneInfo("Asia/Shanghai")).date()]
    assert scan.status == JobStatus.COMPLETED.value
    assert scan.result["partial"] is False
    assert radar_scan.scan_status(scan) == "completed"

