import importlib

from app.core.config import Settings
from app.services.hot_projection import collection_error_code, empty_ranking_reason
from app.services.hot_rankings import resolve_publisher


def test_news_hot_scheduler_is_allowlisted(monkeypatch):
    import app.core.config as config
    import app.workers.celery_app as module

    original = config.get_settings
    monkeypatch.setattr(
        config,
        "get_settings",
        lambda: Settings(
            _env_file=None,
            scheduler_mode="news_hot_only",
            news_ingest_enabled=True,
        ),
    )
    try:
        importlib.reload(module)
        tasks = {entry["task"] for entry in module.celery_app.conf.beat_schedule.values()}
        assert tasks == {
            "research_radar." + name
            for name in (
                "dispatch_news_ingest",
                "snapshot_hot_hourly",
                "refresh_hot_rankings",
                "record_hot_checkpoints",
                "cleanup_hot_history",
                "reconcile_hot_jobs",
            )
        }
    finally:
        monkeypatch.setattr(config, "get_settings", original)
        importlib.reload(module)


def test_empty_reasons_and_sanitized_errors():
    assert empty_ranking_reason({"pending_items": 1}, False)[0] == "processing"
    assert empty_ranking_reason({"lagging": 1}, True)[0] == "collection_incomplete"
    assert empty_ranking_reason({}, True)[0] == "filter_empty"
    assert empty_ranking_reason({}, False)[0] == "no_recent_reports"
    assert (
        empty_ranking_reason({"diagnostics": {"recent_reports": 3}}, False)[0]
        == "insufficient_publishers"
    )
    assert collection_error_code("403 secret URL and credentials") == "upstream_denied"
    assert collection_error_code("private details") == "collection_failed"


def test_website_and_social_account_publisher_alias():
    aliases = {"account:x:artificialanlys": "domain:artificialanalysis.ai"}
    assert resolve_publisher(
        "https://x.com/ArtificialAnlys/status/123", aliases
    ) == resolve_publisher("https://artificialanalysis.ai/news", aliases)
