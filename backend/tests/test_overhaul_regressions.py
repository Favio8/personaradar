"""Regression tests for runtime concurrency, news AI summary, and scan quality overhaul."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.core.config import Settings
from app.db.models import JobRun, JobStatus, MemberProfile, NewsItem, ProfileEvent
from app.schemas.llm import DirectionContext, GoalPlan, MemberContext
from app.services.combined_recommendations import (
    delivery_result,
    explicit_constraints_fingerprint,
)
from app.services.desktop_reading import (
    _decode_html,
    _extract_html_body_text,
    is_anti_bot_page,
)
from app.services.discovery_ranking import lexical_score
from app.services.llm_concurrency import RedisSemaphore
from app.services.llm_service import LlmService
from app.services.pipeline import PipelineService
from app.services.profile_learning import (
    empty_profile_data,
    is_generic_inferred_topic,
    update_inferred_profile,
)
from app.services.sources.base import PaperCandidate


def test_clean_plain_chinese_rejects_unclosed_think_block() -> None:
    svc = object.__new__(LlmService)
    assert svc._clean_plain_chinese("<think>reasoning never closed", json_key="summary_zh") == ""
    assert (
        svc._clean_plain_chinese("<think>internal</think>最终中文结论", json_key="summary_zh")
        == "最终中文结论"
    )


def test_semaphore_interactive_priority_yields_normal_caller() -> None:
    fake_redis = Mock()
    fake_redis.eval.side_effect = [-1, 1]
    fake_redis.zrem.return_value = 1
    sem = RedisSemaphore(
        redis_client=fake_redis,
        limit=1,
        acquire_timeout=2.0,
        holder_ttl=30,
    )
    with patch("app.services.llm_concurrency.time.sleep", return_value=None):
        token = sem.acquire(priority="normal")
    assert token is not None
    assert fake_redis.eval.call_count == 2
    assert fake_redis.eval.call_args_list[0].args[-1] == 1


def test_news_html_body_fallback_gbk_and_antibot_detection() -> None:
    gbk_html = (
        '<html><head><meta charset="gbk"></head>'
        "<body><p>人工智能芯片架构迎来新一轮算力突破，多家厂商发布新一代推理加速方案。</p></body></html>"
    ).encode("gbk")
    fake_response = SimpleNamespace(
        content=gbk_html,
        headers={"content-type": "text/html"},
        text="broken-utf8",
    )
    decoded = _decode_html(fake_response)
    assert "人工智能芯片架构" in decoded
    extracted = _extract_html_body_text(decoded)
    assert "人工智能芯片架构迎来新一轮算力突破" in extracted

    assert is_anti_bot_page("Just a moment... Enable JavaScript and cookies to continue")
    assert is_anti_bot_page("环境异常，完成验证后即可继续访问")
    assert not is_anti_bot_page(
        "OpenAI released a new multimodal reasoning model with open benchmarks "
        "and a full technical report."
    )


def test_news_summary_get_reports_active_force_regeneration_over_cached_summary() -> None:
    from app.api.routes.desktop_delivery import news_summary

    now = datetime.now(UTC)
    item = NewsItem(
        id=42,
        title="Test story",
        url="https://example.com/story",
        summary="Source excerpt",
        raw={
            "desktop_summary": "Old stale summary",
            "desktop_summary_scope": "rss_excerpt",
            "desktop_summary_version": 2,
        },
        published_at=now,
    )
    active_job = JobRun(
        id="job-regen-1",
        kind="desktop_news_summary",
        chat_id="local_workspace",
        status=JobStatus.RUNNING,
        parameters={"item_id": 42, "attempt": "a1"},
        result={"stage": "fetching"},
        created_at=now,
        started_at=now,
    )
    session = Mock()
    session.scalar.return_value = active_job
    fake_request = SimpleNamespace(method="GET")
    with patch(
        "app.api.routes.desktop_delivery._news_row",
        return_value=(item, Mock(), None),
    ):
        payload = news_summary(42, fake_request, Mock(), session)
    assert payload["status"] == "pending"
    assert payload["stage"] == "fetching"


def test_cancel_news_summary_marks_active_job_cancelled() -> None:
    from app.api.routes.desktop_delivery import cancel_news_summary

    now = datetime.now(UTC)
    item = NewsItem(
        id=43,
        title="Cancel test",
        url="https://example.com/cancel",
        summary="Excerpt",
        raw={},
        published_at=now,
    )
    active_job = JobRun(
        id="job-cancel-1",
        kind="desktop_news_summary",
        chat_id="local_workspace",
        status=JobStatus.RUNNING,
        parameters={"item_id": 43, "attempt": "a1"},
        result={"stage": "generating"},
        created_at=now,
        started_at=now,
    )
    session = Mock()
    session.scalar.return_value = active_job
    with patch(
        "app.api.routes.desktop_delivery._news_row",
        return_value=(item, Mock(), None),
    ):
        resp = cancel_news_summary(43, Mock(), session)
    assert resp == {"status": "cancelled"}
    assert active_job.status == JobStatus.CANCELLED.value
    assert active_job.result["cancelled"] is True
    session.commit.assert_called_once()


def test_generic_topics_are_excluded_from_inferred_profile() -> None:
    assert is_generic_inferred_topic("cs.AI")
    assert is_generic_inferred_topic("cs.CL")
    assert is_generic_inferred_topic("machine learning")
    assert not is_generic_inferred_topic("KV cache compression")
    assert not is_generic_inferred_topic("事件相机光流")

    profile = MemberProfile(
        id=1,
        primary_chat_id="local_workspace",
        open_id="local",
        research_direction="LLM Inference",
        keywords=["KV cache"],
        negative_keywords=[],
        profile_data=empty_profile_data(),
    )
    event = ProfileEvent(
        id=1,
        member_profile_id=1,
        event_type="feedback_not_relevant",
        payload={
            "topics": ["cs.AI", "cs.LG", "machine learning", "KV cache compression"],
            "weight_delta": 0.2,
        },
        created_at=datetime.now(UTC),
    )
    session = Mock()
    session.scalars.return_value = [event]
    with patch("app.services.profile_learning._load_profile_for_update", return_value=profile):
        update_inferred_profile(session, 1)
    inferred_neg = {
        entry["name"]
        for entry in profile.profile_data["inferred"]["negative_topics"]
    }
    assert "cs.AI" not in inferred_neg
    assert "cs.LG" not in inferred_neg
    assert "machine learning" not in inferred_neg
    assert "KV cache compression" in inferred_neg


def test_soft_negative_topics_penalize_without_hard_blocking() -> None:
    paper = PaperCandidate(
        source="arxiv",
        external_id="2601.00001",
        title="KV Cache Pruning for Speculative Decoding in Speech Synthesis",
        authors=["Alice"],
        abstract="We study KV cache pruning and speech synthesis latency.",
        url="https://arxiv.org/abs/2601.00001",
    )
    base_ctx = MemberContext(
        member_profile_id=1,
        open_id="local",
        research_direction="KV Cache Pruning",
        keywords=["KV Cache", "Speculative Decoding"],
    )
    soft_neg_ctx = base_ctx.model_copy(
        update={"soft_negative_topics": ["Speech Synthesis"]}
    )
    base_score = lexical_score(paper, base_ctx)
    penalized_score = lexical_score(paper, soft_neg_ctx)
    assert base_score > penalized_score
    assert base_score - penalized_score == 12


def test_delivery_result_respects_delivery_direction_subset_and_constraints_hash() -> None:
    dir_a = DirectionContext(
        direction_id=10,
        version_id=101,
        version_no=1,
        title="KV Cache",
        keywords=["kv cache"],
        overview="LLM KV cache compression",
        priority=1,
    )
    dir_b = DirectionContext(
        direction_id=20,
        version_id=201,
        version_no=1,
        title="Event Camera",
        keywords=["event camera"],
        overview="Neuromorphic event cameras",
        priority=1,
    )
    full_ctx = MemberContext(
        member_profile_id=1,
        open_id="local",
        research_direction="Systems",
        keywords=["kv cache"],
        directions=[dir_a, dir_b],
    )
    from app.services.pipeline import scan_direction_context

    subset_ctx = scan_direction_context(full_ctx, {10})
    profile = MemberProfile(
        id=1,
        primary_chat_id="local_workspace",
        open_id="local",
        enabled=True,
        research_direction="Systems",
        keywords=["kv cache"],
        negative_keywords=[],
        profile_data=empty_profile_data(),
    )
    evidence = {
        "personal_score": 82,
        "personal_reason": "Matches KV cache direction",
        "personal_hash": "outdated-inferred-hash",
        "constraints_hash": explicit_constraints_fingerprint(subset_ctx),
        "delivery_direction_ids": [10],
        "context_hash": "legacy-hash",
    }
    with patch("app.services.pipeline.to_member_context", return_value=full_ctx):
        ok, reason, score = delivery_result(
            Mock(),
            Settings(_env_file=None),
            profile,
            "KV Cache Eviction Policy\nWe compress KV cache for long-context LLM serving.",
            evidence,
            threshold=65,
        )
    assert ok is True
    assert score == 82
    assert "KV cache" in reason


def test_discover_from_goal_plan_excludes_prior_before_truncation_and_tracks_recovered() -> None:
    service = PipelineService(
        Mock(), Settings(_env_file=None), arxiv_service=Mock(), llm_service=Mock()
    )
    now = datetime.now(UTC)
    service._arxiv.search.side_effect = RuntimeError("HTTP 503")
    service._llm.select_arxiv_categories.return_value = ["cs.CL"]
    service._arxiv_rss = Mock()
    service._arxiv_rss.fetch.return_value = []
    crossref = Mock()
    crossref.search_window.return_value = [
        PaperCandidate(
            source="crossref",
            external_id="10.1/old",
            title="Already Pushed Paper About KV Cache",
            authors=[],
            abstract="KV cache paper",
            url="https://doi.org/10.1/old",
            published_at=now,
        ),
        PaperCandidate(
            source="crossref",
            external_id="10.1/fresh",
            title="Brand New Paper About KV Cache Compression",
            authors=[],
            abstract="Fresh KV cache paper",
            url="https://doi.org/10.1/fresh",
            published_at=now - timedelta(hours=1),
        ),
    ]
    service._sources["crossref"] = crossref
    plan = GoalPlan(
        sources=["arxiv"],
        queries=["kv cache"],
        lookback_days=7,
        rationale="test",
    )
    with patch.object(
        service,
        "_shortlist_and_screen",
        side_effect=lambda pool, _ctx, limit, **_kw: (pool[:limit], {}, [], len(pool)),
    ):
        discovery = service._discover_from_goal_plan(
            plan,
            [],
            candidate_limit=1,
            exclude_identities={("crossref", "10.1/old")},
        )
    assert [p.external_id for p in discovery.candidates] == ["10.1/fresh"]
    assert discovery.failed_sources == ("arxiv",)
    assert discovery.recovered_sources == ("arxiv",)


def test_plan_goal_search_avoids_semantic_scholar_without_api_key_on_profile_scan() -> None:
    llm = object.__new__(LlmService)
    llm._settings = Settings(_env_file=None, semantic_scholar_api_key="")
    llm._json_completion = Mock(
        return_value={
            "sources": ["semantic_scholar", "crossref"],
            "queries": ["kv cache compression"],
            "lookback_days": 14,
            "rationale": "test",
        }
    )
    plan = llm.plan_goal_search("", {"directions": ["KV cache"]})
    assert "semantic_scholar" not in plan.sources
    assert "crossref" in plan.sources
