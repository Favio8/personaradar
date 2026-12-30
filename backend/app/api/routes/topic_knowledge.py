"""Knowledge endpoints share report visibility, never separate public file URLs."""

import hashlib
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.security import AdminPrincipal, MemberPrincipal, require_admin, require_member
from app.core.config import get_settings
from app.db.models import KbEntry, TopicReport
from app.db.models_libraries import (
    TopicKnowledgeAnswer,
    TopicKnowledgeResource,
    TopicKnowledgeVersion,
)
from app.db.session import get_db
from app.schemas.topics import KbAsk
from app.services import topic_knowledge as knowledge
from app.services.topics import actor_key, get_report


def can_manage(report: TopicReport, principal: AdminPrincipal | MemberPrincipal) -> bool:
    return isinstance(principal, AdminPrincipal) or report.owner_key == actor_key(principal)


def build_router(*, member: bool) -> APIRouter:
    router = APIRouter(
        prefix=f"/api/{'member' if member else 'admin'}/topics", tags=["topic-knowledge"]
    )
    Principal = Annotated[
        AdminPrincipal | MemberPrincipal, Depends(require_member if member else require_admin)
    ]
    Db = Annotated[Session, Depends(get_db)]

    def resource_for(
        session: Session, report: TopicReport, resource_id: str
    ) -> tuple[TopicKnowledgeResource, TopicKnowledgeVersion]:
        row = session.get(TopicKnowledgeResource, resource_id)
        if row is None:
            raise HTTPException(404, "资料不存在")
        _, version = knowledge.get_version(session, report, row.version_id)
        if row.source_id not in knowledge.valid_source_ids(session, version):
            raise HTTPException(409, "资料来源已更正或撤回，请重建知识库")
        return row, version

    @router.get("/{report_id}/knowledge-base")
    def detail(
        report_id: str, principal: Principal, session: Db, version_id: str | None = None
    ) -> dict[str, Any]:
        report = get_report(session, principal, report_id)
        try:
            kb, version = knowledge.get_version(session, report, version_id)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            return {
                "knowledge_base": None,
                "resources": [],
                "entries": [],
                "versions": [],
                "enabled": get_settings().topic_knowledge_enabled,
                "can_manage": can_manage(report, principal),
            }
        allowed = knowledge.valid_source_ids(session, version)
        resources = [
            knowledge.resource_data(r)
            for r in session.scalars(
                select(TopicKnowledgeResource)
                .where(TopicKnowledgeResource.version_id == version.id)
                .order_by(TopicKnowledgeResource.source_id)
            )
            if r.source_id in allowed
        ]
        versions = [
            {"id": v.id, "version": v.version, "status": v.status, "created_at": v.created_at}
            for v in session.scalars(
                select(TopicKnowledgeVersion)
                .where(TopicKnowledgeVersion.kb_id == kb.id)
                .order_by(TopicKnowledgeVersion.version.desc())
            )
        ]
        entries = [
            {
                "id": e.id,
                "question": e.question,
                "category": e.category,
                "short_answer": e.short_answer,
                "answer_md": e.answer_md,
                "citations": e.citations,
                "confidence": e.confidence,
                "status": e.status,
                "version": e.version,
                "created_at": e.created_at,
            }
            for e in session.scalars(
                select(KbEntry).where(KbEntry.kb_id == kb.id, KbEntry.version == version.version)
            )
        ]
        answers = [
            {
                "id": a.id,
                "question": a.question,
                "answer": a.answer,
                "citations": a.citations,
                "insufficient_evidence": a.insufficient_evidence,
            }
            for a in session.scalars(
                select(TopicKnowledgeAnswer)
                .where(
                    TopicKnowledgeAnswer.version_id == version.id,
                    TopicKnowledgeAnswer.actor_key == actor_key(principal),
                )
                .order_by(TopicKnowledgeAnswer.created_at.desc())
                .limit(20)
            )
        ]
        return {
            "knowledge_base": {
                "id": kb.id,
                "version_id": version.id,
                "version": version.version,
                "status": version.status,
                "error": version.error,
            },
            "enabled": get_settings().topic_knowledge_enabled,
            "can_manage": can_manage(report, principal),
            "resources": resources,
            "versions": versions,
            "entries": entries,
            "answers": answers,
        }

    @router.post("/{report_id}/knowledge-base/rebuild", status_code=202)
    def rebuild(report_id: str, principal: Principal, session: Db) -> dict[str, Any]:
        report = get_report(session, principal, report_id, lock=True)
        if not can_manage(report, principal):
            raise HTTPException(403, "只有创建者或管理员可以重建知识库")
        version = knowledge.create_version(session, report, force=True)
        session.commit()
        from app.workers.knowledge_tasks import enqueue_version

        queued = enqueue_version(version.id)
        return {"version_id": version.id, "version": version.version, "queued": queued}

    @router.get("/{report_id}/knowledge-base/resources/{resource_id}")
    def resource_detail(
        report_id: str, resource_id: str, principal: Principal, session: Db
    ) -> dict[str, Any]:
        report = get_report(session, principal, report_id)
        resource, _ = resource_for(session, report, resource_id)
        return knowledge.resource_data(resource, detail=True)

    @router.get("/{report_id}/knowledge-base/resources/{resource_id}/file")
    def resource_file(
        report_id: str, resource_id: str, principal: Principal, session: Db, inline: bool = False
    ) -> Response:
        report = get_report(session, principal, report_id)
        resource, _ = resource_for(session, report, resource_id)
        if not resource.storage_key:
            raise HTTPException(404, "尚未取得该资料文件，可打开原站或补传")
        path = knowledge.storage_path(resource.storage_key)
        if not path.is_file():
            raise HTTPException(404, "文件不可用，请重建或补传")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != resource.sha256:
            raise HTTPException(409, "文件校验失败，请重建或补传")
        pdf = resource.file_format == "pdf"
        disposition = "inline" if inline and pdf else "attachment"
        filename = quote(
            resource.title[:150].replace("/", "_").replace("\\", "_") + (".pdf" if pdf else ".md")
        )
        return Response(
            data,
            media_type="application/pdf" if pdf else "text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f"{disposition}; filename*=UTF-8''{filename}",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
            },
        )

    @router.post("/{report_id}/knowledge-base/resources/{resource_id}/file", status_code=201)
    async def upload_file(
        report_id: str, resource_id: str, request: Request, principal: Principal, session: Db
    ) -> dict[str, Any]:
        knowledge.require_enabled()

        def _precheck() -> None:
            report = get_report(session, principal, report_id, lock=False)
            if not can_manage(report, principal):
                raise HTTPException(403, "只有创建者或管理员可以补传资料")
            _resource, old = resource_for(session, report, resource_id)
            _, current = knowledge.get_version(session, report)
            if old.id != current.id:
                raise HTTPException(409, "请在当前知识库版本补传")
            if old.status in {"queued", "building"}:
                raise HTTPException(409, "资料获取中，请稍后补传")

        await run_in_threadpool(_precheck)
        limit = get_settings().topic_knowledge_max_file_mb * 1024 * 1024
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > limit:
            raise HTTPException(413, "文件超过大小限制")
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > limit:
                raise HTTPException(413, "文件超过大小限制")
            data.extend(chunk)
        raw_bytes = bytes(data)

        def _validate_and_persist() -> dict[str, Any]:
            try:
                knowledge.pdf_content(raw_bytes)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
            report = get_report(session, principal, report_id, lock=True)
            if not can_manage(report, principal):
                raise HTTPException(403, "只有创建者或管理员可以补传资料")
            resource, old = resource_for(session, report, resource_id)
            _, current = knowledge.get_version(session, report)
            if old.id != current.id:
                raise HTTPException(409, "请在当前知识库版本补传")
            if old.status in {"queued", "building"}:
                raise HTTPException(409, "资料获取中，请稍后补传")
            version = knowledge.create_version(session, report, force=True)
            target = session.scalar(
                select(TopicKnowledgeResource).where(
                    TopicKnowledgeResource.version_id == version.id,
                    TopicKnowledgeResource.source_id == resource.source_id,
                )
            )
            if target is None:
                raise HTTPException(409, "当前报告资料已变化，请重新打开知识库")
            knowledge.fill_pdf(target, version.kb_id, raw_bytes)
            target.metadata_snapshot = {
                **target.metadata_snapshot,
                "upload_actor": actor_key(principal),
                "user_provided": True,
            }
            session.flush()
            knowledge.finish_version(session, version)
            session.commit()
            from app.workers.knowledge_tasks import enqueue_version

            enqueue_version(version.id)
            return {"version_id": version.id, "resource": knowledge.resource_data(target)}

        return await run_in_threadpool(_validate_and_persist)

    @router.post("/{report_id}/knowledge-base/ask")
    def ask(
        report_id: str,
        payload: KbAsk,
        principal: Principal,
        session: Db,
        version_id: str | None = None,
    ) -> dict[str, Any]:
        report = get_report(session, principal, report_id)
        _, version = knowledge.get_version(session, report, version_id)
        if version.status not in {"ready", "partial"}:
            raise HTTPException(409, "知识库资料尚未就绪，请等待或补充资料")
        if payload.resource_id:
            _, resource_version = resource_for(session, report, payload.resource_id)
            if resource_version.id != version.id:
                raise HTTPException(404, "资料不属于当前提问版本")
        result = knowledge.answer_question(
            session,
            version,
            actor_key(principal),
            report.topic,
            payload.question,
            resource_id=payload.resource_id,
        )
        get_report(session, principal, report_id)
        return result

    return router


admin_router = build_router(member=False)
member_router = build_router(member=True)
