"""Regression tests for P0/P1 edge cases discovered during principal-engineer audit."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.core.config import Settings
from app.core.workspace_settings import with_workspace_overrides
from app.schemas.llm import DirectionContext, MemberContext
from app.services.discovery_ranking import lexical_score, tokenize_profile
from app.services.llm_concurrency import effective_holder_ttl
from app.services.llm_service import LlmUnavailableError, probe_ollama_readiness
from app.services.paper_documents import read_document, render_page_png, visible_page_text
from app.services.profile_learning import build_context_keywords
from app.services.sources.base import PaperCandidate
from app.services.sources.crossref import CrossrefSource


def test_corrupted_pdf_returns_none_and_empty_text_without_crashing() -> None:
    assert render_page_png(b"not-a-valid-pdf", 1) is None
    assert visible_page_text(b"not-a-valid-pdf", [1]) == {}


def test_read_document_rejects_empty_and_directory_keys(tmp_path: Path) -> None:
    settings = Settings(paper_review_dir=str(tmp_path))
    sub = tmp_path / "subdir"
    sub.mkdir()
    for bad in ("", "   ", ".", "subdir", "../outside.pdf"):
        with pytest.raises(ValueError):
            read_document(bad, settings)


def test_tokenize_profile_includes_confirmed_directions() -> None:
    ctx = MemberContext(
        member_profile_id=1,
        open_id="local",
        research_direction="",
        keywords=[],
        directions=[
            DirectionContext(
                direction_id=1,
                version_id=1,
                version_no=1,
                name="Multimodal Table Grounding",
                overview="Visual PDF verification with MiniCPM",
                keywords=["MiniCPM-V", "table grounding"],
            )
        ],
    )
    tokens = tokenize_profile(ctx)
    assert "minicpm-v" in tokens
    assert "multimodal" in tokens
    paper = PaperCandidate(
        source="arxiv",
        external_id="2601.00001",
        title="MiniCPM-V for Multimodal Table Grounding in PDFs",
        authors=["Alice"],
        abstract="We evaluate visual verification of academic tables.",
        url="https://arxiv.org/abs/2601.00001",
    )
    assert lexical_score(paper, ctx) > 0


def test_build_context_keywords_filters_expired_temporary_directions() -> None:
    yesterday = (datetime.now(UTC).date() - timedelta(days=1)).isoformat()
    tomorrow = (datetime.now(UTC).date() + timedelta(days=1)).isoformat()
    profile = SimpleNamespace(
        research_direction="",
        keywords=[],
        negative_keywords=[],
        profile_data={
            "explicit": {"directions": [], "negative_topics": []},
            "inferred": {"directions": [], "negative_topics": []},
            "temporary": {
                "directions": [
                    {"name": "Expired Topic", "weight": 0.6, "expires_at": yesterday},
                    {"name": "Fresh Topic", "weight": 0.6, "expires_at": tomorrow},
                ]
            },
        },
    )
    _, positives, _ = build_context_keywords(profile)  # type: ignore[arg-type]
    assert "Fresh Topic" in positives
    assert "Expired Topic" not in positives


def test_effective_holder_ttl_uses_ollama_timeout_when_ollama_provider() -> None:
    settings = Settings(
        llm_provider="ollama",
        openai_timeout_seconds=60,
        ollama_timeout_seconds=240,
        llm_semaphore_holder_ttl=120,
    )
    assert effective_holder_ttl(settings) >= 270


def test_workspace_overrides_survive_corrupted_json(tmp_path: Path) -> None:
    (tmp_path / "model.json").write_text("{corrupted json", encoding="utf-8")
    base = Settings(single_user_mode=True, workspace_settings_dir=tmp_path)
    resolved = with_workspace_overrides(base)
    assert resolved.llm_provider == base.llm_provider


def test_probe_ollama_readiness_handles_latest_tag_and_malformed_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        llm_provider="ollama",
        ollama_base_url="http://127.0.0.1:11434",
        minicpm_text_model="openbmb/minicpm5-2b",
    )

    class OkResp:
        content = b'{"models":[{"name":"openbmb/minicpm5-2b:latest"}]}'

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {"models": [{"name": "openbmb/minicpm5-2b:latest"}]}

    monkeypatch.setattr(httpx, "get", lambda *a, **kw: OkResp())
    info = probe_ollama_readiness(settings)
    assert info["provider"] == "ollama"

    class BadResp:
        content = b'{"models":null}'

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {"models": None}

    monkeypatch.setattr(httpx, "get", lambda *a, **kw: BadResp())
    with pytest.raises(LlmUnavailableError):
        probe_ollama_readiness(settings)


def test_crossref_parse_works_survives_malformed_date_parts() -> None:
    source = CrossrefSource()
    response = httpx.Response(
        200,
        json={
            "message": {
                "items": [
                    {
                        "DOI": "10.1000/test",
                        "title": ["Robust Paper"],
                        "issued": {"date-parts": [None]},
                    }
                ]
            }
        },
    )
    items = source._parse_works(response)  # noqa: SLF001
    assert len(items) == 1
    assert items[0].raw["date_precision"] == "year"


def test_translate_abstract_part_handles_latex_without_json_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.llm_service import LlmService

    llm = LlmService(Settings(llm_provider="ollama", minicpm_text_model="openbmb/minicpm5-2b:2b"))
    replies = iter(
        [
            "We optimize $\\mathcal{L}(\\alpha)$ with 98.4% accuracy.",
            "我们优化了损失函数 $\\mathcal{L}(\\alpha)$，准确率达到 98.4%。",
        ]
    )
    monkeypatch.setattr(llm, "_create_completion", lambda *a, **kw: next(replies))
    translated = llm.translate_abstract_part(
        "We optimize $\\mathcal{L}(\\alpha)$ with 98.4% accuracy."
    )
    assert "损失函数" in translated
    assert "\\mathcal{L}(\\alpha)" in translated


def test_summarize_subscription_news_enforces_chinese_and_full_article_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.llm_service import LlmService

    llm = LlmService(Settings(llm_provider="ollama", minicpm_text_model="openbmb/minicpm5-2b:2b"))
    replies = iter(
        [
            "OpenAI's chief scientist warned about an AI arms race.",
            (
                "**核心结论**：OpenAI 首席科学家呼吁为前沿 AI 设立安全停止点。\n"
                "- 担忧无序军备竞赛带来失控风险。\n"
                "- 建议建立可验证的安全边界。"
            ),
        ]
    )
    monkeypatch.setattr(llm, "_create_completion", lambda *a, **kw: next(replies))
    summary = llm.summarize_subscription_news(
        "OpenAI chief scientist warning",
        "Full article content " * 40,
        full_article=True,
    )
    assert "核心结论" in summary
    assert "安全停止点" in summary


def test_fetch_news_article_text_extracts_full_html_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import desktop_reading

    long_para = (
        "OpenAI chief scientist Jakub Pachocki discussed safety thresholds and compute governance "
        "in an extended interview covering frontier reasoning models, verification benchmarks, and "
        "international coordination to avoid unchecked AI arms races across leading laboratories. "
    ) * 4
    html = f"<html><body><article><h1>Stopping Point</h1><p>{long_para}</p></article></body></html>"

    class FakeResp:
        headers = {"content-type": "text/html; charset=utf-8"}
        text = html

    monkeypatch.setattr(desktop_reading, "fetch_public_http", lambda *a, **kw: FakeResp())
    body = desktop_reading.fetch_news_article_text("https://example.org/story", "PersonaRadar/1.0")
    assert body is not None
    assert "Jakub Pachocki" in body
    assert len(body) >= 360


def test_desktop_paper_read_state_filtering_and_mark_all_read_against_real_tables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    from sqlalchemy import JSON, BigInteger, Column, Integer, MetaData, Table, create_engine
    from sqlalchemy.dialects.postgresql import ARRAY, JSONB
    from sqlalchemy.orm import Session

    from app.api.routes import desktop_delivery, member_portal
    from app.api.security import MemberPrincipal
    from app.db.models import (
        DesktopReadingState,
        FeishuChat,
        MemberBookmark,
        MemberChatSubscription,
        MemberFeedback,
        MemberProfile,
        MemberRecommendation,
        Paper,
        PaperComment,
        PaperSummary,
    )

    engine = create_engine("sqlite://")
    engine.dialect.colspecs = {**engine.dialect.colspecs, ARRAY: JSON, JSONB: JSON}
    meta = MetaData()
    from app.db.models_zotero import ZoteroExport

    for model in (
        FeishuChat,
        MemberProfile,
        MemberChatSubscription,
        Paper,
        PaperSummary,
        MemberRecommendation,
        MemberFeedback,
        MemberBookmark,
        PaperComment,
        DesktopReadingState,
        ZoteroExport,
    ):
        table = model.__table__.to_metadata(meta)
        for col in table.columns:
            if isinstance(col.type, (ARRAY, JSONB)):
                col.type = JSON()
            elif isinstance(col.type, BigInteger):
                col.type = Integer()
    for name in ("member_digest_runs", "job_runs", "paper_reviews"):
        Table(name, meta, Column("id", Integer, primary_key=True))

    try:
        meta.create_all(engine)

        now = datetime.now(UTC)
        with Session(engine) as session:
            session.add(FeishuChat(chat_id="local", chat_name="Local", enabled=True))
            session.add(
                MemberProfile(
                    id=1,
                    primary_chat_id="local",
                    open_id="local-scholar",
                    name="Scholar",
                    research_direction="AI",
                    keywords=["llm"],
                    negative_keywords=[],
                    profile_data={},
                    enabled=True,
                )
            )
            session.add_all(
                [
                    Paper(
                        id=11,
                        source="arxiv",
                        external_id="2601.00011",
                        title="Unread Paper",
                        abstract="Unread abstract",
                        authors=["Alice"],
                        url="https://arxiv.org/abs/2601.00011",
                        categories=["cs.AI"],
                        published_at=now,
                        raw={},
                    ),
                    Paper(
                        id=12,
                        source="arxiv",
                        external_id="2601.00012",
                        title="Read Paper",
                        abstract="Read abstract",
                        authors=["Bob"],
                        url="https://arxiv.org/abs/2601.00012",
                        categories=["cs.AI"],
                        published_at=now,
                        raw={},
                    ),
                ]
            )
            session.add_all(
                [
                    MemberRecommendation(
                        id=101,
                        chat_id="local",
                        member_profile_id=1,
                        paper_id=11,
                        score=90,
                        reason="Relevant",
                        rank=1,
                        channel="digest",
                        status="pushed",
                        recommended_at=now,
                        pushed_at=now,
                    ),
                    MemberRecommendation(
                        id=102,
                        chat_id="local",
                        member_profile_id=1,
                        paper_id=12,
                        score=88,
                        reason="Relevant too",
                        rank=2,
                        channel="digest",
                        status="pushed",
                        recommended_at=now,
                        pushed_at=now,
                    ),
                ]
            )
            session.add(
                DesktopReadingState(kind="papers", identity="102", read_at=now)
            )
            session.commit()

            desktop_settings = Settings(desktop_managed=True, single_user_mode=True)
            monkeypatch.setattr(member_portal, "get_settings", lambda: desktop_settings)
            monkeypatch.setattr(desktop_delivery, "get_settings", lambda: desktop_settings)
            principal = MemberPrincipal(
                account_id=1,
                username="local-scholar",
                open_id="local-scholar",
            )

            unread = member_portal.list_recommendations(
                principal,
                session,
                q=None,
                status="pushed",
                recommendation_id=None,
                recent_days=7,
                read_state="unread",
                direction_id=None,
                page=1,
                page_size=20,
            )
            assert unread["total"] == 1
            assert [item["id"] for item in unread["items"]] == [101]
            assert unread["items"][0]["read_at"] is None

            read = member_portal.list_recommendations(
                principal,
                session,
                q=None,
                status="pushed",
                recommendation_id=None,
                recent_days=7,
                read_state="read",
                direction_id=None,
                page=1,
                page_size=20,
            )
            assert read["total"] == 1
            assert [item["id"] for item in read["items"]] == [102]
            assert read["items"][0]["read_at"] is not None

            all_papers = member_portal.list_recommendations(
                principal,
                session,
                q=None,
                status="pushed",
                recommendation_id=None,
                recent_days=7,
                read_state="all",
                direction_id=None,
                page=1,
                page_size=20,
            )
            assert all_papers["total"] == 2

            marked_identities: list[str] = []

            def fake_save_reading_state(db: Session, kind: str, identity: str, **changes: object):
                marked_identities.append(identity)
                db.merge(DesktopReadingState(kind=kind, identity=identity, **changes))

            monkeypatch.setattr(desktop_delivery, "save_reading_state", fake_save_reading_state)
            first_mark = desktop_delivery.mark_all_papers_read(principal, session, recent_days=7)
            assert first_mark == {"marked": 1}
            assert marked_identities == ["101"]

            second_mark = desktop_delivery.mark_all_papers_read(principal, session, recent_days=7)
            assert second_mark == {"marked": 0}
    finally:
        engine.dispose()


def test_crossref_window_search_uses_select_and_retries_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime
    from unittest.mock import patch

    import httpx

    from app.services.sources import crossref as crossref_mod

    monkeypatch.setattr(crossref_mod.time, "sleep", lambda _s: None)
    ok = httpx.Response(
        200,
        request=httpx.Request("GET", "https://api.crossref.org/works"),
        json={
            "message": {
                "items": [
                    {
                        "DOI": "10.1000/test",
                        "title": ["Memory Management for LLMs"],
                        "abstract": "We study efficient memory decay.",
                        "issued": {"date-parts": [[2026, 12, 1]]},
                    }
                ]
            }
        },
    )
    calls: list[dict[str, object]] = []

    def fake_get(url: str, **kwargs: object) -> httpx.Response:
        calls.append(kwargs)
        if len(calls) == 1:
            raise httpx.ReadTimeout("timed out")
        return ok

    with patch("app.services.sources.crossref.httpx.get", side_effect=fake_get):
        hits = CrossrefSource().search_window("LLM memory", datetime(2026, 11, 7, tzinfo=UTC), 5)

    assert len(calls) == 2
    assert "select" in calls[0]["params"]  # type: ignore[operator]
    assert len(hits) == 1
    assert hits[0].external_id == "10.1000/test"


def test_semantic_scholar_search_retries_429_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import patch

    import httpx

    from app.services.sources import semantic_scholar as s2_mod

    monkeypatch.setattr(s2_mod.time, "sleep", lambda _s: None)
    req = httpx.Request("GET", "https://api.semanticscholar.org/graph/v1/paper/search")
    responses = iter(
        [
            httpx.Response(429, request=req, headers={"Retry-After": "1"}),
            httpx.Response(
                200,
                request=req,
                json={
                    "data": [
                        {
                            "paperId": "s2-1",
                            "title": "Efficient Agent Memory",
                            "abstract": "Summary",
                            "year": 2026,
                        }
                    ]
                },
            ),
        ]
    )

    with patch(
        "app.services.sources.semantic_scholar.httpx.get",
        side_effect=lambda *a, **k: next(responses),
    ):
        hits = s2_mod.SemanticScholarSource().search("agent memory", max_results=5)

    assert len(hits) == 1
    assert hits[0].external_id == "s2-1"


def test_goal_plan_s2_429_falls_back_to_arxiv_and_crossref_with_pubmed_hits() -> None:
    from datetime import UTC, datetime
    from unittest.mock import Mock, patch

    import httpx

    from app.schemas.llm import GoalPlan
    from app.services.arxiv_service import ArxivPaper
    from app.services.pipeline import PipelineService
    from app.services.sources.base import PaperCandidate

    arxiv = Mock()
    arxiv.search.side_effect = [
        [],
        [
            ArxivPaper(
                external_id="2612.01234",
                title="Efficient LLM Memory",
                abstract="Memory management for LLMs.",
                authors=["Alice"],
                url="https://arxiv.org/abs/2612.01234",
                pdf_url=None,
                categories=["cs.AI"],
                published_at=datetime.now(UTC),
                raw={},
            )
        ],
    ]
    service = PipelineService(
        Mock(),
        Settings(_env_file=None),
        arxiv_service=arxiv,
        llm_service=Mock(),
    )
    pubmed = Mock()
    pubmed.search_window.return_value = [
        PaperCandidate("pubmed", "pm1", "Unrelated memory study", [], "Abstract", "")
    ]
    s2 = Mock()
    req = httpx.Request("GET", "https://api.semanticscholar.org/graph/v1/paper/search")
    s2.search_window.side_effect = httpx.HTTPStatusError(
        "429", request=req, response=httpx.Response(429, request=req)
    )
    crossref = Mock()
    crossref.search_window.return_value = [
        PaperCandidate("crossref", "10.1/mem", "Decay Memory Control", [], "Abstract", "")
    ]
    service._sources = {"pubmed": pubmed, "semantic_scholar": s2, "crossref": crossref}
    plan = GoalPlan(
        sources=["pubmed", "semantic_scholar"],
        queries=["LLM lightweight memory management"],
        lookback_days=30,
        rationale="test",
    )
    with patch.object(
        service,
        "_shortlist_and_screen",
        side_effect=lambda pool, *_, **kw: (pool, {}, [], len(pool)),
    ):
        discovery = service._discover_from_goal_plan(plan, [], 5)

    assert discovery.source == "goal_plan:pubmed,semantic_scholar,arxiv,crossref"
    assert {"pm1", "2612.01234", "10.1/mem"} == {item.external_id for item in discovery.candidates}
    assert arxiv.search.call_count == 2
    assert arxiv.search.call_args_list[1].kwargs.get("relaxed") is True
    assert discovery.fallback_reason == (
        "Semantic Scholar 公共限流（HTTP 429，未配置 API Key 时共享额度易触发，"
        "可稍后重试或在「设置 → 连接」配置 API Key），已改查 arXiv 和 Crossref"
    )
    assert discovery.source_failure_details["semantic_scholar"]["code"] == "rate_limited"
    assert "HTTP 429" in discovery.source_failure_details["semantic_scholar"]["message"]


def test_paper_comments_chat_fk_cascades_and_single_alembic_head() -> None:
    from alembic.script import ScriptDirectory

    from app.db.models import PaperComment

    fks = [fk for fk in PaperComment.__table__.foreign_keys if fk.parent.name == "chat_id"]
    assert len(fks) == 1
    assert fks[0].ondelete == "CASCADE"

    alembic_dir = Path(__file__).resolve().parents[1] / "alembic"
    heads = ScriptDirectory(str(alembic_dir)).get_heads()
    assert len(heads) == 1


def test_paper_review_retry_uses_atomic_redis_incr_with_ttl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api.routes import paper_insights
    from app.api.security import MemberPrincipal

    eval_calls: list[tuple[str, int, str, int]] = []

    class EvalRedis:
        def eval(self, script: str, numkeys: int, key: str, ttl: int) -> int:
            eval_calls.append((script, numkeys, key, ttl))
            return 1

    monkeypatch.setattr(paper_insights, "get_redis", lambda: EvalRedis())
    monkeypatch.setattr(
        paper_insights,
        "get_settings",
        lambda: Settings(_env_file=None, paper_review_retry_per_minute=3),
    )
    monkeypatch.setattr(
        "app.services.material_candidates.paper_readable", lambda _s, _p, _a: True
    )
    monkeypatch.setattr(
        paper_insights,
        "retry_paper",
        lambda _s, paper_id, *, requested_by: {
            "task_id": f"task-{paper_id}",
            "status": "queued",
            "generation": 1,
            "requested_by": requested_by,
        },
    )

    class StubSession:
        def get(self, _model: object, _pk: int) -> object:
            return SimpleNamespace(id=7)

    result = paper_insights.retry_member_review(
        7,
        MemberPrincipal(account_id=1, username="u", open_id="ou_1"),
        StubSession(),  # type: ignore[arg-type]
    )
    assert result["task_id"] == "task-7"
    assert len(eval_calls) == 1
    assert eval_calls[0][1] == 1 and eval_calls[0][3] == 120
