"""Member settings, export receipts and resumable Zotero delivery."""

import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, Literal

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    MemberProfile,
    MemberRecommendation,
    Paper,
    PaperSummary,
)
from app.db.models_zotero import ZoteroExport, ZoteroSetting
from app.services.profile_learning import record_zotero_saved_event
from app.services.zotero_attachment import source_urls, write_pdf_attachment
from app.services.zotero_attempt import ExportAttempt, ExportSuperseded
from app.services.zotero_client import (
    ZoteroClient,
    ZoteroClientError,
    normalize_paper_identifiers,
    render_child_note_html,
)
from app.services.zotero_env import clear_diagnostics_cache, probe_zotero_diagnostics
from app.services.zotero_notes import (
    TEMPLATE_VERSION,
    build_note_context,
    prepare_reading_note,
    prepare_reading_note_with_artifact,
    reading_version,
    recommendation_note,
)
from app.services.zotero_webdav import ZoteroWebDAVClient

logger = logging.getLogger(__name__)
EXPORT_STALE_AFTER = timedelta(minutes=7)
_COLLECTIONS_CACHE_TTL_SECONDS = 60.0
_COLLECTIONS_CACHE_LOCK = threading.Lock()
_COLLECTIONS_CACHE: dict[tuple[str, str, str, str], tuple[float, dict[str, Any]]] = {}
_DEFAULT_PREPARE_READING_NOTE = prepare_reading_note
_WEB_TRANSFER_NOTICES: dict[str, str] = {
    "zotero_storage": "论文元数据、笔记和可下载的 PDF 将发送至 Zotero Web 个人库。",
    "webdav": "论文元数据与笔记将发送至 Zotero Web 个人库，PDF 附件直传至你配置的 WebDAV。",
    "linked_url": (
        "论文元数据、笔记与公开 PDF 链接将发送至 Zotero Web 个人库（不上传 PDF 文件）。"
    ),
    "skip": "仅论文元数据与笔记将发送至 Zotero Web 个人库（跳过 PDF 附件）。",
}


def clear_collections_cache() -> None:
    with _COLLECTIONS_CACHE_LOCK:
        _COLLECTIONS_CACHE.clear()


def export_is_stale(row: ZoteroExport) -> bool:
    changed = row.updated_at or row.created_at
    if row.status not in {"queued", "running"} or changed is None:
        return False
    if changed.tzinfo is None:
        changed = changed.replace(tzinfo=UTC)
    return datetime.now(UTC) - changed >= EXPORT_STALE_AFTER


def mark_export_interrupted(row: ZoteroExport, code: str, message: str) -> None:
    row.status = "partial" if row.item_key else "failed"
    row.retryable = True
    row.error_code, row.error_message = code, message
    row.finished_at = datetime.now(UTC)


def mark_export_queue_failed(session: Session, export_id: str) -> ZoteroExport | None:
    row = session.get(ZoteroExport, export_id, with_for_update=True, populate_existing=True)
    if row is not None and row.status == "queued":
        mark_export_interrupted(row, "queue_unavailable", "Zotero 任务未能排队，请重试。")
    session.commit()
    if row is not None:
        session.refresh(row)
    return row


def _reset_export_for_retry(row: ZoteroExport) -> None:
    if row.pdf_status != "saved":
        row.pdf_status, row.pdf_detail = "pending", None
    row.status = "queued"
    row.updated_at = datetime.now(UTC)
    row.retryable = False
    row.error_code = row.error_message = row.finished_at = None


def authorize_local_member(
    session: Session,
    settings: Settings,
    member_profile_id: int,
    *,
    client: ZoteroClient | None = None,
) -> dict[str, Any]:
    key, server = (client or ZoteroClient(settings)).authorize_local()
    session.execute(
        select(MemberProfile.id).where(MemberProfile.id == member_profile_id).with_for_update()
    )
    pref = _setting(session, member_profile_id) or ZoteroSetting(
        member_profile_id=member_profile_id,
        auto_export_must_read=settings.zotero_auto_export_must_read,
    )
    pref.local_api_key, pref.local_server_id = key, server
    session.add(pref)
    session.flush()
    clear_collections_cache()
    clear_diagnostics_cache()
    return get_settings_payload(session, settings, member_profile_id)


def enqueue_auto_must_read_exports(
    session: Session, settings: Settings, *, job_id: str, client: ZoteroClient | None = None
) -> list[str]:
    if settings.zotero_mode == "disabled":
        return []
    rule = None
    active_direction_version = None
    if settings.desktop_managed and settings.single_user_mode:
        from app.db.models_research_directions import ResearchDirection
        from app.services.desktop_delivery import read_delivery

        rule = read_delivery(settings).archive_rule
        if rule is not None:
            direction = session.get(ResearchDirection, rule.direction_id)
            if (
                direction is None or direction.archived_at is not None
                or not direction.active_version_id
            ):
                return []
            active_direction_version = direction.active_version_id
    query = (
        select(MemberRecommendation, Paper)
        .join(Paper, Paper.id == MemberRecommendation.paper_id)
        .outerjoin(
            ZoteroSetting, ZoteroSetting.member_profile_id == MemberRecommendation.member_profile_id
        )
        .where(
            MemberRecommendation.job_id == job_id,
            MemberRecommendation.status == "pushed",
        )
        .order_by(MemberRecommendation.member_profile_id, MemberRecommendation.id)
    )
    if rule is None:
        query = query.where(func.coalesce(
            ZoteroSetting.auto_export_must_read, settings.zotero_auto_export_must_read,
        ))
    # Preflight the entire batch before taking the first member row lock.
    pending = []
    for rec, paper in session.execute(query):
        snapshot = (rec.combined_evidence or {}).get("decision_snapshot")
        if not isinstance(snapshot, dict) or snapshot.get("deliverable") is not True:
            continue
        decision = snapshot.get("decision") or {}
        if decision.get("tier") != "must_read" or decision.get("critic_passed") is not True:
            continue
        target_client = client
        if rule is not None:
            if not any(
                hit.get("direction_id") == rule.direction_id
                and hit.get("version_id") == active_direction_version
                and int(hit.get("score") or 0) >= max(80, settings.recommendation_threshold)
                for hit in (rec.direction_evidence or [])
            ):
                continue
            target_client = client or _client(settings, _setting(session, rec.member_profile_id))
            if (target_client.mode, target_client.library_id) != (rule.mode, rule.library_id):
                logger.warning("Zotero direction rule needs a new library authorization")
                continue
        try:
            persist = _prepare_paper_export(
                session,
                settings,
                member_profile_id=rec.member_profile_id,
                paper=paper,
                decision_snapshot=snapshot,
                recommendation=rec,
                collection_key=rule.collection_key if rule else None,
                trigger="auto",
                client=target_client,
            )
        except ZoteroClientError as exc:
            logger.warning("Skipping Zotero export for recommendation %s: %s", rec.id, exc.code)
            continue
        pending.append(persist)
    ids = []
    for persist in pending:
        row, created = persist()
        if created:
            ids.append(row.id)
    return ids


def export_payload(row: ZoteroExport) -> dict[str, Any]:
    stale = export_is_stale(row)
    note_version = str(row.note_version or "")
    upgrade_available = bool(
        row.item_key
        and row.note_key
        and not note_version.startswith(TEMPLATE_VERSION + "-")
    )
    return {
        "export_id": row.id,
        "paper_id": row.paper_id,
        "status": ("partial" if row.item_key else "failed") if stale else row.status,
        "mode": row.mode,
        "library_id": row.library_id,
        "collection_key": row.collection_key,
        "collection_path": row.collection_path,
        "trigger": row.trigger,
        "item_key": row.item_key,
        "note_key": row.note_key,
        "recommendation_note_key": row.recommendation_note_key,
        "notes_expected": 2 if row.note_context else 1,
        "note_version": note_version,
        "note_upgrade_available": upgrade_available,
        "pdf_status": row.pdf_status,
        "pdf_attachment_key": row.pdf_attachment_key if row.pdf_status == "saved" else None,
        "pdf_detail": row.pdf_detail,
        "retryable": stale or row.retryable,
        "error_code": "worker_interrupted" if stale else row.error_code,
        "error_message": "Zotero 入库任务未返回，可重试。" if stale else row.error_message,
        "created_at": row.created_at.isoformat(),
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


def _setting(session: Session, member: int) -> ZoteroSetting | None:
    return session.scalar(select(ZoteroSetting).where(ZoteroSetting.member_profile_id == member))


def _client(settings: Settings, pref: ZoteroSetting | None) -> ZoteroClient:
    return ZoteroClient(
        settings,
        local_api_key=pref.local_api_key if pref else None,
        local_server_id=pref.local_server_id if pref else None,
    )


def _same_library(pref: ZoteroSetting | None, client: ZoteroClient) -> bool:
    return not pref or pref.destination_library in (None, f"{client.mode}:{client.library_id}")


def get_settings_payload(
    session: Session,
    settings: Settings,
    member_profile_id: int,
    *,
    refresh_diagnostics: bool = False,
) -> dict[str, Any]:
    pref = _setting(session, member_profile_id)
    client = _client(settings, pref)
    same = _same_library(pref, client)
    strategy = (
        settings.zotero_web_pdf_strategy if settings.zotero_mode == "web" else "zotero_storage"
    )
    webdav_configured = bool(
        settings.zotero_webdav_url.strip()
        and settings.zotero_webdav_username.strip()
        and settings.zotero_webdav_password.get_secret_value().strip()
    )
    notice = ""
    if settings.zotero_mode == "web":
        notice = _WEB_TRANSFER_NOTICES.get(strategy, _WEB_TRANSFER_NOTICES["zotero_storage"])
    return {
        "mode": settings.zotero_mode,
        "library_id": client.library_id if settings.zotero_mode != "disabled" else "",
        "default_collection_key": (
            (pref.default_collection_key if pref else None)
            or settings.zotero_default_collection_key
        )
        if same
        else "",
        "auto_export_must_read": (
            same and (pref.auto_export_must_read if pref else settings.zotero_auto_export_must_read)
        ),
        "local_authorized": bool(pref and pref.local_api_key and pref.local_server_id),
        "web_configured": bool(
            settings.zotero_library_id and settings.zotero_api_key.get_secret_value()
        ),
        "web_pdf_strategy": settings.zotero_web_pdf_strategy,
        "webdav_configured": webdav_configured,
        "webdav_url": settings.zotero_webdav_url,
        "webdav_username": settings.zotero_webdav_username,
        "external_transfer_notice": notice,
        "diagnostics": probe_zotero_diagnostics(settings, refresh=refresh_diagnostics),
    }


def _list_collections_cached(
    client: ZoteroClient, *, use_cache: bool, refresh: bool
) -> dict[str, Any]:
    if not use_cache:
        return client.list_collections()
    key_digest = hashlib.sha256(client.key.encode("utf-8")).hexdigest()[:16] if client.key else ""
    cache_key = (client.mode, client.library_id, client.server_id, key_digest)
    now = time.monotonic()
    if not refresh:
        with _COLLECTIONS_CACHE_LOCK:
            cached = _COLLECTIONS_CACHE.get(cache_key)
            if cached and now - cached[0] < _COLLECTIONS_CACHE_TTL_SECONDS:
                return dict(cached[1])
    result = client.list_collections()
    with _COLLECTIONS_CACHE_LOCK:
        _COLLECTIONS_CACHE[cache_key] = (now, dict(result))
    return result


def get_collections_payload(
    session: Session,
    settings: Settings,
    member_profile_id: int,
    *,
    page: int = 1,
    page_size: int = 100,
    refresh: bool = False,
    client: ZoteroClient | None = None,
) -> dict[str, Any]:
    if page < 1 or page_size < 1:
        raise ValueError("page and page_size must be positive")
    pref = _setting(session, member_profile_id)
    use_cache = client is None
    active_client = client or _client(settings, pref)
    result = _list_collections_cached(active_client, use_cache=use_cache, refresh=refresh)
    start = (page - 1) * page_size
    items = result["items"]
    return {
        **result,
        "items": items[start : start + page_size],
        "total": len(items),
        "page": page,
        "page_size": page_size,
        "default_collection_key": (pref.default_collection_key if pref else None)
        or settings.zotero_default_collection_key
        if _same_library(pref, active_client)
        else "",
    }


def get_status_payload(
    session: Session,
    settings: Settings,
    member_profile_id: int,
    *,
    refresh: bool = False,
    client: ZoteroClient | None = None,
) -> dict[str, Any]:
    """Lightweight connection + diagnostics status for tray & header indicators."""
    pref_payload = get_settings_payload(
        session, settings, member_profile_id, refresh_diagnostics=refresh
    )
    if settings.zotero_mode == "disabled":
        return {
            "mode": "disabled",
            "library_id": "",
            "authorized": False,
            "can_read": False,
            "can_write": False,
            "reason_code": "zotero_disabled",
            "error_message": None,
            "total": 0,
            "diagnostics": pref_payload["diagnostics"],
        }
    try:
        cols = get_collections_payload(
            session,
            settings,
            member_profile_id,
            page=1,
            page_size=1,
            refresh=refresh,
            client=client,
        )
        return {
            "mode": cols["mode"],
            "library_id": cols["library_id"],
            "authorized": cols["authorized"],
            "can_read": bool(cols.get("can_read", True)),
            "can_write": cols["can_write"],
            "reason_code": cols.get("reason_code"),
            "error_message": None,
            "total": cols["total"],
            "diagnostics": pref_payload["diagnostics"],
        }
    except ZoteroClientError as exc:
        return {
            "mode": pref_payload["mode"],
            "library_id": pref_payload["library_id"],
            "authorized": False,
            "can_read": False,
            "can_write": False,
            "reason_code": exc.code,
            "error_message": exc.message,
            "total": 0,
            "diagnostics": pref_payload["diagnostics"],
        }


def _destination(client: ZoteroClient, key: str) -> tuple[str, str]:
    if client.mode == "disabled":
        raise ZoteroClientError("zotero_disabled", "Zotero 导出已关闭")
    if not key:
        raise ZoteroClientError("collection_not_found", "请选择目标目录")
    result = client.list_collections()
    item = next((item for item in result["items"] if item["key"] == key), None)
    if item is None:
        raise ZoteroClientError("collection_not_found", "目标目录不存在")
    if not result["can_write"] or not item["can_write"]:
        raise ZoteroClientError(result["reason_code"] or "no_write_permission", "目标目录不可写")
    return result["library_id"], item["path"]


def update_settings_payload(
    session: Session,
    settings: Settings,
    member_profile_id: int,
    *,
    default_collection_key: str | None = None,
    auto_export_must_read: bool | None = None,
    client: ZoteroClient | None = None,
) -> dict[str, Any]:
    # Perform outbound Zotero validation BEFORE acquiring the member row lock
    # so slow remote HTTP never holds a database FOR UPDATE lock.
    initial_pref = _setting(session, member_profile_id)
    initial_key = (
        default_collection_key
        if default_collection_key is not None
        else (initial_pref.default_collection_key if initial_pref else None)
    )
    initial_auto = (
        (
            initial_pref.auto_export_must_read
            if initial_pref
            else settings.zotero_auto_export_must_read
        )
        if auto_export_must_read is None
        else auto_export_must_read
    )
    destination_library: str | None = None
    if default_collection_key or initial_auto:
        active_client = client or _client(settings, initial_pref)
        library, _ = _destination(
            active_client, initial_key or settings.zotero_default_collection_key
        )
        destination_library = f"{active_client.mode}:{library}"

    session.execute(
        select(MemberProfile.id).where(MemberProfile.id == member_profile_id).with_for_update()
    )
    pref = _setting(session, member_profile_id)
    if pref is None:
        pref = ZoteroSetting(
            member_profile_id=member_profile_id,
            auto_export_must_read=settings.zotero_auto_export_must_read,
        )
    key = (
        default_collection_key
        if default_collection_key is not None
        else pref.default_collection_key
    )
    auto = pref.auto_export_must_read if auto_export_must_read is None else auto_export_must_read
    if destination_library is not None:
        pref.destination_library = destination_library
    pref.default_collection_key = key or None
    pref.auto_export_must_read = auto
    session.add(pref)
    session.flush()
    clear_collections_cache()
    return get_settings_payload(session, settings, member_profile_id)


def _dedupe_key(mode: str, library: str, paper: Paper, collection: str, version: str) -> str:
    ids = normalize_paper_identifiers(paper)
    identity = ids["doi"] or ids["arxiv_id"] or ids["canonical_url"] or ids["source_key"]
    return hashlib.sha256(
        json.dumps([mode, library, identity, collection, version]).encode()
    ).hexdigest()


def _check_remote_pdf_ok(
    settings: Settings,
    client: ZoteroClient,
    paper: Paper,
    existing: ZoteroExport,
    strategy: str,
) -> bool:
    if not (existing.pdf_attachment_key and existing.item_key):
        return False
    if strategy == "linked_url":
        return bool(client.find_linked_pdf(existing.item_key, source_urls=source_urls(paper)))
    if strategy == "webdav" and existing.pdf_md5:
        try:
            return ZoteroWebDAVClient(settings).attachment_matches(
                existing.pdf_attachment_key, existing.pdf_md5
            )
        except ZoteroClientError:
            return False
    if existing.pdf_md5:
        return client.stored_pdf_matches(
            existing.pdf_attachment_key, existing.item_key, existing.pdf_md5
        )
    return False


def _find_manual_upgrade_candidate(
    session: Session,
    query: Select[tuple[ZoteroExport]],
    *,
    paper_id: int,
    mode: str,
    library_id: str,
    collection_key: str,
) -> ZoteroExport | None:
    return session.scalar(
        query.where(
            ZoteroExport.paper_id == paper_id,
            ZoteroExport.mode == mode,
            ZoteroExport.library_id == library_id,
            ZoteroExport.collection_key == collection_key,
            ZoteroExport.item_key.is_not(None),
            ZoteroExport.note_key.is_not(None),
            ZoteroExport.status.in_(("succeeded", "partial")),
        )
        .order_by(ZoteroExport.created_at.desc())
        .limit(1)
    )


def enqueue_paper_export(
    session: Session,
    settings: Settings,
    *,
    member_profile_id: int,
    paper: Paper,
    decision_snapshot: dict[str, Any] | None,
    recommendation: MemberRecommendation | None = None,
    collection_key: str | None = None,
    trigger: Literal["manual", "auto"] = "manual",
    idempotency_key: str | None = None,
    client: ZoteroClient | None = None,
) -> tuple[ZoteroExport, bool]:
    persist = _prepare_paper_export(
        session, settings, member_profile_id=member_profile_id, paper=paper,
        decision_snapshot=decision_snapshot, recommendation=recommendation,
        collection_key=collection_key, trigger=trigger, idempotency_key=idempotency_key,
        client=client,
    )
    return persist()


def _prepare_paper_export(
    session: Session,
    settings: Settings,
    *,
    member_profile_id: int,
    paper: Paper,
    decision_snapshot: dict[str, Any] | None,
    recommendation: MemberRecommendation | None,
    collection_key: str | None,
    trigger: Literal["manual", "auto"],
    client: ZoteroClient | None,
    idempotency_key: str | None = None,
) -> Callable[[], tuple[ZoteroExport, bool]]:
    query = select(ZoteroExport).where(ZoteroExport.member_profile_id == member_profile_id)

    # Phase 1 (unlocked): run all outbound Zotero / WebDAV HTTP calls before
    # taking SELECT ... FOR UPDATE on member_profiles.
    existing_idem = (
        session.scalar(query.where(ZoteroExport.idempotency_key == idempotency_key))
        if idempotency_key is not None
        else None
    )
    active_client: ZoteroClient | None = None
    key = ""
    library_id = ""
    path = ""
    context: dict[str, Any] = {}
    version = ""
    reason_html = ""
    dedupe = ""
    pdf_probe: tuple[str, str | None, str | None, str | None, bool] | None = None

    if existing_idem is None:
        pref = _setting(session, member_profile_id)
        key = (
            collection_key
            or (pref.default_collection_key if pref else "")
            or settings.zotero_default_collection_key
        )
        active_client = client or _client(settings, pref)
        if not collection_key and not _same_library(pref, active_client):
            raise ZoteroClientError("collection_not_found", "请重新选择当前资料库的归档文件夹")
        library_id, path = _destination(active_client, key)
        snapshot = decision_snapshot or {}
        summary = session.scalar(select(PaperSummary).where(PaperSummary.paper_id == paper.id))
        context = build_note_context(session, paper, recommendation, snapshot, summary=summary)
        version = reading_version(context)
        context["recommendation_id"] = recommendation.id if recommendation else None
        reason_html = recommendation_note(recommendation, snapshot)
        reason_version = hashlib.sha256(reason_html.encode()).hexdigest()
        dedupe = _dedupe_key(
            active_client.mode, library_id, paper, key, f"{version}/{reason_version}"
        )

        probe_existing = session.scalar(
            query.where(ZoteroExport.dedupe_key == dedupe, ZoteroExport.status != "failed")
            .order_by(ZoteroExport.created_at.desc())
            .limit(1)
        )
        probe_upgrading = False
        if probe_existing is None and trigger == "manual":
            probe_existing = _find_manual_upgrade_candidate(
                session,
                query,
                paper_id=paper.id,
                mode=active_client.mode,
                library_id=library_id,
                collection_key=key,
            )
            probe_upgrading = probe_existing is not None

        if (
            probe_existing is not None
            and not export_is_stale(probe_existing)
            and probe_existing.status == "succeeded"
        ):
            strategy = (
                settings.zotero_web_pdf_strategy
                if active_client.mode == "web"
                else "zotero_storage"
            )
            probe_needs_notes = probe_upgrading or (
                probe_existing.note_context is not None
                and (not probe_existing.note_key or not probe_existing.recommendation_note_key)
            )
            skip_pdf_probe = (
                trigger == "auto"
                and not probe_needs_notes
                and probe_existing.pdf_status in {"saved", "unavailable", "skipped"}
            ) or (probe_existing.pdf_status == "skipped" and strategy == "skip")
            if (
                not skip_pdf_probe
                and probe_existing.pdf_status == "saved"
                and probe_existing.pdf_attachment_key
                and probe_existing.item_key
            ):
                pdf_ok = _check_remote_pdf_ok(
                    settings, active_client, paper, probe_existing, strategy
                )
                pdf_probe = (
                    probe_existing.id,
                    probe_existing.pdf_attachment_key,
                    probe_existing.item_key,
                    probe_existing.pdf_md5,
                    pdf_ok,
                )

    return partial(
        _persist_export, session, settings, member_profile_id=member_profile_id, paper=paper,
        recommendation=recommendation, collection_key=collection_key, trigger=trigger,
        idempotency_key=idempotency_key, mode=active_client.mode if active_client else None,
        key=key, library_id=library_id, path=path, context=context, version=version,
        reason_html=reason_html, dedupe=dedupe, pdf_probe=pdf_probe,
    )


def _persist_export(
    session: Session,
    settings: Settings,
    *,
    member_profile_id: int,
    paper: Paper,
    recommendation: MemberRecommendation | None,
    collection_key: str | None,
    trigger: Literal["manual", "auto"],
    idempotency_key: str | None,
    mode: str | None,
    key: str,
    library_id: str,
    path: str,
    context: dict[str, Any],
    version: str,
    reason_html: str,
    dedupe: str,
    pdf_probe: tuple[str, str | None, str | None, str | None, bool] | None,
) -> tuple[ZoteroExport, bool]:
    # Phase 2 (locked, DB-only): serialize receipt mutations for this member.
    session.execute(
        select(MemberProfile.id).where(MemberProfile.id == member_profile_id).with_for_update()
    )
    # The preflight probe may have cached a receipt that another worker has since updated.
    query = (
        select(ZoteroExport).where(ZoteroExport.member_profile_id == member_profile_id)
        .execution_options(populate_existing=True)
    )
    if idempotency_key is not None:
        existing = session.scalar(query.where(ZoteroExport.idempotency_key == idempotency_key))
        if existing is not None:
            if existing.paper_id != paper.id or (
                collection_key is not None and existing.collection_key != collection_key
            ):
                raise ZoteroClientError("version_conflict", "该幂等键已用于其他论文或归档目录")
            if recommendation and existing.note_context and (
                existing.note_context.get("recommendation_id") != recommendation.id
            ):
                raise ZoteroClientError("version_conflict", "请为另一条推荐发起新的入库请求")
            if export_is_stale(existing) or (
                existing.status in {"failed", "partial"} and existing.retryable
            ):
                _reset_export_for_retry(existing)
                session.flush()
                return existing, True
            return existing, False
    if mode is None:
        raise ZoteroClientError("version_conflict", "入库请求状态已变更，请重试")

    existing = session.scalar(
        query.where(ZoteroExport.dedupe_key == dedupe, ZoteroExport.status != "failed")
        .order_by(ZoteroExport.created_at.desc())
        .limit(1)
    )
    if existing is None and trigger == "manual":
        # Upgrade any older receipt (legacy v1, empty reading-v2, or stale note version)
        # on the same item in-place without duplicating the parent item or PDF.
        existing = _find_manual_upgrade_candidate(
            session,
            query,
            paper_id=paper.id,
            mode=mode,
            library_id=library_id,
            collection_key=key,
        )
        if existing is not None:
            if existing.note_html and existing.note_key:
                context["legacy_note"] = {"key": existing.note_key, "html": existing.note_html}
            reason_changed = existing.recommendation_note_html != reason_html
            if (
                reason_changed
                and existing.recommendation_note_html
                and existing.recommendation_note_key
            ):
                context["legacy_recommendation_note"] = {
                    "key": existing.recommendation_note_key,
                    "html": existing.recommendation_note_html,
                }
            existing.note_context = context
            existing.note_version = version
            existing.dedupe_key = dedupe
            existing.recommendation_note_html = reason_html
            if reason_changed:
                existing.recommendation_note_key = None
            existing.note_key = existing.note_html = None
    if existing is not None:
        if export_is_stale(existing):
            _reset_export_for_retry(existing)
            session.flush()
            return existing, True
        if existing.status not in {"partial", "succeeded"}:
            return existing, False
        needs_notes = existing.note_context is not None and (
            not existing.note_key or not existing.recommendation_note_key
        )
        if existing.status == "succeeded":
            strategy = (
                settings.zotero_web_pdf_strategy
                if mode == "web"
                else "zotero_storage"
            )
            if (
                trigger == "auto"
                and not needs_notes
                and existing.pdf_status in {"saved", "unavailable", "skipped"}
            ):
                return existing, False
            if existing.pdf_status == "skipped" and strategy == "skip":
                if not needs_notes:
                    return existing, False
            elif (
                existing.pdf_status == "saved"
                and existing.pdf_attachment_key
                and existing.item_key
            ):
                if pdf_probe is not None and pdf_probe[:4] == (
                    existing.id,
                    existing.pdf_attachment_key,
                    existing.item_key,
                    existing.pdf_md5,
                ):
                    pdf_ok = pdf_probe[4]
                else:
                    # A concurrent export finished between pre-check and lock; preserve
                    # the freshly stored attachment instead of issuing HTTP under lock.
                    pdf_ok = bool(existing.pdf_md5 or strategy == "linked_url")
                if pdf_ok:
                    if not needs_notes:
                        return existing, False
                else:
                    existing.pdf_attachment_key = existing.pdf_md5 = None
                    existing.pdf_status = "pending"
            elif existing.pdf_status == "saved":
                existing.pdf_attachment_key = existing.pdf_md5 = None
                existing.pdf_status = "pending"
        _reset_export_for_retry(existing)
        session.flush()
        return existing, True
    row = ZoteroExport(
        member_profile_id=member_profile_id,
        paper_id=paper.id,
        mode=mode,
        library_id=library_id,
        collection_key=key,
        collection_path=path,
        trigger=trigger,
        idempotency_key=idempotency_key,
        dedupe_key=dedupe,
        note_version=version,
        note_context=context,
        recommendation_note_html=reason_html,
        pdf_status="pending",
        status="queued",
    )
    session.add(row)
    session.flush()
    return row, True


def _note_token(row: ZoteroExport, stage: str, version: str) -> str:
    identity = json.dumps([row.mode, row.library_id, row.item_key, stage, version])
    return hashlib.sha256(identity.encode()).hexdigest()[:32]


def _serialize_item_write(session: Session, row: ZoteroExport) -> None:
    # Destinations in one library share the remote parent and notes. Coordinate
    # just those exporters until the next durable receipt, without locking a
    # paper or export row across the remote call.
    if session.get_bind().dialect.name == "postgresql":
        key = f"zotero:{row.mode}:{row.library_id}:{row.paper_id}"
        session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))


def _matching_pair(session: Session, row: ZoteroExport) -> Select[tuple[ZoteroExport]]:
    _serialize_item_write(session, row)
    return select(ZoteroExport).where(
        ZoteroExport.id != row.id,
        ZoteroExport.member_profile_id == row.member_profile_id,
        ZoteroExport.paper_id == row.paper_id,
        ZoteroExport.mode == row.mode,
        ZoteroExport.library_id == row.library_id,
        ZoteroExport.item_key == row.item_key,
        ZoteroExport.note_context.is_not(None),
    )


def _sync_deep_note_to_recommendation(
    session: Session,
    row: ZoteroExport,
    context: dict[str, Any],
    synthesized_deep: dict[str, Any] | None,
) -> None:
    """Persist a newly synthesized deep_note/document_id back to the workbench recommendation."""
    rec_id = context.get("recommendation_id")
    if not isinstance(rec_id, int) or synthesized_deep is None:
        return
    try:
        try:
            rec = session.get(MemberRecommendation, rec_id, with_for_update=True)
        except TypeError:
            rec = session.get(MemberRecommendation, rec_id)
        if (
            rec is None
            or rec.paper_id != row.paper_id
            or rec.member_profile_id != row.member_profile_id
        ):
            return
        paper = session.get(Paper, row.paper_id)
        if paper is None:
            return
        summary = session.scalar(select(PaperSummary).where(PaperSummary.paper_id == row.paper_id))
        evidence = dict(rec.combined_evidence or {})
        snapshot = evidence.get("decision_snapshot")
        doc_id = context.get("document_id")
        if isinstance(snapshot, dict):
            updated = dict(snapshot)
            updated["deep_note"] = synthesized_deep
            if isinstance(doc_id, str) and doc_id and not updated.get("document_id"):
                updated["document_id"] = doc_id
            note_html, note_ver = render_child_note_html(paper, summary, updated, use_saved=False)
            updated["local_note_html"] = note_html
            updated["note_version"] = note_ver
            evidence["decision_snapshot"] = updated
        else:
            evidence["zotero_deep_note"] = synthesized_deep
            if isinstance(doc_id, str) and doc_id:
                evidence["document_id"] = doc_id
        rec.combined_evidence = evidence
    except Exception:  # noqa: BLE001 - best-effort sync back to workbench
        logger.warning("Failed to sync synthesized deep note back to recommendation %s", rec_id)


def _write_paired_notes(
    session: Session, settings: Settings, client: ZoteroClient, row: ZoteroExport,
    attempt: ExportAttempt,
) -> ZoteroExport:
    if not row.recommendation_note_key:
        reason = row.recommendation_note_html
        if not reason:
            raise ZoteroClientError("upstream_error", "推荐理由快照暂不可用", True)
        version = hashlib.sha256(reason.encode()).hexdigest()
        prior = session.scalar(
            _matching_pair(session, row).where(
                ZoteroExport.recommendation_note_html == reason,
                ZoteroExport.recommendation_note_key.is_not(None),
            ).limit(1)
        )
        if prior:
            row.recommendation_note_key = prior.recommendation_note_key
        else:
            legacy_rec = (row.note_context or {}).get("legacy_recommendation_note")
            if isinstance(legacy_rec, dict) and client.update_generated_child_note(
                key=legacy_rec["key"],
                parent_item_key=str(row.item_key),
                original_html=legacy_rec["html"],
                note_html=reason,
            ):
                row.recommendation_note_key = legacy_rec["key"]
            else:
                row.recommendation_note_key = client.create_child_note(
                    parent_item_key=str(row.item_key),
                    note_html=reason,
                    write_token=_note_token(row, "recommendation", version),
                )
        attempt.checkpoint(session, row)
        row = attempt.current(session)

    if not row.note_html:
        assert row.note_context is not None
        prior = session.scalar(
            _matching_pair(session, row).where(
                ZoteroExport.note_version == row.note_version, ZoteroExport.note_html.is_not(None),
            ).order_by(ZoteroExport.note_key.is_not(None).desc()).limit(1)
        )
        synthesized_deep: dict[str, Any] | None = None
        if prior:
            row.note_html = prior.note_html
            row.note_key = prior.note_key
        else:
            # The reading note is written by the local model and can take a minute.
            # Release the item lock first, then check again for a draft made meanwhile.
            context = dict(row.note_context)
            attempt.checkpoint(session, row)
            if prepare_reading_note is _DEFAULT_PREPARE_READING_NOTE:
                draft, synthesized_deep = prepare_reading_note_with_artifact(context, settings)
            else:
                draft, synthesized_deep = prepare_reading_note(context, settings), None
            row = attempt.current(session)
            if row.note_html:
                return _write_paired_notes(session, settings, client, row, attempt)
            prior = session.scalar(
                _matching_pair(session, row).where(
                    ZoteroExport.note_version == row.note_version,
                    ZoteroExport.note_html.is_not(None),
                ).order_by(ZoteroExport.note_key.is_not(None).desc()).limit(1)
            )
            row.note_html = prior.note_html if prior else draft
            row.note_key = prior.note_key if prior else row.note_key
            if not prior and synthesized_deep is not None:
                _sync_deep_note_to_recommendation(session, row, context, synthesized_deep)
        # Keep the actual draft before sending it, including when a response gets lost.
        attempt.checkpoint(session, row)
        row = attempt.current(session)

    if not row.note_key:
        assert row.note_html is not None
        prior = session.scalar(
            _matching_pair(session, row).where(
                ZoteroExport.note_version == row.note_version, ZoteroExport.note_key.is_not(None),
            ).limit(1)
        )
        if prior:
            row.note_key = prior.note_key
        else:
            legacy = (row.note_context or {}).get("legacy_note")
            if isinstance(legacy, dict) and client.update_generated_child_note(
                key=legacy["key"], parent_item_key=str(row.item_key),
                original_html=legacy["html"], note_html=row.note_html,
            ):
                row.note_key = legacy["key"]
            else:
                row.note_key = client.create_child_note(
                    parent_item_key=str(row.item_key), note_html=row.note_html,
                    write_token=_note_token(row, "reading", row.note_version),
                )
        attempt.checkpoint(session, row)
        row = attempt.current(session)
    return row


def _write_legacy_note(
    session: Session, client: ZoteroClient, row: ZoteroExport, paper: Paper,
    summary: PaperSummary | None, attempt: ExportAttempt,
) -> None:
    if row.note_key:
        return
    note, version = row.note_html, row.note_version
    if not note:
        evidence = session.scalar(
            select(MemberRecommendation.combined_evidence)
            .where(
                MemberRecommendation.member_profile_id == row.member_profile_id,
                MemberRecommendation.paper_id == row.paper_id,
            )
            .order_by(MemberRecommendation.recommended_at.desc(), MemberRecommendation.id.desc())
            .limit(1)
        )
        snapshot = (evidence or {}).get("decision_snapshot")
        note, version = render_child_note_html(
            paper, summary, snapshot if isinstance(snapshot, dict) else None
        )
    identity = (
        json.dumps([row.mode, row.library_id, row.item_key, version]) if row.note_html
        else f"{row.id}/note"
    )
    row.note_key = client.create_child_note(
        parent_item_key=str(row.item_key), note_html=note,
        write_token=hashlib.sha256(identity.encode()).hexdigest()[:32],
    )
    row.note_version = version
    row.dedupe_key = _dedupe_key(row.mode, row.library_id, paper, row.collection_key, version)
    attempt.checkpoint(session, row)


def execute_zotero_export(
    session: Session, settings: Settings, export_id: str, *, client: ZoteroClient | None = None
) -> ZoteroExport:
    query = (
        select(ZoteroExport)
        .where(ZoteroExport.id == export_id)
        .execution_options(populate_existing=True)
    )
    row = session.execute(query.with_for_update()).scalar_one()
    if row.status == "succeeded" or (row.status == "running" and not export_is_stale(row)):
        return row
    prior_readback_mismatch = row.error_code == "readback_mismatch"
    row.status = "running"
    attempt = ExportAttempt(export_id, datetime.now(UTC))
    row.updated_at = attempt.stamp
    row.finished_at = row.error_code = row.error_message = None
    row.retryable = False
    session.commit()

    def _clear_stale_receipt(target_row: ZoteroExport, stale_target: str | None) -> None:
        if stale_target == "parent":
            target_row.item_key = None
            target_row.note_key = None
            target_row.recommendation_note_key = None
            target_row.pdf_attachment_key = None
            target_row.pdf_md5 = None
            target_row.pdf_status = "pending"
        elif stale_target == "note":
            target_row.note_key = None
        elif stale_target == "recommendation_note":
            target_row.recommendation_note_key = None
        elif stale_target == "notes":
            target_row.note_key = None
            target_row.recommendation_note_key = None

    # The committed running claim excludes duplicate tasks. Reload each receipt
    # without holding a row lock during PDF downloads, model calls or Zotero I/O.
    pdf_error: ZoteroClientError | None = None
    try:
        row = attempt.current(session)
        client = client or _client(settings, _setting(session, row.member_profile_id))
        if settings.zotero_mode == "disabled":
            raise ZoteroClientError("zotero_disabled", "Zotero 导出已关闭")
        if (
            settings.zotero_mode != row.mode
            or client.mode != row.mode
            or client.library_id != row.library_id
        ):
            raise ZoteroClientError("unauthorized", "当前模式或库与导出目标不一致")
        # Different destinations can enqueue the same paper. Serialize parent lookup/creation.
        paper = session.execute(select(Paper).where(Paper.id == row.paper_id)).scalar_one()
        summary = session.scalar(select(PaperSummary).where(PaperSummary.paper_id == row.paper_id))
        recovered_stale = False
        while True:
            if not row.item_key:
                _serialize_item_write(session, row)
                known_item_key = session.scalar(
                    select(ZoteroExport.item_key).where(
                        ZoteroExport.paper_id == row.paper_id,
                        ZoteroExport.member_profile_id == row.member_profile_id,
                        ZoteroExport.mode == row.mode,
                        ZoteroExport.library_id == row.library_id,
                        ZoteroExport.item_key.is_not(None),
                    ).order_by(ZoteroExport.updated_at.desc()).limit(1)
                )
                row.item_key = client.ensure_parent_in_collection(
                    paper=paper, collection_key=row.collection_key,
                    write_token=hashlib.sha256(f"{export_id}/parent".encode()).hexdigest()[:32],
                    known_item_key=known_item_key,
                )
                attempt.checkpoint(session, row)
                row = attempt.current(session)
            if row.pdf_status not in {"saved", "skipped"}:
                try:
                    row = write_pdf_attachment(session, settings, client, paper, row, attempt)
                except ZoteroClientError as exc:
                    pdf_error = exc
                attempt.checkpoint(session, row)
                row = attempt.current(session)
            # Refresh note_context if PDF acquisition just persisted full text that was absent
            # at enqueue time (e.g., daily_digest papers whose PDF was fetched during export).
            if (
                row.note_context is not None
                and not row.note_html
                and not row.note_context.get("has_fulltext")
            ):
                rec_id = row.note_context.get("recommendation_id")
                rec = session.scalar(
                    select(MemberRecommendation).where(
                        MemberRecommendation.id == rec_id,
                        MemberRecommendation.member_profile_id == row.member_profile_id,
                        MemberRecommendation.paper_id == row.paper_id,
                    )
                ) if isinstance(rec_id, int) else None
                evidence = rec.combined_evidence if rec else {}
                snapshot = (evidence or {}).get("decision_snapshot")
                refreshed = build_note_context(
                    session,
                    paper,
                    rec,
                    snapshot if isinstance(snapshot, dict) else {},
                    summary=summary,
                )
                if refreshed.get("has_fulltext"):
                    old_ctx = row.note_context
                    refreshed["recommendation_id"] = rec_id
                    for keep_key in ("legacy_note", "legacy_recommendation_note"):
                        if isinstance(old_ctx.get(keep_key), dict):
                            refreshed[keep_key] = old_ctx[keep_key]
                    if "pdf_attempt_nonce" in old_ctx:
                        refreshed["pdf_attempt_nonce"] = old_ctx["pdf_attempt_nonce"]
                    row.note_context = refreshed
                    row.note_version = reading_version(refreshed)
                    row.dedupe_key = _dedupe_key(
                        row.mode, row.library_id, paper, row.collection_key, row.note_version
                    )
                    attempt.checkpoint(session, row)
                    row = attempt.current(session)
            if row.note_context is not None:
                row = _write_paired_notes(session, settings, client, row, attempt)
            else:
                _write_legacy_note(session, client, row, paper, summary, attempt)
                row = attempt.current(session)
            if row.status == "succeeded":
                return row
            try:
                client.verify_readback(
                    item_key=str(row.item_key),
                    collection_key=row.collection_key,
                    note_key=str(row.note_key),
                    recommendation_note_key=row.recommendation_note_key,
                )
                break
            except ZoteroClientError as readback_exc:
                if (
                    readback_exc.code == "readback_mismatch"
                    and readback_exc.stale_target
                    and prior_readback_mismatch
                    and not recovered_stale
                ):
                    # On retry after a prior readback mismatch, clear the stale key
                    # and recreate once instead of looping forever.
                    _clear_stale_receipt(row, readback_exc.stale_target)
                    attempt.checkpoint(session, row)
                    row = attempt.current(session)
                    recovered_stale = True
                    continue
                raise
        if row.trigger == "manual" and not row.feedback_recorded:
            # Match the enqueue lock order (member, then receipt).
            session.execute(
                select(MemberProfile.id)
                .where(MemberProfile.id == row.member_profile_id)
                .with_for_update()
            )
        row = attempt.current(session, lock=True)
        if row.trigger == "manual" and not row.feedback_recorded:
            record_zotero_saved_event(
                session,
                row.member_profile_id,
                row.paper_id,
                topics=(summary.keywords if summary else None) or paper.categories,
            )
            row.feedback_recorded = True
        # Commit the feedback event and its final readback receipt atomically.
        row.status = "partial" if pdf_error is not None else "succeeded"
        row.error_code = pdf_error.code if pdf_error else None
        row.error_message = pdf_error.message if pdf_error else None
        row.retryable = bool(pdf_error is not None)
    except ExportSuperseded:
        session.rollback()
        return session.execute(query).scalar_one()
    except Exception as exc:
        session.rollback()
        try:
            row = attempt.current(session, lock=True)
        except ExportSuperseded:
            return session.execute(query).scalar_one()
        if isinstance(exc, ZoteroClientError):
            if exc.code == "readback_mismatch" and exc.stale_target and (
                exc.stale_definite or prior_readback_mismatch
            ):
                _clear_stale_receipt(row, exc.stale_target)
            row.status = "partial" if row.item_key else "failed"
            row.retryable, row.error_code, row.error_message = exc.retryable, exc.code, exc.message
        else:
            logger.exception("Zotero export interrupted: %s", export_id)
            mark_export_interrupted(row, "worker_interrupted", "Zotero 入库意外中断，可重试。")
    row.finished_at = datetime.now(UTC)
    session.commit()
    return row
