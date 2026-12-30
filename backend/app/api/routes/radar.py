import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import Response
from kombu.exceptions import OperationalError  # type: ignore[import-untyped]
from pydantic import BaseModel, Field
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.security import MemberPrincipal, require_member
from app.core.config import get_settings
from app.db.models import (
    JobRun,
    JobStatus,
    MemberProfile,
    MemberRecommendation,
    Paper,
    PaperSummary,
    ProfileEvent,
)
from app.db.models_paper_insights import PaperDocument
from app.db.session import get_db
from app.services.abstract_translation import (
    ABSTRACT_QUEUE_TIMEOUT,
    find_translation,
    request_translation,
    translation_dispatch_failed,
    translation_payload,
)
from app.services.daily_scan import DailyScanInput, preferences_payload, save_preferences
from app.services.jobs import ScanTimeoutError, mark_job_cancel_requested, mark_job_failed
from app.services.llm_service import (
    LlmConfigurationError,
    LlmService,
    LlmUnavailableError,
    check_llm_config,
    probe_ollama_readiness,
)
from app.services.member_chats import profile_for_open_id
from app.services.paper_decision import regenerate_deep_reading_note
from app.services.paper_documents import (
    FulltextUnavailable,
    parse_document,
    read_document,
    render_page_png,
)
from app.services.pdf_table_evidence import TABLE_LABEL_RE, table_crop
from app.services.profile_learning import empty_profile_data
from app.services.radar_scan import (
    QUEUE_TIMEOUT,
    ScanGoalConflictError,
    build_profile_input_snapshot,
    find_scan,
    finish_cancelled_scan,
    request_scan,
    retry_phases,
    scan_history,
    scan_payload,
    scan_profile_ready,
    scan_status,
    signal_scan_cancel,
)
from app.services.research_directions import direction_contexts_for_open_id
from app.services.text_grounding import concise_direction_terms, ground_direction_terms_in_paper
from app.services.zotero_client import render_child_note_html
from app.workers.radar_tasks import run_paper_abstract_translation, run_workspace_scan

router = APIRouter(prefix="/api/member/radar", tags=["personal-workspace"])
Member = Annotated[MemberPrincipal, Depends(require_member)]
Db = Annotated[Session, Depends(get_db)]


class RunScanRequest(BaseModel):
    goal: str | None = Field(default=None, max_length=500)
    include_news: bool | None = None


def _abstract_paper(session: Session, principal: MemberPrincipal, rec_id: int) -> Paper:
    if not get_settings().single_user_mode:
        raise HTTPException(404, "未找到这篇推送")
    paper = session.scalar(
        select(Paper)
        .join(MemberRecommendation, Paper.id == MemberRecommendation.paper_id)
        .join(MemberProfile, MemberProfile.id == MemberRecommendation.member_profile_id)
        .where(
            MemberRecommendation.id == rec_id,
            MemberRecommendation.status == "pushed",
            MemberProfile.open_id == principal.open_id,
        )
    )
    if paper is None:
        raise HTTPException(404, "未找到这篇推送")
    return paper


@router.get("/abstracts/{rec_id}")
def get_abstract(rec_id: int, principal: Member, session: Db) -> dict[str, object]:
    paper = _abstract_paper(session, principal, rec_id)
    return translation_payload(paper, find_translation(session, paper), datetime.now(UTC))


@router.post("/abstracts/{rec_id}", status_code=202)
def translate_abstract(rec_id: int, principal: Member, session: Db) -> dict[str, object]:
    paper = _abstract_paper(session, principal, rec_id)
    now = datetime.now(UTC)
    job, attempt = request_translation(session, paper, now)
    session.commit()
    if job and attempt:
        try:
            run_paper_abstract_translation.apply_async(
                args=[job.id, attempt], task_id=attempt, expires=ABSTRACT_QUEUE_TIMEOUT, retry=False
            )
        except (OperationalError, OSError, RedisError):
            translation_dispatch_failed(session, job.id, attempt)
        session.refresh(job)
    return translation_payload(paper, job, datetime.now(UTC))


_EVIDENCE_TABLE_RE = TABLE_LABEL_RE


def _reading_row(
    session: Session, principal: MemberPrincipal, rec_id: int
) -> tuple[MemberRecommendation, Paper, dict[str, object]]:
    row = session.execute(
        select(MemberRecommendation, Paper)
        .join(Paper, Paper.id == MemberRecommendation.paper_id)
        .join(MemberProfile, MemberProfile.id == MemberRecommendation.member_profile_id)
        .where(
            MemberRecommendation.id == rec_id,
            MemberRecommendation.status == "pushed",
            MemberProfile.open_id == principal.open_id,
        )
    ).one_or_none()
    if not row:
        raise HTTPException(404, "未找到这篇推送")
    rec, paper = row
    snapshot = (rec.combined_evidence or {}).get("decision_snapshot") or {}
    return rec, paper, snapshot


_EVIDENCE_PNG_CACHE: OrderedDict[tuple[str, int, str, str], tuple[bytes, str]] = OrderedDict()
_EVIDENCE_PNG_CACHE_LOCK = threading.Lock()
_EVIDENCE_PNG_CACHE_MAX = 32


def _resolve_reading_document(
    session: Session, paper: Paper, snapshot: dict[str, object]
) -> PaperDocument | None:
    raw_id = snapshot.get("document_id")
    if isinstance(raw_id, str) and raw_id.strip():
        try:
            normalized_id = str(UUID(raw_id.strip()))
        except ValueError:
            normalized_id = ""
        if normalized_id:
            document = session.get(PaperDocument, normalized_id)
            if document and document.paper_id == paper.id and document.mime == "application/pdf":
                return document
    # Fallback: locate any verified PDF already stored for this paper.
    from app.services.zotero_notes import latest_paper_pdf_document

    return latest_paper_pdf_document(session, paper.id)


@router.get("/readings/{rec_id}/evidence-image")
def reading_evidence_image(
    rec_id: int,
    principal: Member,
    session: Db,
    page: int = Query(ge=1, le=1_000_000),
    locator: str | None = Query(default=None, max_length=120),
    view: Literal["crop", "page"] = "crop",
) -> Response:
    _, paper, snapshot = _reading_row(session, principal, rec_id)
    document = _resolve_reading_document(session, paper, snapshot)
    if document is None:
        raise HTTPException(404, "该本地阅读材料暂不可用")

    table_match = _EVIDENCE_TABLE_RE.match(locator) if view == "crop" and locator else None
    table_label = table_match[1].casefold() if table_match else ""
    cache_key = (document.content_hash, page, view, table_label)
    with _EVIDENCE_PNG_CACHE_LOCK:
        cached = _EVIDENCE_PNG_CACHE.get(cache_key)
        if cached is not None:
            _EVIDENCE_PNG_CACHE.move_to_end(cache_key)
    if cached is not None:
        png, actual_view = cached
    else:
        try:
            pdf_bytes = read_document(document.storage_key, get_settings())
        except (FileNotFoundError, ValueError, OSError) as exc:
            raise HTTPException(404, "该本地阅读材料暂不可用") from exc

        crop = table_crop(pdf_bytes, page, table_label) if table_label else None
        actual_view = "crop" if crop else "page"
        rendered = render_page_png(
            pdf_bytes,
            page,
            max_side=1400,
            crop=crop or (0, 0, 0, 0),
            min_side=360 if crop else 0,
        )
        if rendered is None:
            raise HTTPException(404, "请求的证据页码超出文档范围")
        png = rendered
        with _EVIDENCE_PNG_CACHE_LOCK:
            _EVIDENCE_PNG_CACHE[cache_key] = (png, actual_view)
            _EVIDENCE_PNG_CACHE.move_to_end(cache_key)
            while len(_EVIDENCE_PNG_CACHE) > _EVIDENCE_PNG_CACHE_MAX:
                _EVIDENCE_PNG_CACHE.popitem(last=False)
    return Response(
        png,
        media_type="image/png",
        headers={
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
            "X-Evidence-View": actual_view,
        },
    )


@router.get("/readings/{rec_id}/{asset}")
def reading_asset(
    rec_id: int,
    asset: Literal["note", "pdf"],
    principal: Member,
    session: Db,
) -> Response:
    _, paper, snapshot = _reading_row(session, principal, rec_id)
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    decision = snapshot.get("decision")
    local_note = snapshot.get("local_note_html")
    has_note_material = (
        (isinstance(decision, dict) and decision.get("tier") == "must_read")
        or isinstance(snapshot.get("deep_note"), dict)
        or (isinstance(local_note, str) and bool(local_note))
    )
    if asset == "note" and has_note_material:
        note, _ = render_child_note_html(paper, None, snapshot)
        headers["Content-Security-Policy"] = (
            "sandbox; default-src 'none'; style-src 'unsafe-inline'"
        )
        return Response(
            '<meta charset="UTF-8"><style>'
            "body{font:15.5px/1.75 system-ui,-apple-system,'PingFang SC','Microsoft YaHei',"
            "sans-serif;color:#1f1d1a;background:#fdfbf7;max-width:54rem;margin:2rem auto;"
            "padding:0 1.4rem 3rem}"
            "h1{font-size:1.55rem;line-height:1.35;margin:0 0 1.1rem;padding-bottom:.65rem;"
            "border-bottom:2px solid #c8372d}"
            "h2{font-size:1.12rem;line-height:1.35;margin:1.6rem 0 .6rem;color:#1f3a5f}"
            "h3{font-size:.96rem;margin:1rem 0 .4rem;color:#5b554c}"
            "blockquote{margin:0 0 1.2rem;padding:.75rem 1rem;border-left:3px solid #c8372d;"
            "background:#f7f2ea;color:#2b2722;font-weight:500}"
            "ul{margin:.35rem 0 .85rem;padding-left:1.35rem}li{margin:.35rem 0}"
            "table{width:100%;border-collapse:collapse;margin:.75rem 0 1rem;font-size:.92rem}"
            "th,td{border:1px solid #dfd7ca;padding:.45rem .65rem;text-align:left}"
            "th{background:#f3ede2;color:#2c2823;font-weight:600}"
            "p{margin:.45rem 0}"
            "</style>" + note,
            media_type="text/html",
            headers=headers,
        )
    if asset == "pdf":
        document = _resolve_reading_document(session, paper, snapshot)
        if document is not None:
            try:
                return Response(
                    read_document(document.storage_key, get_settings()),
                    media_type="application/pdf",
                    headers=headers,
                )
            except (FileNotFoundError, ValueError, OSError):
                pass
    raise HTTPException(404, "该本地阅读材料暂不可用")


@router.post("/readings/{rec_id}/note/regenerate")
def regenerate_reading_note(
    rec_id: int,
    principal: Member,
    session: Db,
) -> dict[str, object]:
    """On-demand regenerate the clean 5-section deep reading note for a must-read paper."""
    rec, paper, snapshot = _reading_row(session, principal, rec_id)
    raw_decision = snapshot.get("decision")
    if not isinstance(raw_decision, dict) or (
        raw_decision.get("tier") != "must_read"
        and not isinstance(snapshot.get("deep_note"), dict)
    ):
        raise HTTPException(404, "仅精读论文支持重新生成阅读笔记")
    decision: dict[str, object] = raw_decision

    settings = get_settings()
    try:
        if settings.llm_provider == "ollama":
            probe_ollama_readiness(settings)
        else:
            check_llm_config(settings)
    except (LlmConfigurationError, LlmUnavailableError) as exc:
        if settings.desktop_managed:
            raise HTTPException(
                503, "请在「设置 → 连接」确认本地模型已就绪，然后重试重新生成笔记。"
            ) from exc
        raise HTTPException(503, str(exc)) from exc

    document = _resolve_reading_document(session, paper, snapshot)
    pdf_bytes: bytes | None = None
    segments: list[dict[str, object]] = []
    if document is not None:
        if isinstance(document.segments, list):
            segments = [dict(seg) for seg in document.segments if isinstance(seg, dict)]
        try:
            pdf_bytes = read_document(document.storage_key, settings)
            if not segments and pdf_bytes:
                text_settings = settings.model_copy(update={"paper_review_vision_enabled": True})
                try:
                    parsed = parse_document(
                        pdf_bytes, "application/pdf", paper.url, text_settings
                    )
                    segments = [dict(seg) for seg in parsed.segments]
                except FulltextUnavailable:
                    pass
        except (FileNotFoundError, ValueError, OSError):
            pdf_bytes = None

    summary = session.scalar(select(PaperSummary).where(PaperSummary.paper_id == paper.id))
    confirmed = direction_contexts_for_open_id(session, principal.open_id)
    all_terms: list[str] = []
    all_aliases: dict[str, list[str]] = {}
    direction_name = ""
    if rec.direction_evidence and isinstance(rec.direction_evidence[0], dict):
        direction_name = str(rec.direction_evidence[0].get("direction_name") or "")
    for entry in confirmed:
        if not direction_name and entry.get("name"):
            direction_name = str(entry["name"])
        concepts = entry.get("keywords") or entry.get("concepts")
        methods = entry.get("methods")
        tasks = entry.get("tasks")
        all_terms.extend(
            concise_direction_terms(
                list(concepts) if isinstance(concepts, list) else [],
                list(methods) if isinstance(methods, list) else [],
                list(tasks) if isinstance(tasks, list) else [],
            )
        )
        raw_aliases = entry.get("term_aliases")
        if isinstance(raw_aliases, dict):
            for k, vals in raw_aliases.items():
                if isinstance(k, str) and isinstance(vals, list):
                    all_aliases[k] = [str(v) for v in vals if isinstance(v, str)]
    all_terms = list(dict.fromkeys(all_terms))
    grounded_terms, _ = (
        ground_direction_terms_in_paper(
            all_terms, paper.title, paper.abstract or "", term_aliases=all_aliases or None
        )
        if all_terms
        else ([], [])
    )
    if not grounded_terms:
        raw_topic_fit = decision.get("topic_fit")
        grounded_terms = (
            [str(t).strip() for t in raw_topic_fit if str(t or "").strip()]
            if isinstance(raw_topic_fit, list)
            else []
        )

    try:
        llm = LlmService(
            settings,
            deadline_monotonic=time.monotonic() + 180.0,
            priority="interactive",
        )
        updated_snapshot = regenerate_deep_reading_note(
            llm,
            paper=paper,
            summary=summary,
            snapshot=snapshot,
            segments=segments,
            pdf_bytes=pdf_bytes,
            direction_name=direction_name,
            verified_direction_terms=grounded_terms,
            all_direction_terms=all_terms,
            all_term_aliases=all_aliases or None,
            allow_vision_refresh=settings.llm_provider == "ollama"
            and bool(settings.minicpm_vision_model),
        )
    except (LlmConfigurationError, LlmUnavailableError) as exc:
        raise HTTPException(503, f"重新生成笔记失败：{exc}") from exc
    except ScanTimeoutError as exc:
        raise HTTPException(503, "重新生成笔记超时，请稍后重试。") from exc
    except ValueError as exc:
        raise HTTPException(502, "模型未能生成有效的精读笔记结构，请重试。") from exc

    locked_rec = session.scalar(
        select(MemberRecommendation)
        .where(MemberRecommendation.id == rec.id)
        .with_for_update()
    )
    if locked_rec is None:
        raise HTTPException(404, "推荐记录不存在")
    locked_rec.combined_evidence = {
        **(locked_rec.combined_evidence or {}),
        "decision_snapshot": updated_snapshot,
    }
    session.commit()
    comparisons = updated_snapshot.get("table_comparisons")
    return {
        "status": "ok",
        "note_version": updated_snapshot.get("note_version"),
        "has_deep_note": bool(updated_snapshot.get("deep_note")),
        "table_comparisons_count": len(comparisons) if isinstance(comparisons, list) else 0,
    }


@router.post("/run-now", status_code=202)
def run_now(
    principal: Member, session: Db, payload: Annotated[RunScanRequest | None, Body()] = None
) -> dict[str, object]:
    settings = get_settings()
    try:
        if settings.llm_provider == "ollama":
            probe_ollama_readiness(settings)
        else:
            check_llm_config(settings)
    except (LlmConfigurationError, LlmUnavailableError) as exc:
        if settings.desktop_managed:
            raise HTTPException(
                503, "请在「设置 → 连接」完成所选模型下载并测试连接，然后重新开始扫描。"
            ) from exc
        raise HTTPException(503, str(exc)) from exc
    snapshot = build_profile_input_snapshot(session, principal.open_id)
    if settings.desktop_managed and not scan_profile_ready(snapshot):
        raise HTTPException(422, "请先在「动态科研画像」保存研究兴趣或确认一个研究方向。")
    try:
        job, created = request_scan(
            session,
            principal.account_id,
            goal=payload.goal if payload else None,
            include_news=(
                payload.include_news
                if payload and payload.include_news is not None
                else not settings.desktop_managed
            ),
            profile_snapshot=snapshot,
        )
    except ScanGoalConflictError as exc:
        raise HTTPException(
            409,
            detail={
                "message": "已有不同目标或范围的扫描正在运行，请等待完成后重试。",
                "active_scan_id": exc.active_scan_id,
                "active_goal": exc.active_goal,
            },
        ) from exc
    return _dispatch_scan(session, job, created)


def _dispatch_scan(session: Session, job: JobRun, created: bool) -> dict[str, object]:
    session.commit()
    if created:
        try:
            run_workspace_scan.apply_async(
                args=[job.id], task_id=job.id, expires=QUEUE_TIMEOUT, retry=False
            )
        except (OperationalError, OSError, RedisError) as exc:
            current = session.get(JobRun, job.id, with_for_update=True, populate_existing=True)
            if current is not None and current.status == JobStatus.PENDING:
                message = "扫描任务未能排队，请检查 Redis 和任务 Worker 后重试。"
                mark_job_failed(current, message)
                session.commit()
                raise HTTPException(503, message) from exc
    session.refresh(job)
    return scan_payload(job, session)


@router.get("/scans/latest")
def latest_scan(principal: Member, session: Db) -> dict[str, object] | None:
    job = find_scan(session, principal.account_id)
    return scan_payload(job, session) if job else None


@router.get("/scans")
def list_scans(
    principal: Member, session: Db,
    page: int = Query(1, ge=1, le=1_000_000), page_size: int = Query(12, ge=1, le=50),
) -> dict[str, object]:
    rows = scan_history(session, principal.account_id, page_size + 1, (page - 1) * page_size)
    return {
        "items": [scan_payload(job) for job in rows[:page_size]],
        "has_more": len(rows) > page_size,
    }


@router.post("/scans/{scan_id}/cancel")
def cancel_scan(scan_id: str, principal: Member, session: Db) -> dict[str, object]:
    job = find_scan(session, principal.account_id, scan_id, lock=True)
    if job is None:
        raise HTTPException(404, "扫描任务不存在。")
    status = scan_status(job)
    if status in {"cancel_requested", "cancelled"}:
        return scan_payload(job)
    if not scan_payload(job)["cancellable"]:
        raise HTTPException(409, "当前任务已进入发布阶段或已结束。")
    if status == "running":
        mark_job_cancel_requested(job)
    else:
        finish_cancelled_scan(session, job)
    session.commit()
    signal_scan_cancel(job.id)
    return scan_payload(job)


@router.post("/scans/{scan_id}/retry", status_code=202)
def retry_scan(scan_id: str, principal: Member, session: Db) -> dict[str, object]:
    settings = get_settings()
    try:
        if settings.llm_provider == "ollama":
            probe_ollama_readiness(settings)
        else:
            check_llm_config(settings)
    except (LlmConfigurationError, LlmUnavailableError) as exc:
        if settings.desktop_managed:
            raise HTTPException(
                503, "请在「设置 → 连接」确认本地模型已就绪，然后重试扫描。"
            ) from exc
        raise HTTPException(503, str(exc)) from exc
    previous = find_scan(session, principal.account_id, scan_id)
    if previous is None:
        raise HTTPException(404, "扫描任务不存在。")
    phases = retry_phases(previous)
    if not phases:
        raise HTTPException(409, "这次扫描没有可重试的阶段。")
    try:
        job, created = request_scan(
            session, principal.account_id,
            goal=str(previous.parameters.get("goal") or "") or None,
            include_news="news" in phases,
            profile_snapshot=build_profile_input_snapshot(session, principal.open_id),
            retry_of=previous,
        )
    except ScanGoalConflictError as exc:
        raise HTTPException(409, "已有其他扫描任务在运行，请等待完成。") from exc
    return _dispatch_scan(session, job, created)


@router.get("/scan-schedule")
def get_scan_schedule(principal: Member, session: Db) -> dict[str, object]:
    settings = get_settings()
    if not settings.desktop_managed or not settings.single_user_mode:
        raise HTTPException(404, "定时扫描适用于桌面版工作台")
    return preferences_payload(session, settings, principal.account_id, datetime.now(UTC))


@router.put("/scan-schedule")
def update_scan_schedule(
    payload: DailyScanInput, principal: Member, session: Db
) -> dict[str, object]:
    settings = get_settings()
    if not settings.desktop_managed or not settings.single_user_mode:
        raise HTTPException(404, "定时扫描适用于桌面版工作台")
    now = datetime.now(UTC)
    save_preferences(session, settings, payload, now)
    return preferences_payload(session, settings, principal.account_id, now)


@router.get("/scans/{scan_id}")
def get_scan(scan_id: str, principal: Member, session: Db) -> dict[str, object]:
    job = find_scan(session, principal.account_id, scan_id)
    if job is None:
        raise HTTPException(404, "扫描任务不存在。")
    return scan_payload(job, session)


@router.get("/profile-events")
def profile_events(
    principal: Member,
    session: Db,
    limit: int = Query(20, ge=1, le=100),
) -> dict[str, object]:
    profile = profile_for_open_id(session, principal.open_id)
    if profile is None:
        raise HTTPException(404, "个人画像不存在。")
    layers = {**empty_profile_data(), **(profile.profile_data or {})}
    events = session.scalars(
        select(ProfileEvent)
        .where(ProfileEvent.member_profile_id == profile.id)
        .order_by(ProfileEvent.created_at.desc(), ProfileEvent.id.desc())
        .limit(limit)
    )
    return {
        "layers": layers,
        "events": [
            {
                "id": row.id,
                "type": row.event_type,
                "created_at": row.created_at,
                "topics": (row.payload or {}).get("topics", []),
                "query": (row.payload or {}).get("search_query"),
                "weight_delta": (row.payload or {}).get("weight_delta"),
            }
            for row in events
        ],
    }
