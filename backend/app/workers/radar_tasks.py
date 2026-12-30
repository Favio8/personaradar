import logging
import threading
import time
from contextlib import suppress
from datetime import UTC, datetime

from app.core.config import get_settings
from app.core.redis import get_redis
from app.db.session import SessionLocal
from app.services.abstract_translation import ABSTRACT_RUN_TIMEOUT
from app.services.radar_scan import SCAN_TIMEOUT
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)
NEWS_SUMMARY_BUDGET_SECONDS = 85.0
_NEWS_SUMMARY_CANCEL_PREFIX = "research-radar:news-summary-cancel:"


def signal_news_summary_cancel(job_id: str, attempt: str) -> None:
    """Publish a Redis cancel flag so in-flight semaphore waits abort promptly."""
    with suppress(Exception):
        get_redis().set(f"{_NEWS_SUMMARY_CANCEL_PREFIX}{job_id}:{attempt}", "1", ex=300)


def _news_summary_cancel_signalled(job_id: str, attempt: str) -> bool:
    try:
        return bool(get_redis().exists(f"{_NEWS_SUMMARY_CANCEL_PREFIX}{job_id}:{attempt}"))
    except Exception:  # noqa: BLE001
        return False


@celery_app.task(
    name="research_radar.run_workspace_scan",
    soft_time_limit=SCAN_TIMEOUT - 60,
    time_limit=SCAN_TIMEOUT,
)
def run_workspace_scan(scan_id: str) -> None:
    from app.services.radar_scan import execute_scan

    with SessionLocal() as session:
        execute_scan(session, get_settings(), scan_id)


@celery_app.task(
    name="research_radar.run_scheduled_workspace_scan",
    soft_time_limit=SCAN_TIMEOUT - 60,
    time_limit=SCAN_TIMEOUT,
)
def run_scheduled_workspace_scan() -> None:
    from app.services.daily_scan import claim_due_scan
    from app.services.radar_scan import execute_scan

    settings = get_settings()
    with SessionLocal() as session:
        if job_id := claim_due_scan(session, settings, datetime.now(UTC)):
            execute_scan(session, settings, job_id)


@celery_app.task(name="research_radar.run_desktop_news", soft_time_limit=720, time_limit=780)
def run_desktop_news(force: bool = False) -> None:
    from app.services.desktop_news import refresh_news

    with SessionLocal() as session:
        refresh_news(session, get_settings(), force=force)


def _news_summary_error_message(exc: Exception) -> str:
    from app.services.jobs import JobCancelledError, ScanTimeoutError
    from app.services.llm_concurrency import SemaphoreAcquireTimeout
    from app.services.llm_service import LlmConfigurationError, LlmUnavailableError

    if isinstance(exc, JobCancelledError):
        return "已取消本次 AI 全文速览。"
    if isinstance(exc, LlmConfigurationError):
        return f"模型配置未就绪：{exc}"
    if isinstance(exc, SemaphoreAcquireTimeout):
        return "本地模型当前正忙（可能有扫描任务在运行），请稍后重试。"
    if isinstance(exc, ScanTimeoutError):
        return "AI 全文速览生成超时，请稍后重试或直接阅读来源摘录。"
    if isinstance(exc, LlmUnavailableError):
        detail = str(exc).strip()
        if "超时" in detail or "timeout" in detail.lower():
            return "本地模型响应超时，可能正在加载模型或原文较长，请稍后重试。"
        return f"本地模型暂不可用：{detail}" if detail else "本地模型暂不可用，请检查模型服务状态。"
    if isinstance(exc, ValueError) and "No readable news content" in str(exc):
        return "原文页面限制抓取且订阅源未提供摘录，建议点击「打开原文」直接阅读。"
    if isinstance(exc, ValueError) and "Chinese summary" in str(exc):
        return "模型未能输出合格的中文速览，可点击重试。"
    return "AI 摘要暂未完成，仍可阅读来源摘要。"


@celery_app.task(
    name="research_radar.run_subscription_news_summary", soft_time_limit=180, time_limit=210,
)
def run_subscription_news_summary(job_id: str, attempt: str) -> None:
    from sqlalchemy import select

    from app.db.models import JobRun, JobStatus, NewsItem
    from app.services.desktop_reading import fetch_news_article_text, summary_key
    from app.services.jobs import (
        JobCancelledError,
        mark_job_cancelled,
        mark_job_completed,
        mark_job_failed,
        mark_job_running,
    )
    from app.services.llm_service import LlmService

    with SessionLocal() as session:
        job = session.scalar(select(JobRun).where(JobRun.id == job_id).with_for_update())
        if not job or job.status != JobStatus.PENDING or job.parameters.get("attempt") != attempt:
            return
        item = session.get(NewsItem, job.parameters.get("item_id"))
        if not item or summary_key(item) != job.dedupe_key:
            mark_job_failed(job, "资讯内容已更新，请重新生成。")
            session.commit()
            return
        item_id = int(item.id)
        title = item.title
        rss_summary = (item.summary or "").strip()
        article_url = item.original_url or item.url
        mark_job_running(job)
        job.result = {"stage": "fetching"}
        session.commit()

        cancel_event = threading.Event()
        stop_watcher = threading.Event()

        def _watch_cancel() -> None:
            while not stop_watcher.wait(0.4):
                if _news_summary_cancel_signalled(job_id, attempt):
                    cancel_event.set()
                    return

        watcher = threading.Thread(target=_watch_cancel, daemon=True)
        watcher.start()

        def _check_not_cancelled() -> None:
            if cancel_event.is_set() or _news_summary_cancel_signalled(job_id, attempt):
                cancel_event.set()
                raise JobCancelledError("News summary cancelled or superseded")
            session.expire_all()
            current = session.get(JobRun, job_id)
            if (
                current is None
                or current.status == JobStatus.CANCELLED
                or current.parameters.get("attempt") != attempt
            ):
                cancel_event.set()
                raise JobCancelledError("News summary cancelled or superseded")

        try:
            settings = get_settings()
            article_text: str | None = None
            fetch_fallback_reason: str | None = None
            if article_url:
                try:
                    article_text = fetch_news_article_text(article_url, settings.news_user_agent)
                    if article_text is None:
                        fetch_fallback_reason = "原文页未提取出有效正文（可能受反爬或登录限制）"
                except Exception as fetch_exc:
                    logger.info(
                        "News article fetch fallback item_id=%s url=%s: %s",
                        item_id,
                        article_url,
                        fetch_exc,
                    )
                    article_text = None
                    fetch_fallback_reason = "原文链接抓取超时或受限"
            _check_not_cancelled()
            if article_text and len(article_text) >= max(360, len(rss_summary) + 120):
                content, scope = article_text, "full_article"
            elif rss_summary:
                content, scope = rss_summary, "rss_excerpt"
            elif article_text:
                content, scope = article_text, "full_article"
            else:
                raise ValueError("No readable news content")

            stage_job = session.scalar(
                select(JobRun)
                .where(JobRun.id == job_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if (
                stage_job is None
                or stage_job.status != JobStatus.RUNNING
                or stage_job.parameters.get("attempt") != attempt
            ):
                raise JobCancelledError("News summary cancelled or superseded")
            stage_job.result = {
                **(stage_job.result or {}),
                "stage": "generating",
                "scope": scope,
                **(
                    {"fetch_fallback_reason": fetch_fallback_reason}
                    if fetch_fallback_reason and scope != "full_article"
                    else {}
                ),
            }
            session.commit()

            llm = LlmService(
                settings,
                deadline_monotonic=time.monotonic() + NEWS_SUMMARY_BUDGET_SECONDS,
                priority="interactive",
                cancel_event=cancel_event,
                request_guard=_check_not_cancelled,
            )
            summary = llm.summarize_subscription_news(
                title, content, full_article=(scope == "full_article")
            )
            session.expire_all()
            locked = session.scalar(
                select(NewsItem)
                .where(NewsItem.id == item_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            locked_job = session.scalar(
                select(JobRun)
                .where(JobRun.id == job_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if locked is None or locked_job is None or summary_key(locked) != locked_job.dedupe_key:
                raise ValueError("News source changed")
            if locked_job.status != JobStatus.RUNNING:
                return
            if locked_job.parameters.get("attempt") == attempt:
                locked.raw = {
                    **(locked.raw or {}),
                    "desktop_summary": summary,
                    "desktop_summary_scope": scope,
                    "desktop_summary_version": 2,
                }
                mark_job_completed(
                    locked_job,
                    {
                        "stage": "completed",
                        "scope": scope,
                        **(
                            {"fetch_fallback_reason": fetch_fallback_reason}
                            if fetch_fallback_reason and scope != "full_article"
                            else {}
                        ),
                    },
                )
                session.commit()
        except JobCancelledError:
            session.rollback()
            locked_job = session.scalar(
                select(JobRun)
                .where(JobRun.id == job_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if (
                locked_job
                and locked_job.parameters.get("attempt") == attempt
                and locked_job.status in (JobStatus.PENDING, JobStatus.RUNNING)
            ):
                mark_job_cancelled(locked_job)
                session.commit()
        except Exception as exc:
            logger.warning(
                "Subscription news summary failed job_id=%s item_id=%s: %s",
                job_id,
                item_id,
                exc,
                exc_info=True,
            )
            session.rollback()
            locked_job = session.scalar(
                select(JobRun)
                .where(JobRun.id == job_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if (
                locked_job
                and locked_job.status == JobStatus.RUNNING
                and locked_job.parameters.get("attempt") == attempt
            ):
                mark_job_failed(locked_job, _news_summary_error_message(exc))
                session.commit()
        finally:
            stop_watcher.set()
            watcher.join(timeout=1.0)


@celery_app.task(
    name="research_radar.run_paper_abstract_translation",
    soft_time_limit=ABSTRACT_RUN_TIMEOUT - 30,
    time_limit=ABSTRACT_RUN_TIMEOUT,
)
def run_paper_abstract_translation(job_id: str, attempt: str) -> None:
    from app.services.abstract_translation import run_translation

    settings = get_settings()
    if settings.single_user_mode:
        with SessionLocal() as session:
            run_translation(session, settings, job_id, attempt)


@celery_app.task(
    name="research_radar.run_zotero_export",
    soft_time_limit=290,
    time_limit=330,
)
def run_zotero_export(export_id: str) -> None:
    from app.services.zotero_export import execute_zotero_export

    with SessionLocal() as session:
        execute_zotero_export(session, get_settings(), export_id)
