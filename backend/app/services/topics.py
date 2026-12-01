from datetime import UTC, datetime, timedelta
from typing import Any, cast

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session, object_session

from app.api.security import AdminPrincipal, MemberPrincipal
from app.core.config import get_settings
from app.db.models import (
    FeishuChat,
    KbEntry,
    KnowledgeBase,
    MemberAccount,
    MemberChatSubscription,
    MemberProfile,
    TopicDelivery,
    TopicDiscussion,
    TopicReport,
)
from app.schemas.topics import TopicSend
from app.services.member_names import resolve_account_names

Principal = AdminPrincipal | MemberPrincipal


def actor_key(principal: Principal) -> str:
    if isinstance(principal, MemberPrincipal):
        return f"member:{principal.open_id}"
    return f"admin:{principal.user_id or principal.username}"


def actor_name(session: Session, principal: Principal) -> str:
    if isinstance(principal, MemberPrincipal):
        account = session.get(MemberAccount, principal.account_id)
        if account:
            resolved = resolve_account_names(session, [account])
            return resolved.get(account.open_id) or account.username
    return principal.username


def visibility(principal: MemberPrincipal) -> ColumnElement[bool]:
    own_chats = (
        select(MemberChatSubscription.chat_id)
        .join(
            MemberProfile,
            MemberProfile.id == MemberChatSubscription.member_profile_id,
        )
        .where(
            MemberProfile.open_id == principal.open_id,
            MemberProfile.enabled.is_(True),
            MemberChatSubscription.enabled.is_(True),
        )
    )
    shared = select(TopicDelivery.report_id).where(
        TopicDelivery.status == "success",
        or_(
            and_(TopicDelivery.target_type == "user", TopicDelivery.target_id == principal.open_id),
            and_(TopicDelivery.target_type == "chat", TopicDelivery.target_id.in_(own_chats)),
        ),
    )
    return or_(TopicReport.owner_key == actor_key(principal), TopicReport.id.in_(shared))


def get_report(
    session: Session, principal: Principal, report_id: str, *, lock: bool = False
) -> TopicReport:
    query = select(TopicReport).where(TopicReport.id == report_id)
    if isinstance(principal, MemberPrincipal):
        query = query.where(visibility(principal))
    if lock:
        query = query.with_for_update()
    report = session.scalar(query)
    if report is None:
        raise HTTPException(404, "报告不存在或你无权查看")
    return report


def report_data(
    report: TopicReport,
    principal: Principal,
    *,
    detail: bool = False,
    usage: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        key: getattr(report, key)
        for key in (
            "id",
            "topic",
            "instructions",
            "owner_name",
            "source_types",
            "mode",
            "status",
            "stage",
            "error",
            "created_at",
            "updated_at",
        )
    }
    data["knowledge_expected"] = bool((report.academic_config or {}).get("build_knowledge_base"))
    data["can_retry"] = isinstance(principal, AdminPrincipal) or report.owner_key == actor_key(
        principal
    )
    if usage is not None:
        data["paid_usage"] = usage
    if detail:
        from app.services.source_notices import project_sources

        session = object_session(report)
        sources = project_sources(session, report.sources) if session else report.sources
        affected = [s.get("id") for s in sources if s.get("evidence_status", "valid") != "valid"]
        academic_config = report.academic_config or {}
        academic_summary = {
            key: academic_config.get(key)
            for key in (
                "keywords_zh",
                "keywords_en",
                "year_from",
                "year_to",
                "max_documents",
                "language",
                "providers",
            )
        }
        imported_documents = academic_config.get("imported_documents")
        academic_summary["imported_count"] = (
            len(imported_documents) if isinstance(imported_documents, list) else 0
        )
        knowledge_base = None
        if session is not None and (
            report.mode == "academic" or get_settings().topic_knowledge_enabled
        ):
            kb = session.scalar(select(KnowledgeBase).where(KnowledgeBase.report_id == report.id))
            if kb is not None:
                count = (
                    session.scalar(
                        select(func.count()).select_from(KbEntry).where(KbEntry.kb_id == kb.id)
                    )
                    or 0
                )
                knowledge_base = {
                    "id": kb.id,
                    "status": kb.status,
                    "entries": count,
                    "version": kb.version,
                }
        coverage_data = (
            report.coverage
            if report.mode == "academic" and report.coverage
            else {
                kind: sum(
                    s.get("kind") == kind and bool(s.get("citable", True)) for s in report.sources
                )
                for kind in report.source_types
            }
        )
        data.update(
            report={} if affected else report.report,
            sources=sources,
            evidence_status="changed" if affected else "valid",
            affected_source_ids=affected,
            queries=report.queries,
            warnings=report.warnings,
            search_diagnostics=report.search_diagnostics,
            started_at=report.started_at,
            heartbeat_at=report.heartbeat_at,
            progress={
                "stage": report.stage,
                "discovered": len(report.sources),
                "citable": sum(bool(s.get("citable", True)) for s in report.sources),
            },
            coverage=coverage_data,
            academic_summary=academic_summary,
            knowledge_base=knowledge_base,
        )
    return dict(jsonable_encoder(data))


def discussion_data(row: TopicDiscussion, principal: Principal) -> dict[str, Any]:
    data = {
        key: getattr(row, key)
        for key in (
            "id",
            "report_id",
            "author_name",
            "author_role",
            "parent_id",
            "kind",
            "content",
            "answer",
            "status",
            "error",
            "created_at",
            "updated_at",
        )
    }
    data["can_retry"] = isinstance(principal, AdminPrincipal) or row.author_key == actor_key(
        principal
    )
    return dict(jsonable_encoder(data))


def delivery_data(row: TopicDelivery) -> dict[str, Any]:
    return dict(
        jsonable_encoder(
            {
                key: getattr(row, key)
                for key in (
                    "id",
                    "target_type",
                    "target_id",
                    "target_name",
                    "status",
                    "error",
                    "created_at",
                    "updated_at",
                )
            }
        )
    )


def target_options(session: Session) -> dict[str, list[dict[str, str]]]:
    chats = list(session.scalars(select(FeishuChat).where(FeishuChat.enabled.is_(True))))
    profiles = session.scalars(
        select(MemberProfile)
        .join(
            MemberChatSubscription,
            MemberChatSubscription.member_profile_id == MemberProfile.id,
        )
        .where(
            MemberProfile.enabled.is_(True),
            MemberChatSubscription.enabled.is_(True),
            MemberChatSubscription.chat_id.in_([c.chat_id for c in chats]),
        )
        .distinct()
        .order_by(MemberProfile.id)
    )
    users = {p.open_id: {"id": p.open_id, "name": p.name or p.open_id} for p in profiles}
    return {
        "chats": [{"id": c.chat_id, "name": c.chat_name or c.chat_id} for c in chats],
        "users": list(users.values()),
    }


def prepare_deliveries(
    session: Session,
    principal: Principal,
    report: TopicReport,
    payload: TopicSend,
) -> tuple[list[TopicDelivery], list[TopicDelivery]]:
    if report.status != "completed":
        raise HTTPException(409, "报告完成后才能发送")
    ensure_valid_evidence(session, report)
    if isinstance(principal, MemberPrincipal):
        if payload.target_type != "user" or any(
            value != principal.open_id for value in payload.target_ids
        ):
            raise HTTPException(403, "学生只能私发给自己")
        targets = {principal.open_id: actor_name(session, principal)}
    else:
        options = target_options(session)
        allowed = {
            row["id"]: row["name"]
            for row in options["chats" if payload.target_type == "chat" else "users"]
        }
        ids = list(dict.fromkeys(payload.target_ids))
        if not ids or any(value not in allowed for value in ids):
            raise HTTPException(422, "请选择有效且启用的接收群或成员")
        targets = {value: allowed[value] for value in ids}
    rows: list[TopicDelivery] = []
    pending: list[TopicDelivery] = []
    # Caller locks the report, serializing target creation and concurrent repeated sends.
    for target_id, name in targets.items():
        row = session.scalar(
            select(TopicDelivery).where(
                TopicDelivery.report_id == report.id,
                TopicDelivery.target_type == payload.target_type,
                TopicDelivery.target_id == target_id,
            )
        )
        if row is None:
            row = TopicDelivery(
                report_id=report.id,
                target_type=payload.target_type,
                target_id=target_id,
                target_name=name,
                status="queued",
            )
            session.add(row)
            pending.append(row)
        elif row.status == "failed":
            row.status, row.error = "queued", None
            row.generation += 1
            pending.append(row)
        rows.append(row)
    session.flush()
    return rows, pending


def validate_citations(ids: list[int], sources: list[dict[str, Any]]) -> None:
    if any(type(source_id) is not int for source_id in ids) or len(ids) != len(set(ids)):
        raise ValueError("引用编号必须是互不重复的整数")
    allowed = {
        source["id"]
        for source in sources
        if source.get("citable", True) and source.get("evidence_status", "valid") == "valid"
    }
    if any(source_id not in allowed for source_id in ids):
        raise ValueError("模型引用了不存在的资料，请重试")


def ensure_valid_evidence(session: Session, report: TopicReport) -> None:
    from app.services.source_notices import project_sources

    sources = project_sources(session, report.sources)
    if any(s.get("evidence_status", "valid") != "valid" for s in sources):
        raise HTTPException(409, "来源已更正或撤回，请重新生成报告")


def validate_output_urls(body: dict[str, Any], sources: list[dict[str, Any]]) -> None:

    from app.services.topic_quality import reject_invented_urls

    urls = {
        str(source[key])
        for source in sources
        if source.get("citable", True) and source.get("evidence_status", "valid") == "valid"
        for key in ("url", "original_url")
        if source.get(key)
    }

    # Inspect text values rather than JSON syntax, which appends quote characters to URLs.
    def texts(value: Any) -> list[str]:
        if isinstance(value, str):
            return [value]
        if isinstance(value, dict):
            return [text for v in value.values() for text in texts(v)]
        if isinstance(value, list):
            return [text for v in value for text in texts(v)]
        return []

    if any(reject_invented_urls(text, urls) for text in texts(body)):
        raise ValueError("模型生成了来源中不存在的链接")


def expire_stale(session: Session) -> int:
    cutoff = datetime.now(UTC) - timedelta(minutes=20)
    count = 0
    models: tuple[type[TopicReport] | type[TopicDelivery] | type[TopicDiscussion], ...] = (
        TopicReport,
        TopicDelivery,
        TopicDiscussion,
    )
    for model in models:
        expired = model.updated_at < cutoff
        if model is TopicReport:
            now = datetime.now(UTC)
            expired = or_(
                and_(
                    TopicReport.status == "queued",
                    TopicReport.updated_at < now - timedelta(minutes=120),
                ),
                and_(
                    TopicReport.status == "running",
                    or_(
                        TopicReport.started_at < now - timedelta(minutes=10),
                        TopicReport.heartbeat_at < now - timedelta(minutes=3),
                        and_(TopicReport.heartbeat_at.is_(None), TopicReport.updated_at < cutoff),
                    ),
                ),
            )
        rows = session.scalars(
            select(model)
            .where(
                model.status.in_(["queued", "running", "sending"]),
                expired,
            )
            .with_for_update(skip_locked=True)
        )
        for raw in rows:
            row = cast(TopicReport | TopicDelivery | TopicDiscussion, raw)
            row.status = "failed"
            row.error = "任务超时或工作进程中断，请重试"
            row.generation += 1  # Fence off any delayed result from the old execution.
            count += 1
    session.commit()
    return count
