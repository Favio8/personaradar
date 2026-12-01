import pytest

from app.core.config import Settings


def test_settings_have_local_development_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    # _env_file=None disables dotenv, while shell/CI environment variables still apply.
    for field in Settings.model_fields:
        monkeypatch.delenv(field.upper(), raising=False)
    settings = Settings(_env_file=None)

    assert settings.app_name == "Research Radar API"
    assert settings.app_env == "development"
    assert settings.database_url.startswith("postgresql+psycopg://")
    assert settings.redis_url == "redis://localhost:6379/0"
    assert settings.daily_max_papers_per_member == 3
    assert settings.daily_card_max_items == 8
    assert settings.personalized_digest_mode == "enabled"
    assert settings.ingest_enabled is True
    assert settings.news_ingest_enabled is True
    assert settings.news_threshold == 60
    assert settings.news_max_items == 8
    assert settings.realtime_push_threshold == 80
    assert settings.realtime_max_per_member_per_day == 2
    assert settings.discovery_screen_papers_per_batch == 8
    assert settings.openai_max_retries == 0
    assert settings.topic_search_mode == "tencent"
    assert settings.topic_tencent_max_searches == 8
