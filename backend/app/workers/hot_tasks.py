"""Recoverable local projections and independently receipted hot deliveries."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select

from app.core.config import get_settings
from app.core.redis import get_redis
from app.db.models import HotDelivery, HotRankingSnapshot, JobRun
from app.db.session import SessionLocal
from app.services.hot_projection import (
    build_hot_ranking,
    cleanup_history,
    prepare_observations,
    record_checkpoints,
    snapshot_hourly,
    visible_hot_scope,
)
from app.workers.celery_app import celery_app


@celery_app.task(name="research_radar.prepare_hot_observations")
def prepare_hot_observations() -> int:
    settings = get_settings()
    if not settings.hot_ranking_enabled:
        return 0
    redis = get_redis()
    lock = redis.lock("hot:prepare", timeout=600, blocking_timeout=0)
    if not lock.acquire(blocking=False):
        return 0
    try:
        with SessionLocal() as session:
            count = prepare_observations(session, settings, cache=redis)
            session.commit()
        if count >= settings.hot_ranking_batch_size:
            prepare_hot_observations.apply_async(countdown=1)
        refresh_hot_rankings.delay()
        return count
    finally:
        if lock.owned():
            lock.release()


@celery_app.task(name="research_radar.build_hot_scope")
def build_hot_scope(job_id: str) -> str:
    with SessionLocal() as session:
        job = session.scalar(select(JobRun).where(JobRun.id == job_id).with_for_update())
        if job is None or job.status != "pending":
            return job_id
        job.status, job.started_at = "running", datetime.now(UTC)
        params: dict[str, Any] = dict(job.parameters)
        session.commit()
        try:
            settings = get_settings()
            if not settings.hot_ranking_enabled:
                raise ValueError("hot_disabled")
            snapshot = build_hot_ranking(
                session,
                [int(i) for i in params["feed_ids"]],
                settings,
                category=str(params.get("category") or "all"),
                query=str(params.get("q") or ""),
            )
            job.result, job.status, job.progress = {"snapshot_id": snapshot.id}, "completed", 100
            job.finished_at = datetime.now(UTC)
            session.commit()
        except Exception as exc:
            session.rollback()
            job = session.get(JobRun, job_id)
            if job is not None:
                job.status, job.error, job.finished_at = (
                    "failed",
                    type(exc).__name__,
                    datetime.now(UTC),
                )
                session.commit()
    return job_id


@celery_app.task(name="research_radar.refresh_hot_rankings")
def refresh_hot_rankings() -> int:
    settings = get_settings()
    if not settings.hot_ranking_enabled:
        return 0
    count = 0
    with SessionLocal() as session:
        official = visible_hot_scope(session)
        scopes: dict[str, dict[str, Any]] = {
            "official": {"feed_ids": official, "category": "all", "q": ""}
        }
        for snapshot in session.scalars(
            select(HotRankingSnapshot)
            .where(
                HotRankingSnapshot.computed_at > datetime.now(UTC) - timedelta(days=1),
            )
            .order_by(HotRankingSnapshot.computed_at)
        ):
            scopes[snapshot.scope_hash] = {"feed_ids": snapshot.feed_ids, **snapshot.filter}
        for params in scopes.values():
            build_hot_ranking(
                session,
                params["feed_ids"],
                settings,
                category=str(params.get("category") or "all"),
                query=str(params.get("q") or ""),
            )
            session.commit()
            count += 1
    return count


@celery_app.task(name="research_radar.record_hot_checkpoints")
def record_hot_checkpoints() -> int:
    if not get_settings().hot_ranking_enabled:
        return 0
    with SessionLocal() as session:
        count = record_checkpoints(session, get_settings(), datetime.now(UTC))
        session.commit()
        return count


@celery_app.task(name="research_radar.snapshot_hot_hourly")
def snapshot_hot_hourly() -> int:
    settings = get_settings()
    if not settings.hot_ranking_enabled:
        return 0
    with SessionLocal() as session:
        now = datetime.now(UTC)
        scopes = {
            s.scope_hash: s
            for s in session.scalars(
                select(HotRankingSnapshot)
                .where(
                    HotRankingSnapshot.computed_at > now - timedelta(days=1),
                )
                .order_by(HotRankingSnapshot.computed_at)
            )
        }
        count = snapshot_hourly(session, visible_hot_scope(session), settings, now=now)
        for snapshot in scopes.values():
            count += snapshot_hourly(
                session,
                snapshot.feed_ids,
                settings,
                now=now,
                category=str(snapshot.filter.get("category") or "all"),
                query=str(snapshot.filter.get("q") or ""),
            )
            session.commit()
        session.commit()
        return count


@celery_app.task(name="research_radar.send_hot_delivery")
def send_hot_delivery(delivery_id: str) -> str:
    from app.services.hot_deliveries import deliver_hot_card

    with SessionLocal() as session:
        return deliver_hot_card(session, delivery_id, get_settings())


@celery_app.task(name="research_radar.reconcile_hot_jobs")
def reconcile_hot_jobs() -> int:
    now = datetime.now(UTC)
    count = 0
    with SessionLocal() as session:
        for job in session.scalars(
            select(JobRun)
            .where(
                JobRun.kind == "hot_scope",
                JobRun.status.in_(["pending", "running"]),
                JobRun.created_at < now - timedelta(minutes=10),
            )
            .with_for_update(skip_locked=True)
        ):
            job.status, job.error, job.finished_at = "failed", "投影任务超时，请刷新重算", now
            count += 1
        session.commit()
    if get_settings().hot_ranking_enabled:
        prepare_hot_observations.delay()
    return count


@celery_app.task(name="research_radar.reconcile_hot_deliveries")
def reconcile_hot_deliveries() -> int:
    if get_settings().scheduler_mode == "news_hot_only":
        return 0
    now = datetime.now(UTC)
    count = 0
    with SessionLocal() as session:
        rows = session.scalars(
            select(HotDelivery)
            .where(
                HotDelivery.status == "sending",
                HotDelivery.updated_at < now - timedelta(minutes=3),
            )
            .with_for_update(skip_locked=True)
        )
        for row in rows:
            row.status, row.error = "unknown", "发送进程中断，需核验飞书收据；不会自动重发"
            count += 1
        due = list(
            session.scalars(
                select(HotDelivery.id).where(
                    or_(
                        HotDelivery.status == "queued",
                        (HotDelivery.status == "deferred") & (HotDelivery.next_attempt_at <= now),
                    ),
                )
            )
        )
        session.commit()
    for delivery_id in due:
        send_hot_delivery.delay(delivery_id)
    return count + len(due)


@celery_app.task(name="research_radar.cleanup_hot_history")
def cleanup_hot_history() -> int:
    with SessionLocal() as session:
        count = cleanup_history(session, datetime.now(UTC))
        session.commit()
        return count
