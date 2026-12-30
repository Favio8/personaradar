import json
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Research Radar API"
    app_env: Literal["development", "test", "production"] = "development"
    single_user_mode: bool = True
    desktop_managed: bool = False
    workspace_settings_dir: Path = Path("data/workspace_settings")
    log_level: str = "INFO"
    admin_api_token: SecretStr = SecretStr("change-me")
    admin_username: str = "admin"
    admin_initial_password: SecretStr = SecretStr("research-radar-admin")
    admin_session_secret: SecretStr = SecretStr("")
    admin_session_hours: int = Field(default=8, ge=1, le=72)
    admin_cookie_secure: bool | None = None
    trusted_proxies: str = ""
    single_user_allowed_hosts: str = ""

    database_url: str = Field(
        default="postgresql+psycopg://research_radar:research_radar_dev@localhost:5432/research_radar"
    )
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/1"
    celery_result_backend: str = "redis://localhost:6379/2"
    celery_task_always_eager: bool = False

    feishu_app_id: str = ""
    feishu_domain: Literal["feishu", "lark"] = "feishu"
    feishu_notification_mode: Literal["off", "webhook", "app"] = "off"
    feishu_webhook_url: str = ""
    feishu_webhook_signing_secret: SecretStr = SecretStr("")
    feishu_recipient_open_id: str = ""
    feishu_app_secret: SecretStr = SecretStr("")

    zotero_mode: Literal["disabled", "local", "web"] = Field(
        default_factory=lambda data: "local" if data.get("single_user_mode") else "disabled"
    )
    zotero_local_base_url: str = "http://127.0.0.1:23119"
    zotero_api_key: SecretStr = SecretStr("")
    zotero_library_id: str = ""
    zotero_default_collection_key: str = ""
    zotero_auto_export_must_read: bool = False
    zotero_web_pdf_strategy: Literal["zotero_storage", "webdav", "linked_url", "skip"] = (
        "zotero_storage"
    )
    zotero_webdav_url: str = ""
    zotero_webdav_username: str = ""
    zotero_webdav_password: SecretStr = SecretStr("")

    llm_provider: Literal["openai", "ollama"] = "openai"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_timeout_seconds: float = Field(default=180, ge=5, le=1800)
    minicpm_text_model: str = "openbmb/minicpm5-2b:2b"
    minicpm_vision_model: str = "openbmb/minicpm-v4.7:1b"
    openai_api_key: SecretStr = SecretStr("")
    openai_base_url: str = ""
    openai_model: str = ""
    openai_timeout_seconds: float = 60.0
    openai_max_tokens: int = Field(default=4096, ge=256, le=32768)
    openai_max_retries: int = Field(default=0, ge=0, le=4)
    llm_disable_thinking: bool = False
    llm_json_mode: bool = True
    # LLM endpoint concurrency cap shared across all Celery worker processes.
    llm_endpoint_max_concurrency: int = Field(default=6, ge=1, le=32)
    llm_semaphore_acquire_timeout: float = Field(default=30.0, ge=1, le=120)
    llm_semaphore_holder_ttl: int = Field(default=120, ge=10, le=600)
    # LLM fallback — optional secondary endpoint for model degradation.
    fallback_openai_api_key: SecretStr = SecretStr("")
    fallback_openai_base_url: str = ""
    fallback_openai_model: str = ""
    fallback_llm_endpoint_max_concurrency: int = Field(default=6, ge=1, le=32)
    fallback_llm_timeout_seconds: float = Field(default=120.0, ge=1, le=600)
    fallback_llm_max_tokens: int = Field(default=4096, ge=256, le=32768)
    fallback_threshold: int = Field(default=4, ge=1, le=20)
    fallback_recovery_minutes: int = Field(default=5, ge=1, le=60)

    # Digest alerting thresholds and notification target.
    alert_feishu_chat_id: str = ""
    alert_coverage_threshold: float = Field(default=50.0, ge=0, le=100)
    alert_llm_failure_threshold: float = Field(default=30.0, ge=0, le=100)
    alert_cooldown_hours: int = Field(default=6, ge=1, le=72)

    arxiv_lookback_days: int = Field(default=7, ge=1, le=30)
    arxiv_max_candidates: int = Field(default=60, ge=1, le=100)
    arxiv_rss_max_candidates: int = Field(default=200, ge=20, le=500)
    arxiv_max_categories: int = Field(default=12, ge=1, le=12)
    arxiv_user_agent: str = "research-radar/0.1"
    # Multi-direction discovery: each member contributes search slots and screen quota.
    discovery_per_member_quota: int = Field(default=6, ge=1, le=20)
    discovery_min_per_member: int = Field(default=2, ge=1, le=10)
    discovery_screen_floor: int = Field(default=40, ge=0, le=100)
    discovery_rss_cap: int = Field(default=80, ge=20, le=200)
    discovery_max_search_clusters: int = Field(default=10, ge=1, le=20)
    discovery_search_concurrency: int = Field(default=2, ge=1, le=4)
    discovery_llm_shortlist_limit: int = Field(default=48, ge=10, le=120)
    discovery_screen_papers_per_batch: int = Field(default=8, ge=1, le=20)
    discovery_screen_members_per_batch: int = Field(default=6, ge=1, le=20)
    discovery_screen_max_tokens: int = Field(default=4096, ge=256, le=8192)
    discovery_zero_hit_rescue_limit: int = Field(default=6, ge=0, le=20)
    discovery_analyze_max_members: int = Field(default=8, ge=1, le=20)
    semantic_scholar_api_key: SecretStr = SecretStr("")
    pubmed_api_key: SecretStr = SecretStr("")
    topic_tavily_api_key: SecretStr = SecretStr("")
    topic_search_mode: Literal["free", "legacy", "gptr", "tencent"] = "tencent"
    topic_tencent_api_key: SecretStr = SecretStr("")
    topic_tencent_max_searches: int = Field(default=8, ge=4, le=16)
    topic_tencent_daily_calls: int = Field(default=0, ge=0)
    topic_tencent_timeout_seconds: int = Field(default=20, ge=1, le=30)
    topic_tencent_interval: float = Field(default=0.5, ge=0.1)
    topic_embedding_model: str = ""
    topic_embedding_base_url: str = ""
    topic_embedding_api_key: SecretStr = SecretStr("")
    topic_tavily_max_searches: int = Field(default=3, ge=1, le=8)
    topic_searxng_url: str = "http://searxng:8080"
    topic_search_proxy: str = ""
    topic_search_concurrency: int = Field(default=2, ge=1, le=8)
    topic_search_budget_seconds: int = Field(default=240, ge=10, le=300)
    topic_search_max_requests: int = Field(default=16, ge=1, le=32)
    topic_ddg_interval: float = Field(default=10, ge=0.1)
    topic_brave_interval: float = Field(default=30, ge=0.1)
    topic_crossref_interval: float = Field(default=2, ge=0.1)
    topic_news_interval: float = Field(default=10, ge=0.1)
    crossref_mailto: str = ""
    recommendation_threshold: int = Field(default=65, ge=0, le=100)
    daily_max_papers: int = Field(default=5, ge=1, le=10)
    daily_max_papers_per_member: int = Field(default=3, ge=1, le=10)
    daily_card_max_items: int = Field(default=8, ge=1, le=20)
    llm_analysis_concurrency: int = Field(default=8, ge=1, le=16)
    personalized_digest_mode: Literal["legacy", "shadow", "enabled"] = "enabled"
    schedule_timezone: str = "Asia/Shanghai"
    scheduler_mode: Literal["full", "news_hot_only"] = "full"
    stuck_job_timeout_minutes: int = Field(default=15, ge=5, le=120)
    admin_frontend_url: str = "http://localhost:3000"

    app_release: str = "unknown"
    support_tickets_enabled: bool = False
    support_upload_dir: str = "data/support"
    support_max_file_mb: int = Field(default=20, ge=1, le=100)
    support_max_ticket_mb: int = Field(default=100, ge=20, le=1000)
    support_max_files_per_entry: int = Field(default=9, ge=1, le=50)
    support_staged_upload_hours: int = Field(default=24, ge=1, le=168)

    # Research directions / personal academic profile (PRD 1.4, 3.12, 6.4).
    # Entry and recommendation consumption are separate switches so A1 can be
    # verified without changing the existing recommendation path.
    research_directions_enabled: bool = False
    member_paper_search_enabled: bool = False
    material_candidates_enabled: bool = False
    research_direction_recommendations_enabled: bool = False
    rd_max_directions: int = Field(default=10, ge=1, le=20)
    rd_name_min_chars: int = Field(default=2, ge=1, le=20)
    rd_name_max_chars: int = Field(default=100, ge=10, le=300)
    rd_description_min_chars: int = Field(default=20, ge=1, le=200)
    rd_description_max_chars: int = Field(default=1500, ge=100, le=5000)
    rd_confirm_min_papers: int = Field(default=0, ge=0, le=3)
    rd_confirm_max_papers: int = Field(default=3, ge=1, le=5)
    rd_max_excluded_topics: int = Field(default=20, ge=0, le=100)
    rd_max_excluded_topic_chars: int = Field(default=100, ge=1, le=200)
    rd_max_upload_mb: int = Field(default=20, ge=1, le=100)
    rd_max_pdf_pages: int = Field(default=50, ge=1, le=500)
    rd_upload_dir: str = "data/research_directions"
    rd_upload_retention_hours: int = Field(default=24, ge=1, le=168)
    rd_generation_timeout_seconds: int = Field(default=180, ge=30, le=600)
    rd_daily_generation_limit: int = Field(default=10, ge=1, le=100)
    rd_context_max_directions: int = Field(default=5, ge=1, le=10)
    rd_context_max_keywords: int = Field(default=6, ge=1, le=20)
    rd_recall_max_queries_per_direction: int = Field(default=2, ge=1, le=6)
    rd_recall_max_queries_total: int = Field(default=6, ge=1, le=20)
    rd_prompt_version: str = "rd-v1"

    # Lab-wide directions and shared academic materials (PRD 2026-10-20).
    lab_directions_enabled: bool = False
    lab_knowledge_enabled: bool = False
    lab_knowledge_direction_ids: list[int] = Field(default_factory=list)
    lab_memberships_enabled: bool = False
    lab_recommendations_enabled: bool = False
    # Personal followed authors/venues/RSS (PRD 2026-11-03).
    member_follows_enabled: bool = False
    member_source_prefs_enabled: bool = False
    member_follow_lookback_days: int = Field(default=30, ge=1, le=120)
    member_follow_max_authors_per_member: int = Field(default=10, ge=1, le=50)
    member_follow_max_results_per_author: int = Field(default=5, ge=1, le=20)
    member_follow_max_venues_per_member: int = Field(default=10, ge=1, le=50)
    member_follow_max_results_per_venue: int = Field(default=5, ge=1, le=20)
    member_follow_daily_budget: int = Field(default=30, ge=1, le=200)
    member_follow_web_interval_minutes: int = Field(default=60, ge=5, le=1440)
    member_follow_web_batch_size: int = Field(default=20, ge=1, le=100)
    # Paper discovery, evidence-based review and weekly classics (2026-11-08).
    paper_discovery_enabled: bool = False
    paper_review_enabled: bool = False
    paper_review_gate_enabled: bool = False
    paper_classics_enabled: bool = False
    paper_search_tencent_enabled: bool = False
    openalex_api_key: SecretStr = SecretStr("")
    openalex_daily_requests: int = Field(default=0, ge=0, le=10000)
    openalex_anonymous_daily_requests: int = Field(default=0, ge=0, le=10000)
    openalex_max_pages: int = Field(default=2, ge=1, le=10)
    paper_search_cache_hours: int = Field(default=24, ge=1, le=168)
    paper_search_tencent_daily_calls: int = Field(default=0, ge=0)
    paper_search_tencent_task_calls: int = Field(default=0, ge=0, le=8)
    paper_review_dir: str = "data/paper_reviews"
    paper_review_rule_version: str = "paper-review-v1"
    paper_review_daily_attempts: int = Field(default=0, ge=0, le=1000)
    paper_review_max_calls: int = Field(default=0, ge=0, le=30)
    paper_review_concurrency: int = Field(default=2, ge=1, le=16)
    paper_review_timeout_seconds: int = Field(default=600, ge=60, le=1800)
    paper_review_chunk_chars: int = Field(default=24000, ge=4000, le=40000)
    paper_review_vision_enabled: bool = False
    paper_review_retry_per_minute: int = Field(default=3, ge=1, le=20)
    lab_profile_max_materials: int = Field(default=40, ge=1, le=100)
    lab_profile_batch_size: int = Field(default=3, ge=1, le=10)
    topic_knowledge_enabled: bool = False
    academic_research_enabled: bool = False
    topic_knowledge_dir: str = "data/topic_knowledge"
    topic_knowledge_max_resources: int = Field(default=64, ge=1, le=200)
    topic_knowledge_max_file_mb: int = Field(default=20, ge=1, le=50)
    topic_knowledge_max_pages: int = Field(default=100, ge=1, le=300)
    topic_knowledge_ask_per_minute: int = Field(default=5, ge=1, le=30)
    topic_knowledge_ask_per_day: int = Field(default=60, ge=1, le=500)
    lab_upload_dir: str = "data/lab_directions"
    lab_max_upload_mb: int = Field(default=50, ge=1, le=200)
    lab_max_pdf_pages: int = Field(default=100, ge=1, le=500)
    lab_url_fetch_timeout_seconds: int = Field(default=20, ge=5, le=60)
    lab_ai_timeout_seconds: int = Field(default=90, ge=10, le=300)
    lab_max_materials_per_direction: int = Field(default=2000, ge=10, le=10000)
    lab_max_pending_per_member: int = Field(default=5, ge=1, le=50)
    lab_similarity_threshold: float = Field(default=0.85, ge=0.5, le=1.0)
    lab_processing_timeout_seconds: int = Field(default=600, ge=60, le=3600)
    lab_prompt_version: str = "lab-mat-v1"

    # URL fetch: direct first, optional self-hosted Firecrawl fallback.
    lab_url_fetch_mode: Literal["direct", "firecrawl", "auto"] = "direct"
    lab_firecrawl_base_url: str = "http://firecrawl-api:3002"
    lab_firecrawl_scrape_path: str = "/v2/scrape"
    lab_firecrawl_api_key: SecretStr = SecretStr("")
    lab_firecrawl_timeout_seconds: int = Field(default=60, ge=10, le=120)
    lab_firecrawl_daily_limit: int = Field(default=200, ge=0)
    lab_firecrawl_min_body_chars: int = Field(default=800, ge=0, le=20000)
    lab_firecrawl_only_main_content: bool = True
    lab_firecrawl_split_horizon_hosts: str = ""

    # Continuous ingest + daytime realtime push (phase 4)
    ingest_enabled: bool = True
    ingest_interval_minutes: int = Field(default=60, ge=15, le=360)
    ingest_max_candidates: int = Field(default=40, ge=5, le=100)
    ingest_max_analyze: int = Field(default=8, ge=1, le=40)
    realtime_push_enabled: bool = True
    realtime_push_threshold: int = Field(default=80, ge=0, le=100)
    realtime_max_per_member_per_day: int = Field(default=2, ge=0, le=20)

    # Research news digest (official RSS, separate from paper digest)
    news_ingest_enabled: bool = True
    news_lookback_days: int = Field(default=3, ge=1, le=14)
    news_threshold: int = Field(default=60, ge=0, le=100)
    news_max_items: int = Field(default=8, ge=1, le=20)
    news_mention_threshold: int = Field(default=80, ge=0, le=100)
    news_llm_cap: int = Field(default=30, ge=1, le=80)
    news_prepare_max_calls: int = Field(default=40, ge=1, le=200)
    news_prepare_timeout_seconds: int = Field(default=600, ge=60, le=800)
    news_user_agent: str = "Mozilla/5.0 (compatible; research-radar/0.1)"

    # AIHOT public RSS/API. No API key. Internal lab use only.
    aihot_rss_min_interval_minutes: int = Field(default=30, ge=30)
    aihot_http_timeout_seconds: int = Field(default=15, ge=1, le=30)
    aihot_api_cache_minutes: int = Field(default=30, ge=30)
    aihot_api_stale_max_hours: int = Field(default=24, ge=0, le=24)
    topic_aihot_enabled: bool = True
    topic_aihot_max_stories: int = Field(default=3, ge=0, le=3)
    topic_quality_threshold: int = Field(default=70, ge=0, le=100)
    topic_quality_enabled: bool = True
    event_dedup_enabled: bool = True
    event_dedup_window_days: int = Field(default=7, ge=1, le=7)
    event_dedup_max_pairs: int = Field(default=20, ge=0, le=20)
    event_dedup_confidence: float = Field(default=0.9, ge=0.9, le=1)
    topic_tavily_daily_credits: int = Field(default=0, ge=0)
    topic_tavily_search_depth: Literal["basic", "advanced"] = "basic"
    topic_tavily_timeout_seconds: int = Field(default=20, ge=1, le=30)
    hot_ranking_enabled: bool = True
    hot_ranking_refresh_minutes: int = Field(default=15, ge=5, le=60)
    hot_ranking_cache_seconds: int = Field(default=60, ge=30, le=300)
    hot_ranking_stale_minutes: int = Field(default=45, ge=10, le=240)
    hot_ranking_batch_size: int = Field(default=200, ge=20, le=200)
    hot_publisher_aliases_json: str = (
        '{"deepmind.google":"org:google","blog.google":"org:google","research.google":"org:google"}'
    )

    @model_validator(mode="after")
    def validate_hot_settings(self) -> "Settings":
        if self.hot_ranking_stale_minutes < 2 * self.hot_ranking_refresh_minutes:
            raise ValueError(
                "HOT_RANKING_STALE_MINUTES must be at least twice the refresh interval"
            )
        try:
            raw = json.loads(self.hot_publisher_aliases_json)
        except json.JSONDecodeError as exc:
            raise ValueError("HOT_PUBLISHER_ALIASES_JSON must be a JSON object") from exc
        if not isinstance(raw, dict):
            raise ValueError("HOT_PUBLISHER_ALIASES_JSON must be a JSON object")
        for key, value in raw.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise ValueError("HOT_PUBLISHER_ALIASES_JSON values must be strings")
            if not 1 <= len(value) <= 128 or "://" in value or any(ch.isspace() for ch in value):
                raise ValueError("publisher alias must be a stable identifier of length 1-128")
        return self

    @property
    def hot_publisher_aliases(self) -> dict[str, str]:
        loaded = json.loads(self.hot_publisher_aliases_json)
        if not isinstance(loaded, dict):
            return {}
        return {str(key).lower(): str(value) for key, value in loaded.items()}

    @model_validator(mode="after")
    def validate_production_secrets(self) -> "Settings":
        if self.app_env == "production":
            if self.admin_api_token.get_secret_value() in {"", "change-me"}:
                raise ValueError("ADMIN_API_TOKEN must be set in production")
            if self.admin_initial_password.get_secret_value() in {
                "",
                "research-radar-admin",
            }:
                raise ValueError("ADMIN_INITIAL_PASSWORD must be set in production")
            if not self.admin_session_secret.get_secret_value():
                raise ValueError("ADMIN_SESSION_SECRET must be set in production")
            if not self.single_user_mode and (
                not self.feishu_app_id or not self.feishu_app_secret.get_secret_value()
            ):
                raise ValueError("Feishu credentials must be set in production")
            if self.llm_provider == "ollama":
                if not self.ollama_base_url.strip() or not self.minicpm_text_model.strip():
                    raise ValueError(
                        "OLLAMA_BASE_URL and MINICPM_TEXT_MODEL must be set in production"
                    )
            elif not self.openai_api_key.get_secret_value() or not self.openai_model:
                raise ValueError("OpenAI-compatible credentials must be set in production")
        return self

    @property
    def directions_available(self) -> bool:
        return self.single_user_mode or self.research_directions_enabled

    @property
    def use_confirmed_directions(self) -> bool:
        return self.single_user_mode or self.research_direction_recommendations_enabled

    @property
    def member_search_available(self) -> bool:
        return self.single_user_mode or self.member_paper_search_enabled

    @property
    def source_prefs_available(self) -> bool:
        return self.single_user_mode or self.member_source_prefs_enabled

    @property
    def fallback_configured(self) -> bool:
        return bool(
            self.fallback_openai_api_key.get_secret_value()
            and self.fallback_openai_base_url
            and self.fallback_openai_model
        )


@lru_cache
def environment_settings() -> Settings:
    return Settings()


def get_settings() -> Settings:
    from app.core.workspace_settings import with_workspace_overrides

    return with_workspace_overrides(environment_settings())


def _clear_settings_caches() -> None:
    from app.core.workspace_settings import clear_workspace_settings_cache

    environment_settings.cache_clear()
    clear_workspace_settings_cache()


# Existing callers can force a reload after changing the process environment.
get_settings.cache_clear = _clear_settings_caches  # type: ignore[attr-defined]
