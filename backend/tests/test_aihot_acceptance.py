"""Synthetic cross-feature acceptance: production F3/F4 and correction paths."""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from app.api.security import AdminPrincipal
from app.core.config import Settings
from app.db.models import NewsFeed, NewsItem, TopicReport
from app.services.hot_projection import build_hot_ranking, load_hot_event, prepare_observations
from app.services.news_pipeline import NewsPipelineService
from app.services.source_notices import apply_ingested_notice, record_source_notice
from app.services.topics import ensure_valid_evidence, report_data
from app.workers.topic_tasks import _collapse_same_facts

pytestmark = pytest.mark.integration


def test_yesterday_aihot_rss_double_links_and_no_paper_quota(hot_fixture, aihot_redis, monkeypatch):
    import json
    import os
    from pathlib import Path
    from zoneinfo import ZoneInfo

    from sqlalchemy import func

    from app.db.models import JobRun, MemberProfile, MemberRecommendation, NewsPushLog, Paper
    from app.schemas.llm import NewsAnalysis
    from app.services.news_rss import FeedFetchResult, ParsedNewsEntry

    f = hot_fixture
    monkeypatch.setattr("app.core.redis.get_redis", lambda: aihot_redis)
    yesterday = datetime.now(ZoneInfo("Asia/Shanghai")).replace(hour=12, minute=0) - timedelta(
        days=1
    )
    entries = [
        ParsedNewsEntry(
            external_id=f"synthetic-{offset}",
            title=f"合成模型 {offset}",
            summary="合成多模态研究方法与评测结果，保留足够长度的技术摘要。",
            url=f"https://aihot.news/items/synthetic-{offset}",
            author="AIHOT",
            published_at=(yesterday + timedelta(days=offset)).astimezone(UTC),
            raw={
                "provider": "aihot",
                "provider_item_id": f"synthetic-{offset}",
                "original_source_name": "合成实验室",
            },
            original_url=f"https://example.com/research-{offset}",
        )
        for offset in (-1, 0, 1)
    ]
    rss, llm, feishu = Mock(), Mock(), Mock()
    rss.fetch_feed_result.return_value = FeedFetchResult(
        entries=entries,
        not_modified=False,
        etag='"synthetic"',
        checked_at=f["now"],
        content_fetched_at=f["now"],
    )
    llm.analyze_news.return_value = NewsAnalysis(summary_zh="合成中文摘要", matches=[])
    feishu.send_card.return_value = "synthetic-news-receipt"
    with f["factory"]() as session:
        profile = session.scalar(select(MemberProfile).where(MemberProfile.open_id == "hot_self"))
        llm.analyze_news.return_value = NewsAnalysis(
            summary_zh="合成中文摘要",
            matches=[{"member_profile_id": profile.id, "score": 80, "reason": "合成研究相关"}],
        )
        for item in session.scalars(select(NewsItem)):
            item.published_at = f["now"] - timedelta(days=4)
        feeds = [session.get(NewsFeed, fid) for fid in f["feeds"]]
        feeds[0].url = "https://aihot.news/feed.xml"
        feeds[1].url = "https://aihot.news/feed/category/paper.xml"
        feeds[2].enabled = False
        session.commit()
        pipeline = NewsPipelineService(
            session,
            settings=f["settings"],
            llm=llm,
            rss_service=rss,
            feishu=feishu,
            connect_limiter=False,
        )
        assert pipeline.ingest()["stored"] == 6
        job = JobRun(kind="news_digest", chat_id="hot_chat", digest_date=yesterday.date())
        session.add(job)
        session.commit()
        prepared = pipeline.prepare(job)
        assert prepared["prepared"] == 1
        pipeline.push(job)
        pipeline.push(job)
        assert feishu.send_card.call_count == 1
        card = feishu.send_card.call_args.args[1]
        text = json.dumps(card, ensure_ascii=False)
        assert "https://aihot.news/items/synthetic-0" in text
        assert "https://example.com/research-0" in text
        assert "synthetic-1" not in text and "synthetic--1" not in text
        assert session.scalar(select(func.count()).select_from(NewsPushLog)) == 1
        assert session.scalar(select(func.count()).select_from(Paper)) == 0
        assert session.scalar(select(func.count()).select_from(MemberRecommendation)) == 0
        if output := os.environ.get("AIHOT_ACCEPTANCE_OUTPUT"):
            (Path(output) / "mock-news-card.json").write_text(
                json.dumps(
                    {"synthetic": True, "card": card, "http_calls": 1}, ensure_ascii=False, indent=2
                ),
                encoding="utf-8",
            )


@pytest.mark.parametrize("mode", ["free", "gptr", "legacy"])
@pytest.mark.parametrize("mixed", [False, True])
def test_real_report_worker_ai_news_and_mixed_modes(
    aihot_db, aihot_redis, monkeypatch, mode, mixed
):
    from sqlalchemy import func

    from app.schemas.topics import TopicPlan, TopicReportBody
    from app.workers import topic_tasks

    now = datetime.now(UTC)
    settings = Settings(_env_file=None, topic_search_mode=mode)
    llm = semantic_llm()
    llm.plan_topic.return_value = TopicPlan(queries=["合成模型"])
    ai = {
        "candidate_key": "ai",
        "provider": "aihot",
        "provider_item_id": "synthetic",
        "kind": "ai_news",
        "title": "模型 发布 v1",
        "url": "https://aihot.news/items/synthetic",
        "content": "模型 发布 v1，包含足够的多模态研究方法、实验数据及实际结果供验证。",
        "original_url": "https://example.com/release",
        "citable": True,
        "published_at": now.isoformat(),
        "fetched_at": now.isoformat(),
    }
    classic = [
        {
            "candidate_key": kind,
            "kind": kind,
            "provider": "crossref" if kind == "paper" else "tavily",
            "title": "合成材料研究",
            "content": "合成材料的研究方法与实验结果提供了具体可引用的证据。",
            "url": f"https://example.org/{kind}",
            "citable": True,
        }
        for kind in ("paper", "web")
    ]

    def score(topic, instructions, candidates, *, pass_index):
        return [
            {
                "candidate_key": r["candidate_key"],
                "score": 80,
                "model": "synthetic",
                "concept_match": r["candidate_key"] != "rejected",
                "sufficient_evidence": True,
                "reason": "合成评分",
            }
            for r in candidates
        ]

    llm.score_topic_sources.side_effect = score
    from app.schemas.topics import TopicReportReview

    llm.review_topic.return_value = TopicReportReview(issues=[], missing_requirements=[])
    llm.write_topic.side_effect = lambda context: TopicReportBody(
        summary="合成报告",
        sections=[
            {
                "title": "验证",
                "content": "仅使用通过评分的资料",
                "source_ids": [s["id"] for s in context["sources"]],
            }
        ],
    )
    collector = Mock(
        return_value=(
            [
                ai,
                {
                    **ai,
                    "candidate_key": "rejected",
                    "provider_item_id": "bad",
                    "url": "https://aihot.news/items/bad",
                },
            ],
            [],
            [{"provider": "aihot", "endpoint": "hot-topics", "status": "error"}],
        )
    )
    generic = Mock(return_value=(classic, []))
    monkeypatch.setattr(topic_tasks, "SessionLocal", aihot_db)
    monkeypatch.setattr(topic_tasks, "get_settings", lambda: settings)
    monkeypatch.setattr(topic_tasks, "LlmService", lambda: llm)
    monkeypatch.setattr(topic_tasks, "collect_sources", generic)
    monkeypatch.setattr(topic_tasks, "collect_with_gptr", generic)
    monkeypatch.setattr("app.services.aihot.collect_aihot_topic_sources", collector)
    monkeypatch.setattr("app.core.redis.get_redis", lambda: aihot_redis)
    with aihot_db() as session:
        report = TopicReport(
            owner_key="admin:synthetic",
            owner_name="synthetic",
            topic="模型发布",
            instructions="合成验收",
            source_types=["ai_news", "paper", "web"] if mixed else ["ai_news"],
            status="queued",
        )
        session.add(report)
        session.commit()
        report_id = report.id
    topic_tasks.run_topic.run("report", report_id, 1)
    with aihot_db() as session:
        report = session.get(TopicReport, report_id)
        assert report.status == "completed", report.error
        accepted = [s for s in report.sources if s["citable"]]
        assert {s["kind"] for s in accepted} == (
            {"ai_news", "paper", "web"} if mixed else {"ai_news"}
        )
        assert not next(s for s in report.sources if s["candidate_key"] == "rejected")["citable"]
        assert len(llm.score_topic_sources.call_args_list) == 2
        assert generic.call_count == int(mixed)
        assert any(d.get("status") == "error" for d in report.search_diagnostics)
        assert session.scalar(select(func.count()).select_from(NewsItem)) == 0
        written = llm.write_topic.call_args.args[0]["sources"]
        assert all(s["candidate_key"] != "rejected" for s in written)


def test_regrouping_keeps_publisher_first_seen_history(hot_fixture):
    from app.db.models import ContentFact, HotObservation, HotPublisherFirstSeen
    from app.services.content_events import ContentRecord, FactGroup, persist_fact_groups

    f = hot_fixture
    records = [
        ContentRecord(key=str(i), title="模型发布", summary="合成事实", url=f"https://s{i}.com/a")
        for i in range(2)
    ]
    with f["factory"]() as session:
        assigned = persist_fact_groups(
            session, records, [FactGroup(str(i) * 64, str(i), str(i), [str(i)]) for i in range(2)]
        )
        for i in range(2):
            fact = session.get(ContentFact, assigned[str(i)])
            obs = session.scalar(
                select(HotObservation).where(HotObservation.news_item_id == f["items"][i])
            )
            obs.fact_id = fact.id
            session.add(
                HotPublisherFirstSeen(
                    event_id=fact.event_id,
                    feed_id=obs.feed_id,
                    publisher_key=obs.publisher_key,
                    first_observed_at=f["now"] - timedelta(hours=10 + i),
                    first_source_at=obs.source_at,
                    bootstrap=True,
                )
            )
        session.commit()
        merged = persist_fact_groups(
            session, records, [FactGroup("m" * 64, "merged", "0", ["0", "1"])]
        )
        assert merged["0"] == merged["1"]
        event = session.get(ContentFact, merged["0"]).event_id
        history = list(
            session.scalars(
                select(HotPublisherFirstSeen).where(HotPublisherFirstSeen.event_id == event)
            )
        )
        assert len(history) == 2
        assert all(
            row.bootstrap and row.first_observed_at <= f["now"] - timedelta(hours=10)
            for row in history
        )


def test_publisher_alias_reprocess_keeps_first_seen_and_is_idempotent(hot_fixture):
    from sqlalchemy import func

    from app.db.models import ContentIdentity, HotObservation, HotPublisherFirstSeen

    f = hot_fixture
    earlier = f["now"] - timedelta(hours=20)
    with f["factory"]() as session:
        item = session.get(NewsItem, f["items"][0])
        item.original_url = "https://x.com/ArtificialAnlys/status/123"
        item.hot_processed_hash = None
        observation = session.scalar(
            select(HotObservation).where(HotObservation.news_item_id == item.id)
        )
        observation.publisher_key = "account:x:artificialanlys"
        session.add(
            HotPublisherFirstSeen(
                event_id=f["event_id"],
                feed_id=item.feed_id,
                publisher_key=observation.publisher_key,
                first_observed_at=earlier,
                first_source_at=item.published_at,
                bootstrap=True,
            )
        )
        session.commit()
        settings = f["settings"].model_copy(
            update={
                "hot_publisher_aliases_json": (
                    '{"account:x:artificialanlys":"domain:artificialanalysis.ai"}'
                )
            }
        )
        assert prepare_observations(session, settings, now=f["now"]) >= 1
        session.commit()
        history = session.scalar(
            select(HotPublisherFirstSeen).where(
                HotPublisherFirstSeen.publisher_key == "domain:artificialanalysis.ai"
            )
        )
        assert history.first_observed_at == earlier
        assert history.bootstrap
        identities = session.scalar(select(func.count()).select_from(ContentIdentity))
        assert prepare_observations(session, settings, now=f["now"]) == 0
        session.commit()
        assert session.scalar(select(func.count()).select_from(ContentIdentity)) == identities


def semantic_llm():
    llm = Mock()
    llm.model_in_use.return_value = "synthetic"

    def extract(records):
        return [
            {
                **r,
                "subjects": ["模型"],
                "action": "发布",
                "object": "",
                "version": "v2" if "v2" in r["title"] else "v1",
                "event_date": "",
                "evidence": "模型",
            }
            for r in records
        ]

    llm.extract_content_facts.side_effect = extract

    def classify(pairs):
        return [
            {
                "relation": "development"
                if ("v2" in p["left"]) != ("v2" in p["right"])
                else "same_fact",
                "confidence": 0.99,
                "left_evidence": "模型",
                "right_evidence": "模型",
            }
            for p in pairs
        ]

    llm.classify_content_pairs.side_effect = classify
    return llm


def test_news_topic_hot_shared_facts_and_correction_visibility(aihot_db, aihot_redis, monkeypatch):
    settings = Settings(_env_file=None)
    monkeypatch.setattr("app.workers.topic_tasks.get_settings", lambda: settings)
    monkeypatch.setattr("app.core.redis.get_redis", lambda: aihot_redis)
    llm = semantic_llm()
    now = datetime.now(UTC)
    with aihot_db() as session:
        rows = []
        sources = []
        for i in range(4):
            feed = NewsFeed(
                name="Synthetic " + str(i),
                url=f"https://source{i}.com/rss",
                enabled=True,
                source_kind="official_rss",
                last_success_at=now,
            )
            session.add(feed)
            session.flush()
            version = "v2" if i == 3 else "v1"
            item = NewsItem(
                feed_id=feed.id,
                external_id=str(i),
                title="模型 发布 " + version,
                summary="模型 发布 "
                + version
                + "：这段合成摘要提供了明确的实验能力与可核查的技术证据。",
                url=f"https://source{i}.com/a",
                published_at=now - timedelta(hours=1),
                raw={
                    "provider": "aihot",
                    "provider_item_id": str(i),
                    "original_source_name": feed.name,
                },
                original_url=f"https://source{i}.com/a",
                content_hash=str(i) * 64,
            )
            session.add(item)
            session.flush()
            rows.append((item, feed))
            sources.append(
                {
                    "candidate_key": str(i),
                    "id": i + 1,
                    "title": item.title,
                    "content": item.summary,
                    "url": item.url,
                    "original_url": item.original_url,
                    "kind": "ai_news",
                    "provider": "aihot",
                    "provider_item_id": str(i),
                    "published_at": item.published_at.isoformat(),
                    "fetched_at": now.isoformat(),
                    "citable": True,
                    "content_hash": item.content_hash,
                }
            )
        session.commit()
        pipeline = NewsPipelineService(session, settings=settings, llm=llm, connect_limiter=False)
        kept = pipeline._group_rows(rows)
        assert len(kept) == 2
        assert len({item.event_fact_id for item, _ in rows[:3]}) == 1
        assert rows[3][0].event_fact_id != rows[0][0].event_fact_id
        grouped = _collapse_same_facts(sources, llm, session)
        assert sum(s["citable"] for s in grouped) == 2
        assert len({s["event"]["event_key"] for s in grouped}) == 1
        assert len({s["event"]["event_id"] for s in grouped}) == 1
        session.commit()
        assert prepare_observations(session, settings, now, llm=llm) == 4
        session.commit()
        snapshot = build_hot_ranking(session, [feed.id for _, feed in rows], settings, now=now)
        session.commit()
        assert len(snapshot.entries) == 1 and snapshot.entries[0]["source_count"] == 4
        detail = load_hot_event(
            session, str(snapshot.entries[0]["event_id"]), [rows[0][1].id], settings, now
        )
        assert (
            detail and len(detail["reports"]) == 1 and detail["reports"][0]["url"] == rows[0][0].url
        )
        report = TopicReport(
            owner_key="admin:teacher",
            owner_name="teacher",
            topic="模型",
            instructions="synthetic",
            source_types=["ai_news"],
            status="completed",
            sources=sources,
            report={"summary": "合成旧报告", "sections": []},
        )
        session.add(report)
        session.commit()
        record_source_notice(
            session,
            provider="aihot",
            external_kind="item",
            external_id="0",
            action="withdrawn",
            reason="synthetic withdrawal",
            reference_url=None,
            actor_key="test",
        )
        session.commit()
        assert report_data(report, AdminPrincipal(None, "teacher"), detail=True)["report"] == {}
        from fastapi import HTTPException

        with pytest.raises(HTTPException):
            ensure_valid_evidence(session, report)
        assert (
            load_hot_event(
                session, str(snapshot.entries[0]["event_id"]), [rows[0][1].id], settings, now
            )
            is None
        )
        rows[0][0].raw = {"provider": "aihot", "provider_item_id": "0"}
        rows[0][0].summary = "upstream cache replay"
        apply_ingested_notice(session, rows[0][0], now + timedelta(hours=1))
        assert rows[0][0].raw["withdrawn"] and not rows[0][0].summary
