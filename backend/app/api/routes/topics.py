import logging
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.security import AdminPrincipal, MemberPrincipal, require_admin, require_member
from app.core.config import get_settings
from app.db.models import (
    KbEntry,
    TopicDelivery,
    TopicDiscussion,
    TopicReport,
)
from app.db.models_libraries import TopicImportJob
from app.db.session import get_db
from app.schemas.topics import DiscussionCreate, TopicCreate, TopicSend
from app.services.academic_import import AcademicImportError, parse_academic_file
from app.services.admin_audit import record_audit
from app.services.paid_search import usage_by_report, usage_totals
from app.services.topics import (
    actor_key,
    actor_name,
    delivery_data,
    discussion_data,
    ensure_valid_evidence,
    get_report,
    prepare_deliveries,
    report_data,
    target_options,
    visibility,
)
from app.workers.topic_tasks import enqueue_topic

Db = Annotated[Session, Depends(get_db)]
logger = logging.getLogger(__name__)


def _kb_entry_data(row: KbEntry) -> dict[str, Any]:
    return {
        "id": row.id,
        "category": row.category,
        "question": row.question,
        "short_answer": row.short_answer,
        "answer_md": row.answer_md,
        "citations": list(row.citations or []),
        "confidence": row.confidence,
        "status": row.status,
        "version": row.version,
        "created_at": row.created_at,
    }


def build_router(*, member: bool, personal_workspace: bool = False) -> APIRouter:
    prefix = f"/api/{'member' if member else 'admin'}/topics"
    router = APIRouter(prefix=prefix, tags=["topics"])
    organization = APIRouter(prefix=prefix, tags=["topics"]) if personal_workspace else router
    Principal = Annotated[  # noqa: N806
        AdminPrincipal | MemberPrincipal, Depends(require_member if member else require_admin)
    ]

    @router.get("")
    def listing(
        principal: Principal,
        session: Db,
        q: str = Query("", max_length=200),
        status: str = "",
        page: int = Query(1, ge=1),
        page_size: int = Query(20, ge=1, le=100),
    ) -> dict[str, Any]:
        conditions = []
        if isinstance(principal, MemberPrincipal):
            conditions.append(visibility(principal))
        if q.strip():
            text = f"%{q.strip()}%"
            conditions.append(
                or_(TopicReport.topic.ilike(text), TopicReport.instructions.ilike(text))
            )
        if status:
            conditions.append(TopicReport.status == status)
        total = (
            session.scalar(select(func.count()).select_from(TopicReport).where(*conditions)) or 0
        )
        rows = list(
            session.scalars(
                select(TopicReport)
                .where(*conditions)
                .order_by(
                    TopicReport.created_at.desc(),
                    TopicReport.id.desc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        admin = not isinstance(principal, MemberPrincipal)
        usages = usage_by_report(session, [row.id for row in rows]) if admin else {}
        settings = get_settings()
        payload: dict[str, Any] = {
            "items": [
                report_data(row, principal, usage=usages.get(row.id, []) if admin else None)
                for row in rows
            ],
            "total": total,
            "capabilities": {
                "ai_news_enabled": settings.topic_aihot_enabled,
                "knowledge_enabled": not personal_workspace and settings.topic_knowledge_enabled,
                "academic_enabled": not personal_workspace and settings.academic_research_enabled,
            },
        }
        if admin:
            payload["usage_totals"] = usage_totals(session)
        return payload

    @organization.get("/targets")
    def targets(principal: Principal, session: Db) -> dict[str, Any]:
        if isinstance(principal, MemberPrincipal):
            return {
                "chats": [],
                "users": [{"id": principal.open_id, "name": actor_name(session, principal)}],
            }
        return target_options(session)

    @router.post("", status_code=202)
    def create(payload: TopicCreate, principal: Principal, session: Db) -> dict[str, Any]:
        if payload.mode in {"academic", "hybrid"} and not get_settings().academic_research_enabled:
            raise HTTPException(403, "学术模式尚未开放")
        if payload.mode in {"academic", "hybrid"} and isinstance(principal, MemberPrincipal):
            raise HTTPException(403, "学术综述暂仅管理员创建")
        if "ai_news" in payload.source_types and not get_settings().topic_aihot_enabled:
            raise HTTPException(422, "近期 AI 资讯已关闭")
        active = (
            session.scalar(
                select(func.count())
                .select_from(TopicReport)
                .where(
                    TopicReport.owner_key == actor_key(principal),
                    TopicReport.status.in_(["queued", "running"]),
                )
            )
            or 0
        )
        if active >= 3:
            raise HTTPException(429, "已有三个调研任务正在处理，请完成后再创建")
        academic_config = payload.academic.model_dump() if payload.academic else {}
        if not personal_workspace and get_settings().topic_knowledge_enabled:
            academic_config["build_knowledge_base"] = True
        if payload.academic and payload.academic.import_job_id:
            job = session.get(TopicImportJob, payload.academic.import_job_id)
            if job is None or job.actor_key != actor_key(principal) or not job.confirmed:
                raise HTTPException(422, "导入批次不存在、未确认或不属于当前用户")
            academic_config["imported_documents"] = job.items
        row = TopicReport(
            owner_key=actor_key(principal),
            owner_name=actor_name(session, principal),
            topic=payload.topic,
            instructions=payload.instructions,
            source_types=list(dict.fromkeys(payload.source_types)),
            mode=payload.mode,
            academic_config=academic_config,
        )
        session.add(row)
        session.flush()
        if isinstance(principal, AdminPrincipal):
            record_audit(
                session,
                principal,
                "create",
                "topic_report",
                row.id,
                after={"topic": row.topic, "mode": row.mode},
            )
        session.commit()
        enqueue_topic("report", row.id, row.generation)
        session.refresh(row)
        return report_data(row, principal, detail=True)

    @organization.post("/academic-import")
    async def academic_import(
        principal: Principal,
        session: Db,
        file: Annotated[UploadFile, File(...)],
    ) -> dict[str, Any]:
        if isinstance(principal, MemberPrincipal):
            raise HTTPException(403, "题录导入暂仅管理员可用")
        content = bytearray()
        while chunk := await file.read(65536):
            content.extend(chunk)
            if len(content) > 10 * 1024 * 1024:
                raise HTTPException(413, "题录文件超过 10MB")
        try:
            fmt, items, errors = parse_academic_file(file.filename, bytes(content))
        except AcademicImportError as exc:
            raise HTTPException(422, str(exc)) from exc
        job = TopicImportJob(
            actor_key=actor_key(principal),
            filename=(file.filename or "upload")[:255],
            format=fmt,
            items=items,
            errors=errors,
            confirmed=False,
        )
        session.add(job)
        session.commit()
        return {
            "job_id": job.id,
            "format": fmt,
            "items": items,
            "errors": errors,
            "total": len(items),
        }

    @organization.post("/academic-import/{job_id}/confirm")
    def confirm_import(job_id: str, principal: Principal, session: Db) -> dict[str, Any]:
        job = session.get(TopicImportJob, job_id)
        if job is None or job.actor_key != actor_key(principal):
            raise HTTPException(404, "导入批次不存在")
        job.confirmed = True
        session.commit()
        return {"job_id": job.id, "confirmed": True, "total": len(job.items)}

    @router.get("/{report_id}")
    def detail(report_id: str, principal: Principal, session: Db) -> dict[str, Any]:
        row = get_report(session, principal, report_id)
        admin = not isinstance(principal, MemberPrincipal)
        usage = usage_by_report(session, [report_id]).get(report_id, []) if admin else None
        data = report_data(row, principal, detail=True, usage=usage)
        query = select(TopicDelivery).where(TopicDelivery.report_id == report_id)
        if isinstance(principal, MemberPrincipal):
            query = query.where(
                TopicDelivery.target_type == "user", TopicDelivery.target_id == principal.open_id
            )
        data["deliveries"] = [
            delivery_data(d)
            for d in session.scalars(query.order_by(TopicDelivery.created_at.desc()))
        ]
        return data

    @router.get("/{report_id}/export")
    def export_report(
        report_id: str,
        principal: Principal,
        session: Db,
        format: Annotated[str, Query(pattern="^(pdf|docx)$")] = "pdf",
    ) -> Response:
        from app.services import topic_export

        report = get_report(session, principal, report_id)
        if report.status != "completed":
            raise HTTPException(409, "报告完成后才能导出")
        ensure_valid_evidence(session, report)
        generation = report.generation
        document = topic_export.snapshot(report_data(report, principal, detail=True))
        topic_export.limit_export(actor_key(principal))
        kind: topic_export.ExportFormat = "pdf" if format == "pdf" else "docx"
        try:
            content = topic_export.generate(document, kind)
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("Report export failed report=%s format=%s", report_id, kind)
            raise HTTPException(503, "报告导出暂时失败，请稍后重试") from exc
        session.expire_all()
        current = get_report(session, principal, report_id)
        if current.status != "completed" or current.generation != generation:
            raise HTTPException(409, "报告已更新，请重新导出")
        ensure_valid_evidence(session, current)
        name = quote(topic_export.filename(document.title, kind))
        return Response(
            content,
            media_type="application/pdf"
            if kind == "pdf"
            else "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={
                "Content-Disposition": (
                    f"attachment; filename=report.{kind}; filename*=UTF-8''{name}"
                ),
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.post("/{report_id}/retry", status_code=202)
    def retry(report_id: str, principal: Principal, session: Db) -> dict[str, Any]:
        row = get_report(session, principal, report_id, lock=True)
        if isinstance(principal, MemberPrincipal) and row.owner_key != actor_key(principal):
            raise HTTPException(403, "只能重试自己创建的调研")
        if row.status != "failed":
            raise HTTPException(409, "只有失败的调研可重试")
        row.status, row.stage, row.error = "queued", "等待调研", None
        row.generation += 1
        row.sources, row.report, row.warnings, row.queries = [], {}, [], []
        row.started_at, row.heartbeat_at, row.search_diagnostics = None, None, []
        row.coverage = {}
        session.commit()
        enqueue_topic("report", row.id, row.generation)
        session.refresh(row)
        return report_data(row, principal, detail=True)

    @organization.post("/{report_id}/send", status_code=202)
    def send(
        report_id: str, payload: TopicSend, principal: Principal, session: Db
    ) -> dict[str, Any]:
        report = get_report(session, principal, report_id, lock=True)
        rows, pending = prepare_deliveries(session, principal, report, payload)
        if isinstance(principal, AdminPrincipal):
            record_audit(
                session,
                principal,
                "send",
                "topic_report",
                report_id,
                after={"target_type": payload.target_type, "target_ids": payload.target_ids},
            )
        session.commit()
        for row in pending:
            enqueue_topic("delivery", row.id, row.generation)
        for row in rows:
            session.refresh(row)
        return {"items": [delivery_data(row) for row in rows]}

    @router.get("/{report_id}/discussions")
    def discussions(
        report_id: str,
        principal: Principal,
        session: Db,
        page: int = Query(1, ge=1),
        page_size: int = Query(20, ge=1, le=100),
    ) -> dict[str, Any]:
        report = get_report(session, principal, report_id)
        invalid = report_data(report, principal, detail=True).get("evidence_status") == "changed"
        condition = TopicDiscussion.report_id == report_id
        total = (
            session.scalar(select(func.count()).select_from(TopicDiscussion).where(condition)) or 0
        )
        rows = session.scalars(
            select(TopicDiscussion)
            .where(condition)
            .order_by(
                TopicDiscussion.created_at.desc(),
                TopicDiscussion.id.desc(),
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        items = []
        for row in rows:
            data = discussion_data(row, principal)
            if invalid and row.kind == "question":
                data.update(answer={}, error="来源已更正或撤回，旧回答已隐藏", can_retry=False)
            parent = session.get(TopicDiscussion, row.parent_id) if row.parent_id else None
            data["parent"] = (
                {"author_name": parent.author_name, "content": parent.content[:200]}
                if parent and parent.report_id == report_id
                else None
            )
            items.append(data)
        return {"items": items, "total": total}

    @router.post("/{report_id}/discussions", status_code=201)
    def discuss(
        report_id: str, payload: DiscussionCreate, principal: Principal, session: Db
    ) -> dict[str, Any]:
        report = get_report(session, principal, report_id, lock=True)
        if report.status != "completed":
            raise HTTPException(409, "报告完成后才能讨论和追问")
        if payload.parent_id:
            parent = session.get(TopicDiscussion, payload.parent_id)
            if parent is None or parent.report_id != report_id:
                raise HTTPException(422, "回复对象不属于当前报告")
        if payload.kind == "question":
            ensure_valid_evidence(session, report)
            active = (
                session.scalar(
                    select(func.count())
                    .select_from(TopicDiscussion)
                    .where(
                        TopicDiscussion.report_id == report_id,
                        TopicDiscussion.author_key == actor_key(principal),
                        TopicDiscussion.status.in_(["queued", "running"]),
                    )
                )
                or 0
            )
            if active >= 2:
                raise HTTPException(429, "请等待已有 AI 追问完成")
        row = TopicDiscussion(
            report_id=report_id,
            author_key=actor_key(principal),
            author_name=actor_name(session, principal),
            author_role="member" if isinstance(principal, MemberPrincipal) else "admin",
            parent_id=payload.parent_id,
            kind=payload.kind,
            content=payload.content,
            status="queued" if payload.kind == "question" else "completed",
        )
        session.add(row)
        session.commit()
        if row.kind == "question":
            enqueue_topic("question", row.id, row.generation)
        session.refresh(row)
        return discussion_data(row, principal)

    @router.post("/{report_id}/discussions/{discussion_id}/retry", status_code=202)
    def retry_question(
        report_id: str, discussion_id: str, principal: Principal, session: Db
    ) -> dict[str, Any]:
        report = get_report(session, principal, report_id, lock=True)
        ensure_valid_evidence(session, report)
        row = session.scalar(
            select(TopicDiscussion)
            .where(
                TopicDiscussion.id == discussion_id,
                TopicDiscussion.report_id == report_id,
            )
            .with_for_update()
        )
        if row is None:
            raise HTTPException(404, "追问不存在")
        if isinstance(principal, MemberPrincipal) and row.author_key != actor_key(principal):
            raise HTTPException(403, "只能重试自己的追问")
        if row.kind != "question" or row.status != "failed":
            raise HTTPException(409, "只有失败的 AI 追问可以重试")
        row.status, row.error = "queued", None
        row.generation += 1
        session.commit()
        enqueue_topic("question", row.id, row.generation)
        session.refresh(row)
        return discussion_data(row, principal)

    from app.api.routes.topic_knowledge import build_router as knowledge_router

    # include_router combines prefixes, so copy routes after their factory has
    # already applied the same full prefix.
    if not personal_workspace:
        router.routes.extend(knowledge_router(member=member).routes)
    return router


admin_router = build_router(member=False)
member_router = build_router(member=True)
personal_router = build_router(member=True, personal_workspace=True)
