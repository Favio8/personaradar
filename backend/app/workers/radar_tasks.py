from datetime import UTC, datetime

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.services.abstract_translation import ABSTRACT_RUN_TIMEOUT
from app.services.radar_scan import SCAN_TIMEOUT
from app.workers.celery_app import celery_app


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


@celery_app.task(
    name="research_radar.run_subscription_news_summary", soft_time_limit=150, time_limit=180,
)
def run_subscription_news_summary(job_id: str, attempt: str) -> None:
    from sqlalchemy import select

    from app.db.models import JobRun, JobStatus, NewsItem
    from app.services.desktop_reading import fetch_news_article_text, summary_key
    from app.services.jobs import mark_job_completed, mark_job_failed, mark_job_running
    from app.services.llm_service import LlmService

    with SessionLocal() as session:
        job = session.scalar(select(JobRun).where(JobRun.id == job_id).with_for_update())
        if not job or job.status != JobStatus.PENDING or job.parameters.get("attempt") != attempt:
            return
        item = session.get(NewsItem, job.parameters.get("item_id"))
        if not item or summary_key(item) != job.dedupe_key:
            mark_job_failed(job, "资讯内容已更新")
            session.commit()
            return
        title = item.title
        rss_summary = (item.summary or "").strip()
        article_url = item.original_url or item.url
        mark_job_running(job)
        session.commit()
        try:
            settings = get_settings()
            article_text: str | None = None
            if article_url:
                try:
                    article_text = fetch_news_article_text(article_url, settings.news_user_agent)
                except Exception:
                    article_text = None
            if article_text and len(article_text) >= max(360, len(rss_summary) + 120):
                content, scope = article_text, "full_article"
            elif rss_summary:
                content, scope = rss_summary, "rss_excerpt"
            elif article_text:
                content, scope = article_text, "full_article"
            else:
                raise ValueError("No readable news content")
            summary = LlmService(settings).summarize_subscription_news(
                title, content, full_article=(scope == "full_article")
            )
            session.expire_all()
            locked = session.scalar(
                select(NewsItem).where(NewsItem.id == item.id).with_for_update()
            )
            locked_job = session.scalar(select(JobRun).where(JobRun.id == job_id).with_for_update())
            if locked is None or locked_job is None or summary_key(locked) != locked_job.dedupe_key:
                raise ValueError("News source changed")
            if locked_job.parameters.get("attempt") == attempt:
                locked.raw = {
                    **(locked.raw or {}),
                    "desktop_summary": summary,
                    "desktop_summary_scope": scope,
                    "desktop_summary_version": 2,
                }
                mark_job_completed(locked_job, {"scope": scope})
                session.commit()
        except Exception:
            session.rollback()
            locked_job = session.scalar(select(JobRun).where(JobRun.id == job_id).with_for_update())
            if locked_job and locked_job.parameters.get("attempt") == attempt:
                mark_job_failed(locked_job, "AI 摘要暂未完成，仍可阅读来源摘要")
                session.commit()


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
