"""Authenticated hot projections and preview-confirm-send endpoints."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.security import AdminPrincipal, MemberPrincipal, require_admin, require_member
from app.core.config import get_settings
from app.core.redis import get_redis
from app.db.models import HotDelivery, HotRankingSnapshot, JobRun
from app.db.session import get_db
from app.schemas.hot import HotCategory, HotDeliverRequest, HotPreviewRequest
from app.services.hot_deliveries import create_hot_deliveries, preview_hot_delivery
from app.services.hot_projection import (
    hydrate_snapshot,
    input_version,
    load_hot_event,
    visible_hot_scope,
)
from app.services.hot_rankings import RULE_VERSION, _aware, rule_fingerprint, scope_hash
from app.services.paid_search import read_paid_search_budget
from app.services.topics import Principal, actor_key, target_options

Db = Annotated[Session, Depends(get_db)]


def build_budget_router() -> APIRouter:
    router = APIRouter(tags=["paid-search"])

    @router.get("/api/admin/paid-search-budget")
    def budget(
        _principal: Annotated[AdminPrincipal, Depends(require_admin)], session: Db
    ) -> dict[str, object]:
        return read_paid_search_budget(session, get_settings())

    return router


def request_projection(
    session: Session,
    principal: Principal,
    feeds: list[int],
    category: str,
    query: str,
    *,
    force: bool = False,
) -> dict[str, Any]:
    from app.workers.hot_tasks import build_hot_scope

    get_settings()
    now = datetime.now(UTC)
    scope = scope_hash(feeds, category, query)
    owner = actor_key(principal)
    try:
        get_redis().ping()
    except Exception:
        raise HTTPException(503, "计算服务暂不可用", headers={"Retry-After": "15"}) from None
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(72919043)"))
    running = list(
        session.scalars(
            select(JobRun).where(
                JobRun.kind == "hot_scope",
                JobRun.status.in_(["pending", "running"]),
            )
        )
    )
    same = next((job for job in running if job.parameters.get("scope_hash") == scope), None)
    if same:
        return {"status": "preparing", "job_id": same.id, "poll_after_seconds": 3}
    if sum(job.parameters.get("owner_key") == owner for job in running) >= 2:
        raise HTTPException(429, "已有两个热点投影正在计算", headers={"Retry-After": "15"})
    job = JobRun(
        kind="hot_scope",
        status="pending",
        parameters={
            "owner_key": owner,
            "scope_hash": scope,
            "feed_ids": feeds,
            "category": category,
            "q": query,
        },
    )
    session.add(job)
    session.commit()
    try:
        build_hot_scope.delay(job.id)
    except Exception:
        job.status, job.error, job.finished_at = "failed", "任务队列暂不可用", now
        session.commit()
        raise HTTPException(503, "任务队列暂不可用", headers={"Retry-After": "15"}) from None
    return {"status": "preparing", "job_id": job.id, "poll_after_seconds": 3}


def delivery_data(row: HotDelivery) -> dict[str, Any]:
    return {
        key: getattr(row, key)
        for key in (
            "id",
            "status",
            "target_type",
            "target_id",
            "event_ids",
            "attempts",
            "next_attempt_at",
            "message_id",
            "error",
            "created_at",
            "updated_at",
        )
    }


def build_router(*, member: bool) -> APIRouter:
    router = APIRouter(prefix=f"/api/{'member' if member else 'admin'}/hot", tags=["hot"])
    PrincipalDep = Annotated[
        AdminPrincipal | MemberPrincipal, Depends(require_member if member else require_admin)
    ]  # noqa: N806

    @router.get("")
    def listing(
        response: Response,
        principal: PrincipalDep,
        session: Db,
        category: HotCategory = "all",
        q: str = Query("", max_length=200),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "private, no-store"
        settings = get_settings()
        if not settings.hot_ranking_enabled:
            return {
                "entries": [],
                "empty_reason": "热点榜已停用",
                "rule_version": RULE_VERSION,
                "stale": True,
            }
        feeds = visible_hot_scope(
            session, principal.open_id if isinstance(principal, MemberPrincipal) else None
        )
        if member and not feeds:
            return {
                "entries": [],
                "empty_reason": "请先在我的画像中配置资讯订阅",
                "scope_label": "我的订阅热点",
            }
        try:
            scope = scope_hash(feeds, category, q.strip())
            version = input_version(session, feeds, settings)
            snapshot = session.scalar(
                select(HotRankingSnapshot)
                .where(
                    HotRankingSnapshot.scope_hash == scope,
                    HotRankingSnapshot.input_version == version,
                    HotRankingSnapshot.rule_fingerprint
                    == rule_fingerprint(settings.hot_publisher_aliases),
                    HotRankingSnapshot.status != "invalidated",
                )
                .order_by(HotRankingSnapshot.computed_at.desc())
                .limit(1)
            )
            now = datetime.now(UTC)
            if snapshot is None or now - _aware(snapshot.computed_at) > timedelta(
                seconds=settings.hot_ranking_cache_seconds
            ):
                try:
                    pending = request_projection(session, principal, feeds, category, q.strip())
                except HTTPException as exc:
                    if snapshot is None or exc.status_code != 503:
                        raise
                    data = hydrate_snapshot(session, snapshot, settings, now)
                    data["warning"] = "计算服务暂不可用，显示已有授权快照"
                    return data
                response.status_code = 202
                return pending
            data = hydrate_snapshot(session, snapshot, settings, now)
            data["scope_label"] = "我的订阅热点" if member else "官方资讯源"
            return data
        except SQLAlchemyError:
            session.rollback()
            raise HTTPException(503, "热点数据库暂不可用", headers={"Retry-After": "15"}) from None

    @router.get("/events/{event_id}")
    def event_detail(
        event_id: str, response: Response, principal: PrincipalDep, session: Db
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "private, no-store"
        feeds = visible_hot_scope(
            session, principal.open_id if isinstance(principal, MemberPrincipal) else None
        )
        if not get_settings().hot_ranking_enabled:
            raise HTTPException(409, "热点榜已停用")
        data = load_hot_event(session, event_id, feeds, get_settings())
        if data is None:
            raise HTTPException(404, "当前范围内看不到这个事件")
        return data

    @router.get("/targets")
    def targets(principal: PrincipalDep, session: Db) -> dict[str, Any]:
        if isinstance(principal, MemberPrincipal):
            return {"chats": [], "users": [{"id": principal.open_id, "name": "我自己"}]}
        return target_options(session)

    @router.post("/recompute", status_code=202)
    def recompute(principal: PrincipalDep, session: Db) -> dict[str, Any]:
        if member:
            raise HTTPException(403, "成员不能重算热点榜")
        if not get_settings().hot_ranking_enabled:
            raise HTTPException(409, "热点榜已停用")
        return request_projection(
            session, principal, visible_hot_scope(session), "all", "", force=True
        )

    @router.get("/jobs/{job_id}")
    def job_status(job_id: str, principal: PrincipalDep, session: Db) -> dict[str, Any]:
        job = session.get(JobRun, job_id)
        feeds = visible_hot_scope(
            session, principal.open_id if isinstance(principal, MemberPrincipal) else None
        )
        if (
            job is None
            or job.kind != "hot_scope"
            or not isinstance(job.parameters.get("feed_ids"), list)
            or set(cast(list[int], job.parameters["feed_ids"])) != set(feeds)
        ):
            raise HTTPException(404, "任务不存在")
        return {"job_id": job.id, "status": job.status, "error": job.error, "result": job.result}

    @router.post("/preview")
    def preview(payload: HotPreviewRequest, principal: PrincipalDep, session: Db) -> dict[str, Any]:
        return preview_hot_delivery(
            session,
            principal,
            snapshot_id=payload.snapshot_id,
            event_ids=payload.event_ids,
            targets=payload.targets,
            settings=get_settings(),
        )

    @router.post("/deliveries", status_code=202)
    def deliver(payload: HotDeliverRequest, principal: PrincipalDep, session: Db) -> dict[str, Any]:
        from app.workers.hot_tasks import send_hot_delivery

        rows = create_hot_deliveries(
            session,
            owner_key=actor_key(principal),
            client_request_id=payload.client_request_id,
            preview_token=payload.preview_token,
            settings=get_settings(),
        )
        session.commit()
        for row in rows:
            if row.status == "queued":
                try:
                    send_hot_delivery.delay(row.id)
                except Exception:
                    row.error = "队列暂不可用，巡检会恢复投递"
        session.commit()
        return {"deliveries": [delivery_data(row) for row in rows]}

    @router.get("/deliveries")
    def receipts(
        ids: Annotated[list[UUID], Query(min_length=1, max_length=10)],
        response: Response,
        principal: PrincipalDep,
        session: Db,
    ) -> dict[str, Any]:
        """Read one preview's receipts in request order without blocking the sender."""
        response.headers["Cache-Control"] = "private, no-store"
        ordered = list(dict.fromkeys(str(value) for value in ids))
        rows = session.scalars(
            select(HotDelivery).where(
                HotDelivery.owner_key == actor_key(principal), HotDelivery.id.in_(ordered)
            )
        )
        by_id = {row.id: row for row in rows}
        if len(by_id) != len(ordered):
            raise HTTPException(404, "发送记录不存在")
        return {"deliveries": [delivery_data(by_id[key]) for key in ordered]}

    def get_delivery(
        session: Session, principal: Principal, delivery_id: str, *, lock: bool = False
    ) -> HotDelivery:
        query = select(HotDelivery).where(
            HotDelivery.id == delivery_id, HotDelivery.owner_key == actor_key(principal)
        )
        row = session.scalar(query.with_for_update() if lock else query)
        if row is None:
            raise HTTPException(404, "发送记录不存在")
        return row

    @router.get("/deliveries/{delivery_id}")
    def receipt(
        delivery_id: str, response: Response, principal: PrincipalDep, session: Db
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "private, no-store"
        return delivery_data(get_delivery(session, principal, delivery_id))

    @router.post("/deliveries/{delivery_id}/retry", status_code=202)
    def retry(delivery_id: str, principal: PrincipalDep, session: Db) -> dict[str, Any]:
        from app.workers.hot_tasks import send_hot_delivery

        row = get_delivery(session, principal, delivery_id, lock=True)
        if row.status == "sent":
            return delivery_data(row)
        if row.status != "failed" or row.attempts >= 3:
            raise HTTPException(409, "只能重试明确失败且未超过三次的发送；未知结果须核验收据")
        row.status, row.error, row.next_attempt_at = "queued", None, None
        session.commit()
        send_hot_delivery.delay(row.id)
        return delivery_data(row)

    return router
