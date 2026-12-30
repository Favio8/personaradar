from datetime import timedelta

from celery import Celery
from celery.schedules import crontab

from app.core.config import Settings, get_settings

settings = get_settings()


def _build_beat_schedule(cfg: Settings) -> dict[str, dict[str, object]]:
    schedule: dict[str, dict[str, object]] = {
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
        "cleanup-stale-records": {
            "task": "research_radar.cleanup_stale_records",
            "schedule": crontab(hour=3, minute=55),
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
        if cfg.single_user_mode and cfg.scheduler_mode == "full"
        else timedelta(minutes=cfg.ingest_interval_minutes)
    )
    if cfg.ingest_enabled:
        schedule["dispatch-continuous-ingest"] = {
            "task": "research_radar.dispatch_continuous_ingest",
            "schedule": ingest_schedule,
        }
    if cfg.news_ingest_enabled:
        schedule["dispatch-news-ingest"] = {
            "task": "research_radar.dispatch_news_ingest",
            "schedule": ingest_schedule,
        }
    if cfg.lab_knowledge_enabled:
        schedule["reconcile-lab-knowledge"] = {
            "task": "research_radar.reconcile_lab_knowledge",
            "schedule": crontab(minute="*/2"),
        }
    if cfg.hot_ranking_enabled:
        schedule["snapshot-hot-hourly"] = {
            "task": "research_radar.snapshot_hot_hourly",
            "schedule": crontab(minute=0),
        }
        schedule["refresh-hot-rankings"] = {
            "task": "research_radar.refresh_hot_rankings",
            "schedule": timedelta(minutes=cfg.hot_ranking_refresh_minutes),
        }
        schedule["record-hot-checkpoints"] = {
            "task": "research_radar.record_hot_checkpoints",
            "schedule": timedelta(minutes=15),
        }
        schedule["cleanup-hot-history"] = {
            "task": "research_radar.cleanup_hot_history",
            "schedule": crontab(hour=3, minute=30),
        }
        schedule["reconcile-hot-jobs"] = {
            "task": "research_radar.reconcile_hot_jobs",
            "schedule": crontab(minute="*/5"),
        }
        schedule["reconcile-hot-deliveries"] = {
            "task": "research_radar.reconcile_hot_deliveries",
            "schedule": crontab(minute="*/5"),
        }

    if cfg.directions_available:
        schedule["expire-direction-tasks"] = {
            "task": "research_radar.expire_direction_tasks",
            "schedule": crontab(),
        }
        schedule["cleanup-direction-files"] = {
            "task": "research_radar.cleanup_direction_files",
            "schedule": crontab(minute=15),
        }

    if cfg.lab_directions_enabled:
        schedule["cleanup-lab-materials"] = {
            "task": "research_radar.cleanup_lab_materials",
            "schedule": crontab(hour=3, minute=45),
        }
        schedule["expire-lab-materials"] = {
            "task": "research_radar.expire_lab_materials",
            "schedule": crontab(minute="*/10"),
        }

    if cfg.topic_knowledge_enabled:
        schedule["reconcile-topic-knowledge"] = {
            "task": "research_radar.reconcile_topic_knowledge",
            "schedule": timedelta(minutes=2),
        }

    if cfg.lab_recommendations_enabled:
        schedule["refresh-lab-profiles"] = {
            "task": "research_radar.refresh_lab_profiles",
            "schedule": timedelta(minutes=2),
        }

    if cfg.member_follows_enabled:
        schedule["check-web-sources"] = {
            "task": "research_radar.check_web_sources",
            "schedule": timedelta(minutes=cfg.member_follow_web_interval_minutes),
        }
    if cfg.paper_discovery_enabled:
        schedule["dispatch-paper-catalog"] = {
            "task": "research_radar.dispatch_paper_catalog",
            "schedule": crontab(hour=3, minute=15),
        }
    if cfg.paper_review_enabled:
        schedule["reconcile-paper-reviews"] = {
            "task": "research_radar.reconcile_paper_reviews",
            "schedule": timedelta(minutes=2),
        }
    if cfg.scheduler_mode == "news_hot_only":
        allowed_tasks = {
            "research_radar.dispatch_news_ingest",
            "research_radar.check_web_sources",
            "research_radar.snapshot_hot_hourly",
            "research_radar.refresh_hot_rankings",
            "research_radar.record_hot_checkpoints",
            "research_radar.cleanup_hot_history",
            "research_radar.reconcile_hot_jobs",
        }
        schedule = {
            key: entry for key, entry in schedule.items() if entry["task"] in allowed_tasks
        }

    if cfg.support_tickets_enabled:
        schedule["reconcile-support-notifications"] = {
            "task": "research_radar.reconcile_support_notifications",
            "schedule": crontab(),
        }
        schedule["cleanup-support-uploads"] = {
            "task": "research_radar.cleanup_support_uploads",
            "schedule": crontab(minute=17),
        }

    if cfg.member_search_available or cfg.material_candidates_enabled:
        schedule["reconcile-research-updates"] = {
            "task": "research_radar.reconcile_research_updates",
            "schedule": crontab(minute="*/2"),
        }

    if cfg.desktop_managed:
        # Keep personal task recovery and profile ageing alive while the tray is running.
        # Group digests and unrelated ingest schedules belong to the server deployment.
        desktop_allowed = {
            "reconcile-stuck-jobs",
            "daily-profile-decay",
            "cleanup-stale-records",
            "expire-direction-tasks",
            "cleanup-direction-files",
            "reconcile-research-updates",
            "reconcile-topic-research",
        }
        if cfg.fallback_configured:
            desktop_allowed.add("recover-primary-model")
        schedule = {
            name: entry for name, entry in schedule.items() if name in desktop_allowed
        }
        if cfg.single_user_mode:
            schedule["run-scheduled-workspace-scan"] = {
                "task": "research_radar.run_scheduled_workspace_scan",
                "schedule": crontab(),
                "options": {"expires": 55},
            }
            schedule["run-desktop-news"] = {
                "task": "research_radar.run_desktop_news",
                "schedule": crontab(),
                "options": {"expires": 55},
            }
    return schedule


_beat_schedule = _build_beat_schedule(settings)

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
    broker_transport_options={"visibility_timeout": 7200},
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
        "research_radar.generate_direction": {
            "queue": "desktop_maintenance" if settings.desktop_managed else "llm",
        },
        "research_radar.resolve_direction_paper": {
            "queue": "desktop_maintenance" if settings.desktop_managed else "core",
        },
        "research_radar.process_feedback": {
            "queue": "desktop_maintenance" if settings.desktop_managed else "core",
        },
        "research_radar.record_search": {
            "queue": "desktop_maintenance" if settings.desktop_managed else "core",
        },
        "research_radar.reconcile_stuck_jobs": {
            "queue": "desktop_maintenance" if settings.desktop_managed else "core",
        },
        "research_radar.reconcile_research_updates": {
            "queue": "desktop_maintenance" if settings.desktop_managed else "core",
        },
        "research_radar.reconcile_topics": {
            "queue": "desktop_maintenance" if settings.desktop_managed else "core",
        },
        "research_radar.recover_primary_model": {
            "queue": "desktop_maintenance" if settings.desktop_managed else "core",
        },
        "research_radar.expire_direction_tasks": {
            "queue": "desktop_maintenance" if settings.desktop_managed else "core",
        },
        "research_radar.cleanup_direction_files": {
            "queue": "desktop_maintenance" if settings.desktop_managed else "core",
        },
        "research_radar.daily_profile_decay": {
            "queue": "desktop_maintenance" if settings.desktop_managed else "core",
        },
        "research_radar.cleanup_stale_records": {
            "queue": "desktop_maintenance" if settings.desktop_managed else "core",
        },
        "research_radar.run_paper_abstract_translation": {
            "queue": "desktop_interactive" if settings.desktop_managed else "llm",
        },
        "research_radar.run_zotero_export": {
            "queue": "desktop_interactive" if settings.desktop_managed else "core",
        },
        "research_radar.run_desktop_news": {
            "queue": "desktop_news" if settings.desktop_managed else "core",
        },
        "research_radar.run_subscription_news_summary": {
            "queue": "desktop_interactive" if settings.desktop_managed else "llm",
        },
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
