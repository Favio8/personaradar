from datetime import timedelta

from celery import Celery
from celery.schedules import crontab

from app.core.config import get_settings

settings = get_settings()

_beat_schedule: dict[str, dict[str, object]] = {
    "reconcile-topic-research": {
        "task": "research_radar.reconcile_topics",
        "schedule": crontab(minute="*/5"),
    },
    "dispatch-chat-schedules": {
        "task": "research_radar.dispatch_schedules",
        "schedule": crontab(),
    },
    "reconcile-stuck-jobs": {
        "task": "research_radar.reconcile_stuck_jobs",
        "schedule": crontab(minute="*/5"),
    },
    "daily-profile-decay": {
        "task": "research_radar.daily_profile_decay",
        "schedule": crontab(hour=3, minute=0),
    },
    "process-night-queue": {
        "task": "research_radar.process_night_queue",
        "schedule": crontab(),
    },
    "push-weekly-reports": {
        "task": "research_radar.push_weekly_reports",
        "schedule": crontab(hour=9, minute=0, day_of_week=1),
    },
    "recover-primary-model": {
        "task": "research_radar.recover_primary_model",
        "schedule": crontab(minute="*/5"),
    },
    "check-digest-alerts": {
        "task": "research_radar.check_digest_alerts",
        "schedule": crontab(minute="*/10"),
    },
}
# The dispatchers deduplicate by ingest window. Poll at the next minute on a
# fresh local workspace instead of waiting a full window before the first fetch.
ingest_schedule = (
    crontab()
    if settings.single_user_mode and settings.scheduler_mode == "full"
    else timedelta(minutes=settings.ingest_interval_minutes)
)
if settings.ingest_enabled:
    _beat_schedule["dispatch-continuous-ingest"] = {
        "task": "research_radar.dispatch_continuous_ingest",
        "schedule": ingest_schedule,
    }
if settings.news_ingest_enabled:
    _beat_schedule["dispatch-news-ingest"] = {
        "task": "research_radar.dispatch_news_ingest",
        "schedule": ingest_schedule,
    }
if settings.lab_knowledge_enabled:
    _beat_schedule["reconcile-lab-knowledge"] = {
        "task": "research_radar.reconcile_lab_knowledge",
        "schedule": crontab(minute="*/2"),
    }
if settings.hot_ranking_enabled:
    _beat_schedule["snapshot-hot-hourly"] = {
        "task": "research_radar.snapshot_hot_hourly",
        "schedule": crontab(minute=0),
    }
    _beat_schedule["refresh-hot-rankings"] = {
        "task": "research_radar.refresh_hot_rankings",
        "schedule": timedelta(minutes=settings.hot_ranking_refresh_minutes),
    }
    _beat_schedule["record-hot-checkpoints"] = {
        "task": "research_radar.record_hot_checkpoints",
        "schedule": timedelta(minutes=15),
    }
    _beat_schedule["cleanup-hot-history"] = {
        "task": "research_radar.cleanup_hot_history",
        "schedule": crontab(hour=3, minute=30),
    }
    _beat_schedule["reconcile-hot-jobs"] = {
        "task": "research_radar.reconcile_hot_jobs",
        "schedule": crontab(minute="*/5"),
    }
    _beat_schedule["reconcile-hot-deliveries"] = {
        "task": "research_radar.reconcile_hot_deliveries",
        "schedule": crontab(minute="*/5"),
    }

if settings.directions_available:
    _beat_schedule["expire-direction-tasks"] = {
        "task": "research_radar.expire_direction_tasks",
        "schedule": crontab(),
    }
    _beat_schedule["cleanup-direction-files"] = {
        "task": "research_radar.cleanup_direction_files",
        "schedule": crontab(minute=15),
    }

if settings.lab_directions_enabled:
    _beat_schedule["cleanup-lab-materials"] = {
        "task": "research_radar.cleanup_lab_materials",
        "schedule": crontab(hour=3, minute=45),
    }
    _beat_schedule["expire-lab-materials"] = {
        "task": "research_radar.expire_lab_materials",
        "schedule": crontab(minute="*/10"),
    }

if settings.topic_knowledge_enabled:
    _beat_schedule["reconcile-topic-knowledge"] = {
        "task": "research_radar.reconcile_topic_knowledge",
        "schedule": timedelta(minutes=2),
    }

if settings.lab_recommendations_enabled:
    _beat_schedule["refresh-lab-profiles"] = {
        "task": "research_radar.refresh_lab_profiles",
        "schedule": timedelta(minutes=2),
    }

if settings.member_follows_enabled:
    _beat_schedule["check-web-sources"] = {
        "task": "research_radar.check_web_sources",
        "schedule": timedelta(minutes=settings.member_follow_web_interval_minutes),
    }
if settings.paper_discovery_enabled:
    _beat_schedule["dispatch-paper-catalog"] = {
        "task": "research_radar.dispatch_paper_catalog",
        "schedule": crontab(hour=3, minute=15),
    }
if settings.paper_review_enabled:
    _beat_schedule["reconcile-paper-reviews"] = {
        "task": "research_radar.reconcile_paper_reviews",
        "schedule": timedelta(minutes=2),
    }
if settings.scheduler_mode == "news_hot_only":
    allowed_tasks = {
        "research_radar.dispatch_news_ingest",
        "research_radar.check_web_sources",
        "research_radar.snapshot_hot_hourly",
        "research_radar.refresh_hot_rankings",
        "research_radar.record_hot_checkpoints",
        "research_radar.cleanup_hot_history",
        "research_radar.reconcile_hot_jobs",
    }
    _beat_schedule = {
        key: entry for key, entry in _beat_schedule.items() if entry["task"] in allowed_tasks
    }

if settings.support_tickets_enabled:
    _beat_schedule["reconcile-support-notifications"] = {
        "task": "research_radar.reconcile_support_notifications",
        "schedule": crontab(),
    }
    _beat_schedule["cleanup-support-uploads"] = {
        "task": "research_radar.cleanup_support_uploads",
        "schedule": crontab(minute=17),
    }

if settings.member_search_available or settings.material_candidates_enabled:
    _beat_schedule["reconcile-research-updates"] = {
        "task": "research_radar.reconcile_research_updates",
        "schedule": crontab(minute="*/2"),
    }

if settings.desktop_managed:
    # Keep personal task recovery and profile ageing alive while the tray is running.
    # Group digests and unrelated ingest schedules belong to the server deployment.
    _beat_schedule = {
        name: entry
        for name, entry in _beat_schedule.items()
        if name
        in {
            "reconcile-stuck-jobs",
            "daily-profile-decay",
            "expire-direction-tasks",
            "cleanup-direction-files",
            "reconcile-research-updates",
            "reconcile-topic-research",
        }
    }
    if settings.single_user_mode:
        _beat_schedule["run-scheduled-workspace-scan"] = {
            "task": "research_radar.run_scheduled_workspace_scan",
            "schedule": crontab(),
            "options": {"expires": 55},
        }
        _beat_schedule["run-desktop-news"] = {
            "task": "research_radar.run_desktop_news",
            "schedule": crontab(),
            "options": {"expires": 55},
        }

celery_app = Celery(
    "research_radar",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=[
        "app.workers.tasks",
        "app.workers.topic_tasks",
        "app.workers.hot_tasks",
        "app.workers.direction_tasks",
        "app.workers.lab_direction_tasks",
        "app.workers.knowledge_tasks",
        "app.workers.paper_tasks",
        "app.workers.support_tasks",
        "app.workers.research_tasks",
        "app.workers.radar_tasks",
    ],
)
celery_app.conf.update(
    accept_content=["json"],
    broker_connection_retry_on_startup=True,
    enable_utc=True,
    result_expires=86400,
    task_acks_late=True,
    task_always_eager=settings.celery_task_always_eager,
    task_reject_on_worker_lost=True,
    task_serializer="json",
    result_serializer="json",
    task_soft_time_limit=300,
    task_time_limit=600,
    timezone=settings.schedule_timezone,
    worker_prefetch_multiplier=1,
    task_default_queue="core",
    task_routes={
        "research_radar.run_member_paper_search": {"queue": "topic_research"},
        "research_radar.run_material_candidate": {"queue": "topic_research"},
        "research_radar.run_material_analysis": {"queue": "llm"},
        "research_radar.run_paper_review": {"queue": "paper_review"},
        "research_radar.run_topic": {"queue": "llm"},
        "research_radar.analyze_personalized_paper": {"queue": "llm"},
        "research_radar.prepare_hot_observations": {"queue": "llm"},
        "research_radar.send_hot_delivery": {"queue": "llm"},
        "research_radar.generate_direction": {"queue": "llm"},
        "research_radar.run_paper_abstract_translation": {
            "queue": "desktop_interactive" if settings.desktop_managed else "llm",
        },
        "research_radar.run_zotero_export": {
            "queue": "desktop_interactive" if settings.desktop_managed else "core",
        },
        "research_radar.run_desktop_news": {"queue": "desktop_news"},
        "research_radar.run_subscription_news_summary": {"queue": "desktop_interactive"},
        "research_radar.enrich_lab_material": {"queue": "llm"},
        "research_radar.generate_lab_knowledge": {"queue": "llm"},
        "research_radar.rebuild_lab_profile": {"queue": "llm"},
        "research_radar.refresh_lab_profiles": {"queue": "llm"},
        "research_radar.build_topic_knowledge": {"queue": "knowledge"},
        "research_radar.fetch_topic_resource": {"queue": "knowledge"},
        "research_radar.*": {"queue": "core"},
    },
    beat_schedule=_beat_schedule,
)
