import logging
import time
from contextlib import nullcontext
from datetime import UTC, datetime
from threading import Event, Thread
from typing import Any, cast

from sqlalchemy import delete, select, update

from app.core.config import get_settings
from app.db.models import (
    KbEntry,
    KnowledgeBase,
    TopicDelivery,
    TopicDiscussion,
    TopicReport,
)
from app.db.session import SessionLocal
from app.schemas.topics import AcademicConfig
from app.services.academic_pipeline import (
    AcademicPipelineError,
    coverage,
    merge_and_rank,
    prompt_documents,
    sanitize_kb_entries,
    to_sources,
    validate_survey_citations,
)
from app.services.academic_search import build_queries, search_crossref
from app.services.feishu_service import FeishuService
from app.services.llm_service import LlmService
from app.services.topic_gptr import TopicSearchConfigError, collect_with_gptr
from app.services.topic_sources import collect_sources
from app.services.topics import expire_stale, validate_citations
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)
TASK_MODELS: dict[str, type[TopicReport] | type[TopicDelivery] | type[TopicDiscussion]] = {
    "report": TopicReport,
    "delivery": TopicDelivery,
    "question": TopicDiscussion,
}


def enqueue_topic(
    kind: str, row_id: str, generation: int, *, session: Any | None = None
) -> None:
    try:
        run_topic.apply_async(
            args=[kind, row_id, generation], queue="topic_research" if kind == "report" else "llm"
        )
    except Exception:
        model = TASK_MODELS[kind]
        ctx = nullcontext(session) if session is not None else SessionLocal()
        with ctx as db:
            db.execute(
                update(model)
                .where(
                    model.id == row_id,
                    model.generation == generation,
                    model.status == "queued",
                )
                .values(status="failed", error="任务队列暂不可用，请稍后重试")
            )
            db.commit()


def _update(kind: str, row_id: str, generation: int, **values: Any) -> None:
    model = TASK_MODELS[kind]
    with SessionLocal() as session:
        session.execute(
            update(model)
            .where(
                model.id == row_id,
                model.generation == generation,
                model.status.in_(["running", "sending"]),
            )
            .values(**values)
        )
        session.commit()


def _collapse_same_facts(
    sources: list[dict[str, Any]],
    llm: LlmService | None = None,
    session: Any = None,
) -> list[dict[str, Any]]:
    from app.core.redis import get_redis
    from app.db.models import ContentFact
    from app.services.aihot import _parse_dt
    from app.services.content_events import (
        ContentRecord,
        group_content_facts,
        group_with_llm,
        persist_fact_groups,
    )

    records: list[ContentRecord] = []
    for source in sources:
        if not source.get("citable"):
            continue
        key = str(source.get("candidate_key") or source.get("url") or source.get("id") or "")
        if not key:
            continue
        source["candidate_key"] = key
        records.append(
            ContentRecord(
                key=key,
                title=str(source.get("title") or ""),
                summary=str(source.get("content") or ""),
                url=str(source.get("url") or ""),
                original_url=str(source.get("original_url") or "") or None,
                provider_item_id=str(source.get("provider_item_id") or "") or None,
                story_id=str(source.get("provider_story_id") or "") or None,
                doi=str(source.get("doi") or "") or None,
                published_at=_parse_dt(str(source.get("published_at") or "")),
                content_updated_at=_parse_dt(str(source.get("fetched_at") or "")),
                kind=str(source.get("kind") or ""),
            )
        )
    groups = (
        group_with_llm(records, llm, get_settings(), cache=get_redis())
        if llm
        else group_content_facts(records, semantic_enabled=False, max_pairs=0)
    )
    by_key = {key: group for group in groups for key in group.member_keys}
    assigned = persist_fact_groups(session, records, groups) if session is not None else {}
    fact_events = (
        {
            f.id: f.event_id
            for f in session.scalars(
                select(ContentFact).where(ContentFact.id.in_(set(assigned.values())))
            )
        }
        if session is not None and assigned
        else {}
    )
    for source in sources:
        group = by_key.get(str(source.get("candidate_key")))
        if group is None:
            continue
        source["event"] = {
            "fact_id": assigned.get(str(source.get("candidate_key"))),
            "event_id": fact_events.get(assigned.get(str(source.get("candidate_key")), "")),
            "event_key": group.event_key,
            "fact_key": group.fact_key,
            "representative_source_id": group.representative_key,
            "related_source_ids": group.member_keys,
            "relation": group.relation,
            "group_version": "content-events-v1",
        }
        if str(source.get("candidate_key")) != group.representative_key:
            source["citable"] = False
    return sources


def _balanced_candidates(sources: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    pools: dict[str, list[dict[str, Any]]] = {}
    for source in sources:
        dimension = str(source.get("query_index", source.get("kind") or "web"))
        pools.setdefault(dimension, []).append(source)
    for pool in pools.values():
        pool.sort(key=lambda source: source.get("support_role", "core") != "core")
    result: list[dict[str, Any]] = []
    while any(pools.values()) and len(result) < limit:
        for pool in pools.values():
            if pool and len(result) < limit:
                result.append(pool.pop(0))
    return result


def _academic_report(row_id: str, generation: int) -> None:
    with SessionLocal() as session:
        row = session.get(TopicReport, row_id)
        assert row is not None
        topic, instructions = row.topic, row.instructions
        config = AcademicConfig.model_validate(row.academic_config or {})
        imported = [document.model_dump() for document in config.imported_documents]
    queries = build_queries(topic, config)
    _update("report", row_id, generation, stage="检索学术文献", queries=queries)
    crossref, warnings = search_crossref(
        queries, config=config, max_results=max(20, config.max_documents)
    )
    documents = merge_and_rank(imported, crossref, topic=topic, config=config)
    if not documents:
        _update(
            "report",
            row_id,
            generation,
            status="failed",
            stage="未找到学术文献",
            error="未获得学术文献；请检查关键词或上传题录。CNKI 自动检索需图书馆/知网书面授权。",
        )
        return
    sources = to_sources(documents)
    cov = coverage(documents, config)
    _update(
        "report",
        row_id,
        generation,
        sources=sources,
        coverage=cov,
        warnings=warnings,
        stage=f"已整理 {len(sources)} 篇学术文献，生成综述",
    )
    llm = LlmService(deadline_monotonic=time.monotonic() + 500)
    from app.services.topic_quality import evaluate_topic_sources

    sources = evaluate_topic_sources(
        sources,
        topic=topic,
        instructions=instructions,
        selected_kinds={"paper"},
        threshold=get_settings().topic_quality_threshold,
        scorer=llm.score_topic_sources,
        enabled=True,
        cache=None,
        model=llm.model_in_use(),
        deadline=time.monotonic() + 120,
    )
    evidence_sources = [
        source
        for source in sources
        if source.get("citable") and source.get("evidence_level") != "metadata"
    ]
    if not evidence_sources:
        _update(
            "report",
            row_id,
            generation,
            status="failed",
            stage="证据不足",
            error="未取得通过相关性筛选的学术摘要/正文，请补充相关资料。",
        )
        return
    try:
        body = llm.write_academic_survey(
            {
                "topic": topic,
                "instructions": instructions,
                "documents": prompt_documents(evidence_sources),
                "coverage": cov,
            }
        )
        validate_survey_citations(body, evidence_sources)
    except Exception as exc:
        logger.warning("Academic survey generation failed: %s", type(exc).__name__)
        _update(
            "report",
            row_id,
            generation,
            status="failed",
            stage="综述生成失败",
            error=(
                str(exc)
                if isinstance(exc, AcademicPipelineError)
                else "学术综述生成失败，请稍后重试"
            ),
        )
        return
    survey_warnings = [*warnings, *[str(item) for item in cov.get("gaps", [])]]
    _update(
        "report",
        row_id,
        generation,
        report={
            **body.model_dump(),
            "quality_review": {"mode": "academic", "warnings": survey_warnings},
        },
        stage="生成问答知识库",
    )
    entries: list[dict[str, object]] = []
    kb_warning = ""
    try:
        draft = llm.generate_kb_entries(
            {
                "topic": topic,
                "survey": body.model_dump(),
                "documents": prompt_documents(evidence_sources),
            }
        )
        entries = sanitize_kb_entries(draft, sources)
        if not entries:
            kb_warning = "问答库未生成有效条目"
    except Exception as exc:
        logger.warning("Academic KB generation failed: %s", type(exc).__name__)
        kb_warning = "问答库生成失败，可查看综述或稍后重试"
    with SessionLocal() as session:
        row = session.scalar(
            select(TopicReport)
            .where(
                TopicReport.id == row_id,
                TopicReport.generation == generation,
                TopicReport.status == "running",
            )
            .with_for_update()
        )
        if row is None:
            return
        kb = session.scalar(select(KnowledgeBase).where(KnowledgeBase.report_id == row_id))
        if kb is None:
            kb = KnowledgeBase(report_id=row_id, title=topic, version=1)
            session.add(kb)
            session.flush()
        else:
            session.execute(delete(KbEntry).where(KbEntry.kb_id == kb.id))
            kb.version += 1
        kb.title = topic
        kb.status = "ready" if entries else "empty"
        for entry in entries:
            session.add(
                KbEntry(
                    kb_id=kb.id,
                    category=str(entry["category"]),
                    question=str(entry["question"]),
                    short_answer=str(entry["short_answer"]),
                    answer_md=str(entry["answer_md"]),
                    citations=[int(item) for item in cast(list[int], entry["citations"])],
                    confidence=str(entry["confidence"]),
                )
            )
        row.sources = sources
        row.report = {
            **body.model_dump(),
            "quality_review": {
                "mode": "academic",
                "warnings": survey_warnings,
                "knowledge_base": {"entries": len(entries)},
            },
        }
        row.coverage = cov
        row.warnings = list(
            dict.fromkeys([*survey_warnings, *([kb_warning] if kb_warning else [])])
        )
        row.status = "completed"
        row.stage = "调研完成"
        row.error = None
        session.commit()


def _report(row_id: str, generation: int) -> None:
    scoring_deadline = time.monotonic() + 500
    with SessionLocal() as session:
        row = session.get(TopicReport, row_id)
        assert row is not None
        topic, instructions, kinds = row.topic, row.instructions, list(row.source_types)
        mode = row.mode
        academic_config = dict(row.academic_config or {})
    if mode == "academic":
        _academic_report(row_id, generation)
        return
    llm: Any = None
    plan = None
    settings = get_settings()
    ai_news = "ai_news" in kinds
    classic = [kind for kind in kinds if kind != "ai_news"]
    retrieval_diagnostics: list[dict[str, Any]] = []
    if settings.topic_search_mode == "tencent" and any(
        k in classic for k in ("web", "news", "industry")
    ):
        from app.services.tencent_search import configured, diagnostic

        if not configured(settings):
            _update(
                "report",
                row_id,
                generation,
                status="failed",
                stage="腾讯搜索未配置",
                error=diagnostic("missing_key"),
            )
            return
    if settings.topic_search_mode == "gptr" and classic:
        _update(
            "report",
            row_id,
            generation,
            stage="检索资料",
            queries=[f"{topic}\n{instructions}"[:250]],
        )
        try:
            sources, warnings = collect_with_gptr(
                topic,
                instructions,
                classic,
                paid={"report_id": row_id, "generation": generation, "topic": topic},
            )
        except TopicSearchConfigError as exc:
            if not ai_news:
                _update(
                    "report",
                    row_id,
                    generation,
                    status="failed",
                    stage="检索未配置",
                    error=str(exc),
                )
                return
            sources, warnings = [], [str(exc)]
        except Exception:
            if not ai_news:
                raise
            sources, warnings = [], ["其他检索来源暂不可用"]
        _update(
            "report",
            row_id,
            generation,
            sources=sources,
            warnings=warnings,
            stage=f"检索与整理证据：已发现 {len(sources)} 条资料",
        )
    elif classic:
        llm = LlmService(deadline_monotonic=scoring_deadline)
        _update("report", row_id, generation, stage="拆解检索问题")
        try:
            plan = llm.plan_topic(topic, instructions)
            queries = list(dict.fromkeys(q.strip()[:250] for q in plan.queries if q.strip()))
        except Exception:
            if not ai_news:
                raise
            queries = [topic[:250]]
        if not queries:
            raise ValueError("No search queries")
        _update("report", row_id, generation, stage="检索资料", queries=queries)

        def progress(sources: list[dict[str, Any]], diagnostics: list[dict[str, Any]]) -> None:
            retrieval_diagnostics[:] = diagnostics
            _update(
                "report",
                row_id,
                generation,
                sources=sources,
                search_diagnostics=diagnostics,
                stage=f"检索与整理证据：已发现 {len(sources)} 条资料",
            )

        try:
            retrieval_options = (
                {"plan": plan.model_dump() if plan else {}}
                if settings.topic_search_mode == "tencent"
                else {}
            )
            sources, warnings = collect_sources(
                queries,
                classic,
                progress,
                paid={"report_id": row_id, "generation": generation, "topic": topic},
                **retrieval_options,
            )
        except TopicSearchConfigError as exc:
            _update(
                "report", row_id, generation, status="failed", stage="检索未配置", error=str(exc)
            )
            return
        except Exception:
            if not ai_news:
                raise
            sources, warnings = [], ["其他检索来源暂不可用"]
    else:
        sources, warnings = [], []
    if mode == "hybrid":
        config = AcademicConfig.model_validate(academic_config)
        crossref, extra_warnings = search_crossref(
            build_queries(topic, config), config=config, max_results=config.max_documents
        )
        documents = merge_and_rank(
            [d.model_dump() for d in config.imported_documents],
            crossref,
            topic=topic,
            config=config,
        )
        sources.extend(to_sources(documents))
        warnings.extend(extra_warnings)
        _update("report", row_id, generation, coverage=coverage(documents, config))
    if ai_news:
        from app.services.aihot import collect_aihot_topic_sources

        extra, extra_warnings, extra_diagnostics = collect_aihot_topic_sources(topic, settings)
        retrieval_diagnostics.extend(extra_diagnostics)
        sources = list(sources) + extra
        warnings = list(warnings) + extra_warnings
        if extra_warnings and not extra and not any(item.get("citable") for item in sources):
            warnings = [
                item if "未覆盖" not in item else "近七天 AIHOT 精选未覆盖该主题"
                for item in warnings
            ]
        _update(
            "report",
            row_id,
            generation,
            search_diagnostics=retrieval_diagnostics,
        )
    sources = _balanced_candidates(sources, 64)
    if sources and llm is None:
        llm = LlmService(deadline_monotonic=scoring_deadline)
    from app.core.redis import get_redis
    from app.services.source_notices import project_sources

    with SessionLocal() as session:
        sources = project_sources(session, sources)
    if settings.topic_quality_enabled and sources:
        from app.services.topic_quality import evaluate_topic_sources

        def scorer(
            topic: str,
            instructions: str,
            candidates: list[dict[str, Any]],
            *,
            pass_index: int,
        ) -> list[dict[str, Any]]:
            try:
                result = llm.score_topic_sources(
                    topic, instructions, candidates, pass_index=pass_index
                )
            except Exception:
                logger.warning("Topic quality scoring failed")
                return []
            return list(result)

        _update("report", row_id, generation, stage="筛选相关资料")
        sources = evaluate_topic_sources(
            sources,
            topic=topic,
            instructions=instructions,
            selected_kinds=set(kinds),
            threshold=settings.topic_quality_threshold,
            scorer=scorer,
            enabled=True,
            cache=get_redis(),
            model=str(llm.model_in_use()),
            deadline=scoring_deadline,
        )
    elif not settings.topic_quality_enabled:
        warnings.append("未启用相关性校验")
    if settings.event_dedup_enabled:
        with SessionLocal() as session:
            sources = _collapse_same_facts(sources, llm, session)
            session.commit()
    for idx, source in enumerate(sources):
        if not source.get("candidate_key"):
            source["candidate_key"] = str(source.get("url") or source.get("id") or f"src-{idx}")
    eligible = [s for s in sources if s.get("citable")]
    eligible.sort(
        key=lambda s: (
            -(s.get("quality", {}).get("score1", 0) + s.get("quality", {}).get("score2", 0))
        )
    )
    selected = {str(s["candidate_key"]) for s in _balanced_candidates(eligible, 24)}
    for index, source in enumerate(sources, 1):
        source["id"] = index
        source["citable"] = bool(source.get("citable") and source.get("candidate_key") in selected)
    source_ids = {str(s.get("candidate_key")): s["id"] for s in sources}
    for source in sources:
        event = source.get("event")
        if event:
            event["representative_source_id"] = source_ids.get(event["representative_source_id"])
            event["related_source_ids"] = [
                source_ids[k] for k in event["related_source_ids"] if k in source_ids
            ]
    providers = {str(s.get("provider") or "unknown") for s in sources}
    diagnostics = retrieval_diagnostics + [
        {"provider": p, "count": sum(s.get("provider", "unknown") == p for s in sources)}
        for p in sorted(providers)
    ]
    _update(
        "report",
        row_id,
        generation,
        sources=sources,
        warnings=warnings,
        search_diagnostics=diagnostics,
        stage="撰写报告",
    )
    evidence = [s for s in sources if s.get("citable", True)]
    if not evidence:
        _update(
            "report",
            row_id,
            generation,
            status="failed",
            stage="未找到资料",
            error="未获得可引用资料，请修改主题或提示词，或稍后重试",
        )
        return
    from app.services.topic_report_review import (
        ReportQualityError,
        generate_checked_report,
        requirements,
    )

    context: dict[str, object] = {
        "topic": topic,
        "instructions": instructions,
        "sources": evidence,
        "coverage_warnings": warnings,
        "requirements": requirements(instructions, plan),
    }
    try:
        body, review = generate_checked_report(
            llm,
            context,
            deadline=scoring_deadline,
            progress=lambda stage: _update("report", row_id, generation, stage=stage),
        )
    except ReportQualityError as exc:
        _update(
            "report", row_id, generation, status="failed", stage="报告审阅未通过", error=str(exc)
        )
        return
    warnings.extend(review["warnings"])
    for section in body.sections:
        validate_citations(section.source_ids, evidence)
    from app.services.topics import validate_output_urls

    validate_output_urls(body.model_dump(), evidence)
    _update(
        "report",
        row_id,
        generation,
        report={**body.model_dump(), "quality_review": review},
        warnings=list(dict.fromkeys(warnings)),
        status="completed",
        stage="调研完成",
    )


def _question(row_id: str, generation: int) -> None:
    with SessionLocal() as session:
        row = session.get(TopicDiscussion, row_id)
        assert row is not None
        report = session.get(TopicReport, row.report_id)
        assert report is not None
        from app.services.topics import ensure_valid_evidence

        ensure_valid_evidence(session, report)
        history = []
        parent_id = row.parent_id
        for _ in range(8):
            parent = session.get(TopicDiscussion, parent_id) if parent_id else None
            if parent is None or parent.report_id != row.report_id:
                break
            history.append({"content": parent.content, "answer": parent.answer})
            parent_id = parent.parent_id
        context: dict[str, object] = {
            "topic": report.topic,
            "report": report.report,
            "sources": [s for s in report.sources if s.get("citable", True)],
            "conversation": list(reversed(history)),
            "question": row.content,
        }
        sources = [s for s in report.sources if s.get("citable", True)]
    answer = LlmService(deadline_monotonic=time.monotonic() + 480).answer_topic(context)
    validate_citations(answer.source_ids, sources)
    from app.services.topics import validate_output_urls

    validate_output_urls(answer.model_dump(), sources)
    _update("question", row_id, generation, answer=answer.model_dump(), status="completed")


def topic_card(report: TopicReport) -> dict[str, object]:
    from app.services.cards import markdown_link

    url = f"{get_settings().admin_frontend_url.rstrip('/')}/portal/topics?report={report.id}"
    summary = str(report.report.get("summary", ""))[:1800]
    return {
        "config": {"wide_screen_mode": True},
        "header": {"template": "blue", "title": {"tag": "plain_text", "content": report.topic}},
        "elements": [
            {"tag": "div", "text": {"tag": "plain_text", "content": summary}},
            *[
                {
                    "tag": "markdown",
                    "content": markdown_link(str(s["title"]), str(s["url"]))
                    + (
                        " · " + markdown_link("阅读原文", str(s["original_url"]))
                        if s.get("original_url")
                        else ""
                    )
                    + ("（AIHOT 摘要，请核对原文）" if s.get("provider") == "aihot" else ""),
                }
                for s in _cited_sources(report)[:3]
            ],
            {
                "tag": "note",
                "elements": [
                    {
                        "tag": "plain_text",
                        "content": "资料："
                        + "；".join(str(s["title"])[:70] for s in _cited_sources(report)[:3]),
                    }
                ],
            },
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "type": "primary",
                        "text": {"tag": "plain_text", "content": "查看完整报告与讨论"},
                        "url": url,
                    }
                ],
            },
        ],
    }


def _delivery(row_id: str, generation: int) -> None:
    with SessionLocal() as session:
        row = session.get(TopicDelivery, row_id)
        assert row is not None
        report = session.get(TopicReport, row.report_id)
        assert report is not None and report.status == "completed"
        from app.services.topics import ensure_valid_evidence

        ensure_valid_evidence(session, report)
        card, target_type, target_id = topic_card(report), row.target_type, row.target_id
    client = FeishuService()
    # The persisted delivery UUID survives queue redelivery/manual retry. No DM-to-group fallback.
    if target_type == "chat":
        message_id = client.send_card(target_id, card, request_id=row_id)
    else:
        message_id = client.send_card_to_user(target_id, card, request_id=row_id)
    if not message_id:
        raise ValueError("Missing message receipt")
    _update("delivery", row_id, generation, status="success", message_id=message_id)


def _cited_sources(report: TopicReport) -> list[dict[str, Any]]:
    body = cast(dict[str, Any], report.report)
    ids = {i for section in body.get("sections", []) for i in section.get("source_ids", [])}
    return [s for s in report.sources if s.get("id") in ids and s.get("citable", True)]


@celery_app.task(name="research_radar.run_topic", soft_time_limit=540, time_limit=600)
def run_topic(kind: str, row_id: str, generation: int) -> None:
    model = TASK_MODELS[kind]
    with SessionLocal() as session:
        row = cast(
            TopicReport | TopicDelivery | TopicDiscussion | None,
            session.scalar(select(model).where(model.id == row_id).with_for_update()),
        )
        if row is None or row.status != "queued" or row.generation != generation:
            return
        row.status = "sending" if kind == "delivery" else "running"
        if isinstance(row, TopicReport):
            row.started_at = row.heartbeat_at = datetime.now(UTC)
        session.commit()
    stopped = Event()

    def heartbeat() -> None:
        while not stopped.wait(30):
            try:
                _update("report", row_id, generation, heartbeat_at=datetime.now(UTC))
            except Exception:
                logger.warning("Topic heartbeat failed")

    monitor = Thread(target=heartbeat, daemon=True) if kind == "report" else None
    if monitor:
        monitor.start()
    try:
        {"report": _report, "question": _question, "delivery": _delivery}[kind](row_id, generation)
        if kind == "report":
            from app.workers.knowledge_tasks import ensure_report_knowledge

            try:
                ensure_report_knowledge(row_id)
            except Exception:
                logger.exception("Knowledge task setup failed report=%s", row_id)

    except Exception as exc:
        logger.warning("Topic %s %s failed (%s)", kind, row_id, type(exc).__name__)
        error = (
            "飞书发送失败，请检查机器人权限和接收人可用范围后重试"
            if kind == "delivery"
            else "调研或模型处理失败，请稍后重试；若持续失败请联系导师检查服务配置"
        )
        _update(kind, row_id, generation, status="failed", error=error)
    finally:
        stopped.set()
        if monitor:
            monitor.join(timeout=3)


@celery_app.task(name="research_radar.reconcile_topics")
def reconcile_topics() -> int:
    from app.services.paid_search import reconcile_paid_searches

    with SessionLocal() as session:
        count = reconcile_paid_searches(session)
        return count + expire_stale(session)
