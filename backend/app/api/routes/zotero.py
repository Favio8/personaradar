import re
from typing import Annotated, Any, NoReturn

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query
from fastapi.responses import RedirectResponse
from kombu.exceptions import OperationalError  # type: ignore[import-untyped]
from pydantic import BaseModel, Field
from sqlalchemy import CompoundSelect, Select, func, select
from sqlalchemy.orm import Session

from app.api.security import MemberPrincipal, require_member
from app.core.config import Settings, get_settings
from app.db.models import MemberBookmark, MemberProfile, MemberRecommendation, Paper
from app.db.models_zotero import ZoteroExport
from app.db.session import get_db
from app.services.member_chats import profile_for_open_id
from app.services.zotero_client import ZoteroClient, ZoteroClientError
from app.services.zotero_export import (
    authorize_local_member,
    enqueue_paper_export,
    export_payload,
    get_collections_payload,
    get_settings_payload,
    get_status_payload,
    mark_export_queue_failed,
    update_settings_payload,
)
from app.workers.radar_tasks import run_zotero_export

router = APIRouter(prefix="/api/member", tags=["zotero"])
Db = Annotated[Session, Depends(get_db)]
Config = Annotated[Settings, Depends(get_settings)]


def _member(
    session: Db, principal: Annotated[MemberPrincipal, Depends(require_member)]
) -> MemberProfile:
    profile = profile_for_open_id(session, principal.open_id)
    if profile is None:
        raise HTTPException(404, "成员画像不存在")
    return profile


Member = Annotated[MemberProfile, Depends(_member)]


class ZoteroSettingsUpdate(BaseModel):
    default_collection_key: str | None = Field(default=None, max_length=64)
    auto_export_must_read: bool | None = None


class ZoteroExportRequest(BaseModel):
    collection_key: str | None = Field(default=None, max_length=64)
    recommendation_id: int | None = Field(default=None, ge=1)


def _raise_zotero_http(exc: ZoteroClientError) -> NoReturn:
    status = {
        "collection_not_found": 422,
        "zotero_disabled": 422,
        "unsupported_local_write": 422,
        "webdav_unconfigured": 422,
        "webdav_invalid_url": 422,
        "webdav_not_found": 422,
        "webdav_quota": 413,
        "webdav_unauthorized": 401,
        "webdav_forbidden": 403,
        "webdav_error": 503,
        "unauthorized": 401,
        "no_write_permission": 403,
        "version_conflict": 409,
        "desktop_offline": 503,
        "local_api_disabled": 403,
        "readback_mismatch": 503,
        "upstream_error": 503,
    }.get(exc.code, 503)
    raise HTTPException(
        status, {"code": exc.code, "message": exc.message, "retryable": exc.retryable}
    ) from exc


@router.get("/zotero/status")
def status(
    session: Db,
    settings: Config,
    member: Member,
    refresh: bool = Query(False),
) -> dict[str, Any]:
    return get_status_payload(session, settings, member.id, refresh=refresh)


@router.get("/zotero/collections")
def collections(
    session: Db,
    settings: Config,
    member: Member,
    page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(100, ge=1, le=200),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    try:
        return get_collections_payload(
            session, settings, member.id, page=page, page_size=page_size, refresh=refresh
        )
    except ZoteroClientError as exc:
        pref = get_settings_payload(session, settings, member.id)
        return {
            "mode": pref["mode"],
            "library_id": pref["library_id"],
            "default_collection_key": pref["default_collection_key"],
            "authorized": False,
            "can_read": False,
            "can_write": False,
            "reason_code": exc.code,
            "error_message": exc.message,
            "items": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
        }


@router.get("/zotero/settings")
def read_settings(
    session: Db,
    settings: Config,
    member: Member,
    refresh: bool = Query(False),
) -> dict[str, Any]:
    return get_settings_payload(session, settings, member.id, refresh_diagnostics=refresh)


@router.put("/zotero/settings")
def save_settings(
    payload: ZoteroSettingsUpdate, session: Db, settings: Config, member: Member
) -> dict[str, Any]:
    try:
        result = update_settings_payload(
            session,
            settings,
            member.id,
            default_collection_key=payload.default_collection_key,
            auto_export_must_read=payload.auto_export_must_read,
        )
    except ZoteroClientError as exc:
        _raise_zotero_http(exc)
    session.commit()
    return result


@router.post("/zotero/authorize-local")
def authorize_local(session: Db, settings: Config, member: Member) -> dict[str, Any]:
    try:
        result = authorize_local_member(session, settings, member.id)
    except ZoteroClientError as exc:
        _raise_zotero_http(exc)
    session.commit()
    return result


def _visible_papers(member_id: int) -> CompoundSelect[tuple[int]]:
    return (
        select(MemberRecommendation.paper_id)
        .where(MemberRecommendation.member_profile_id == member_id)
        .union_all(
            select(MemberBookmark.paper_id).where(MemberBookmark.member_profile_id == member_id)
        )
    )


@router.post("/papers/{paper_id}/zotero", status_code=202)
def export_paper(
    paper_id: int,
    session: Db,
    settings: Config,
    member: Member,
    payload: Annotated[ZoteroExportRequest | None, Body()] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", max_length=128)] = None,
) -> dict[str, Any]:
    paper = session.scalar(
        select(Paper).where(Paper.id == paper_id, Paper.id.in_(_visible_papers(member.id)))
    )
    if paper is None:
        raise HTTPException(404, "论文不存在")
    recommend = select(MemberRecommendation).where(
            MemberRecommendation.member_profile_id == member.id,
            MemberRecommendation.paper_id == paper_id,
    )
    if payload and payload.recommendation_id is not None:
        recommend = recommend.where(MemberRecommendation.id == payload.recommendation_id)
    recommendation = session.scalar(
        recommend.order_by(
            MemberRecommendation.recommended_at.desc(), MemberRecommendation.id.desc()
        ).limit(1)
    )
    if recommendation is None and payload and payload.recommendation_id is not None:
        raise HTTPException(404, "推荐记录不存在")
    evidence = recommendation.combined_evidence if recommendation else {}
    snapshot = (evidence or {}).get("decision_snapshot")
    try:
        row, created = enqueue_paper_export(
            session,
            settings,
            member_profile_id=member.id,
            paper=paper,
            decision_snapshot=snapshot if isinstance(snapshot, dict) else None,
            recommendation=recommendation,
            collection_key=payload.collection_key if payload else None,
            trigger="manual",
            idempotency_key=idempotency_key,
        )
    except ZoteroClientError as exc:
        _raise_zotero_http(exc)
    if row.paper_id != paper_id:
        raise HTTPException(409, "该幂等键已用于其他论文")
    session.commit()
    if created:
        try:
            run_zotero_export.apply_async(args=[row.id], task_id=row.id, retry=False)
        except (OperationalError, OSError) as exc:
            failed = mark_export_queue_failed(session, row.id) or row
            raise HTTPException(
                503,
                {
                    "code": failed.error_code or "queue_unavailable",
                    "message": failed.error_message or "Zotero 任务未能排队，请重试。",
                    "retryable": True,
                    "export_id": failed.id,
                },
            ) from exc
    return export_payload(row)


def _exports(member_id: int) -> Select[tuple[ZoteroExport]]:
    return select(ZoteroExport).where(
        ZoteroExport.member_profile_id == member_id,
        ZoteroExport.paper_id.in_(_visible_papers(member_id)),
    )


@router.get("/zotero/exports/{export_id}")
def receipt(export_id: str, session: Db, member: Member) -> dict[str, Any]:
    row = session.scalar(_exports(member.id).where(ZoteroExport.id == export_id))
    if row is None:
        raise HTTPException(404, "导出记录不存在")
    return export_payload(row)


@router.get("/zotero/exports/{export_id}/open")
def open_export(export_id: str, session: Db, member: Member, settings: Config) -> RedirectResponse:
    row = session.scalar(_exports(member.id).where(ZoteroExport.id == export_id))
    if row is None or not row.item_key or not re.fullmatch(r"[A-Z0-9]{8}", row.item_key):
        raise HTTPException(404, "未找到已保存的 Zotero 条目")
    if row.mode == "local":
        url = f"zotero://select/library/items/{row.item_key}"
    else:
        client = ZoteroClient(settings.model_copy(update={"zotero_mode": "web"}))
        if client.library_id != row.library_id:
            raise HTTPException(409, "请连接归档时使用的 Zotero Web 个人库")
        try:
            url = client.web_item_url(row.item_key)
        except ZoteroClientError as exc:
            _raise_zotero_http(exc)
    return RedirectResponse(url, headers={"Referrer-Policy": "no-referrer"})


_MAX_BATCH_PAPER_IDS = 100
_MAX_BIGINT = 9_223_372_036_854_775_807


def _parse_paper_ids(raw: str) -> list[int]:
    cleaned = raw.strip()
    if not cleaned:
        raise HTTPException(422, "paper_ids 不能为空，请提供逗号分隔的论文 ID。")
    parsed: list[int] = []
    for token in cleaned.split(","):
        part = token.strip()
        if not part or not part.isascii() or not part.isdecimal():
            raise HTTPException(422, "paper_ids 必须为逗号分隔的正整数 ID。")
        value = int(part)
        if value < 1 or value > _MAX_BIGINT:
            raise HTTPException(422, "paper_ids 包含超出有效范围的论文 ID。")
        parsed.append(value)
    unique = list(dict.fromkeys(parsed))
    if len(unique) > _MAX_BATCH_PAPER_IDS:
        raise HTTPException(422, f"单次最多查询 {_MAX_BATCH_PAPER_IDS} 篇论文的导出记录。")
    return unique


@router.get("/zotero/exports")
def receipts(
    session: Db,
    member: Member,
    paper_id: int | None = None,
    paper_ids: str | None = Query(None, max_length=2000),
    limit: int = Query(50, ge=1, le=100),
) -> dict[str, Any]:
    if paper_id is None and paper_ids is not None:
        ids = _parse_paper_ids(paper_ids)
        ranked = (
            select(
                ZoteroExport.id.label("export_id"),
                func.row_number()
                .over(
                    partition_by=ZoteroExport.paper_id,
                    order_by=(ZoteroExport.created_at.desc(), ZoteroExport.id.desc()),
                )
                .label("rn"),
            )
            .where(
                ZoteroExport.member_profile_id == member.id,
                ZoteroExport.paper_id.in_(ids),
                ZoteroExport.paper_id.in_(_visible_papers(member.id)),
            )
            .subquery()
        )
        rows = session.scalars(
            select(ZoteroExport)
            .join(ranked, ZoteroExport.id == ranked.c.export_id)
            .where(ranked.c.rn == 1)
            .order_by(ZoteroExport.created_at.desc(), ZoteroExport.id.desc())
        )
        return {"items": [export_payload(r) for r in rows]}
    query = _exports(member.id)
    if paper_id is not None:
        query = query.where(ZoteroExport.paper_id == paper_id)
    rows = session.scalars(
        query.order_by(ZoteroExport.created_at.desc(), ZoteroExport.id.desc()).limit(limit)
    )
    return {"items": [export_payload(r) for r in rows]}
