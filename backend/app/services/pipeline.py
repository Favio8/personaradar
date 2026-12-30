import logging
import math
import re
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, cast
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models import (
    DesktopPaperAnalysis,
    DigestMetrics,
    FeishuChat,
    JobPaper,
    JobRun,
    MemberDigestRun,
    MemberProfile,
    MemberRecommendation,
    Paper,
    PaperMatch,
    PaperSummary,
    PushLog,
)
from app.db.models_research_directions import PaperMatchDirection
from app.schemas.llm import (
    ALLOWED_PLAN_SOURCES,
    DirectionContext,
    GoalPlan,
    MemberContext,
    PaperAnalysis,
)
from app.services.arxiv_rss_service import ArxivRssError, ArxivRssService
from app.services.arxiv_service import ArxivService
from app.services.cards import (
    DigestItem,
    RecommendedMember,
    build_digest_card,
    build_realtime_card,
    merge_same_topic,
    venue_from_raw,
)
from app.services.combined_recommendations import current_reason, priority
from app.services.direction_evidence import (
    RELEVANCE_POLICY_VERSION,
    has_relevant_member,
    relevance_check,
    relevance_threshold,
)
from app.services.direction_templates import (
    categories_from_config,
    keywords_from_config,
    normalize_direction_config,
    source_flag,
)
from app.services.discovery_ranking import (
    cluster_member_contexts,
    eligible_member_ids_for_analysis,
    lexical_score,
    merge_screen_with_lexical,
    parse_paper_screen_scores,
    ranked_from_scores,
    select_lexical_shortlist,
)
from app.services.exploration import (
    MATCH_TYPE_EXCLUDED,
    MATCH_TYPE_EXPLORE,
    MATCH_TYPE_FOLLOW,
    MATCH_TYPE_GROUP_POPULAR,
    MATCH_TYPE_PRECISE,
)
from app.services.feishu_service import FeishuService
from app.services.follow_groups import group_follow_keys
from app.services.follow_service import (
    FollowKeys,
    apply_follow_boost,
    extract_venue_key,
    follow_keys_by_open_id,
    merge_follow_keys,
    normalize_authors,
    paper_source_allowed,
    paper_source_prefs_by_open_id,
)
from app.services.goal_search import goal_source_constraint
from app.services.jobs import (
    JobCancelledError,
    ScanTimeoutError,
    mark_job_completed,
    mark_job_failed,
    mark_job_running,
)
from app.services.llm_service import (
    LlmConfigurationError,
    LlmService,
    LlmUnavailableError,
    PaperScreeningOutcome,
)
from app.services.member_chats import open_ids_for_chat, profiles_for_chat
from app.services.night_queue import (
    PUSH_MODE_DIRECT,
    NightQueueService,
    is_night,
    min_interval_seconds,
    push_mode,
    realtime_enabled_for_chat,
)
from app.services.paper_budgets import fingerprint as cache_fingerprint
from app.services.paper_decision import evaluate_paper_decision, uses_visual_followup
from app.services.paper_documents import personal_pdf
from app.services.paper_reviews import card_evidence, paper_input_hash
from app.services.profile_learning import build_context_keywords
from app.services.rate_limiter import SlidingWindowLimiter
from app.services.recommendations import (
    CHANNEL_DIGEST,
    CHANNEL_REALTIME,
    allocate_member_recommendations,
    initialize_digest_runs,
    member_realtime_quota_remaining,
)
from app.services.single_user import LOCAL_CHAT, LOCAL_SCHOLAR, delivery_chats, is_local_delivery
from app.services.sources.base import (
    PaperCandidate,
    PaperSource,
    dedupe_by_doi,
    from_arxiv_paper,
    published_since,
)
from app.services.sources.crossref import CrossrefSource
from app.services.sources.pubmed import PubMedSource
from app.services.sources.semantic_scholar import SemanticScholarSource
from app.services.zotero_client import render_child_note_html

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CandidateDiscovery:
    candidates: list[PaperCandidate]
    source: str
    terms: list[str]
    categories: list[str]
    rss_raw_count: int = 0
    screened_count: int = 0
    fallback_reason: str | None = None
    errors: tuple[str, ...] = ()
    failed_sources: tuple[str, ...] = ()
    recovered_sources: tuple[str, ...] = ()
    source_failure_details: dict[str, dict[str, str]] = field(default_factory=dict)
    screen_scores: dict[str, dict[int, int]] = field(default_factory=dict)
    search_steps: list[dict[str, object]] = field(default_factory=list)


def classify_source_failure(
    source: str, exc: Exception, *, has_api_key: bool = False
) -> dict[str, str]:
    """Classify a literature-source failure into a stable code and clear Chinese explanation."""
    status: int | None = None
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
    else:
        match = re.search(r"HTTP\s+(\d{3})", str(exc))
        if match:
            status = int(match.group(1))
    exc_text = str(exc).casefold()
    if status == 400 and source == "pubmed" and has_api_key and "api key" in exc_text:
        return {
            "code": "auth_required",
            "message": (
                "已配置的 PubMed (NCBI) API Key 无效（HTTP 400），"
                "请在「设置 → 连接」核对或清除密钥"
            ),
        }
    if status == 429:
        if source == "semantic_scholar" and not has_api_key:
            return {
                "code": "rate_limited",
                "message": (
                    "公共限流（HTTP 429，未配置 API Key 时共享额度易触发，"
                    "可稍后重试或在「设置 → 连接」配置 API Key）"
                ),
            }
        if source == "pubmed" and not has_api_key:
            return {
                "code": "rate_limited",
                "message": (
                    "公共限流（HTTP 429，未配置 NCBI API Key 时限速 3 次/秒，"
                    "可稍后重试或在「设置 → 连接」配置 API Key）"
                ),
            }
        return {"code": "rate_limited", "message": "请求触发限流（HTTP 429），可稍后重试"}
    if status in (401, 403):
        if source == "semantic_scholar":
            if has_api_key:
                return {
                    "code": "auth_required",
                    "message": (
                        f"已配置的 Semantic Scholar API Key 无效或无权限（HTTP {status}），"
                        "请在「设置 → 连接」核对或清除密钥"
                    ),
                }
            return {
                "code": "auth_required",
                "message": (
                    f"访问受限（HTTP {status}），可在「设置 → 连接」配置 Semantic Scholar API Key"
                ),
            }
        if source == "pubmed" and has_api_key:
            return {
                "code": "auth_required",
                "message": (
                    f"已配置的 PubMed (NCBI) API Key 无效或受限（HTTP {status}），"
                    "请在「设置 → 连接」核对或清除密钥"
                ),
            }
        if source == "openalex" and has_api_key:
            return {
                "code": "auth_required",
                "message": (
                    f"已配置的 OpenAlex API Key 无效或未激活（HTTP {status}），"
                    "请在「设置 → 连接」核对或清除密钥"
                ),
            }
        return {
            "code": "forbidden",
            "message": f"来源拒绝访问（HTTP {status}），请检查网络或代理出口",
        }
    if status is not None and 500 <= status < 600:
        return {
            "code": "upstream_error",
            "message": f"来源服务暂不可用（HTTP {status}），可稍后重试",
        }
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return {"code": "timeout", "message": "请求超时，请检查网络连接或系统代理"}
    if isinstance(exc, (httpx.TransportError, OSError)):
        return {"code": "network", "message": "网络连接失败，请检查系统代理或网络设置"}
    return {"code": "upstream_error", "message": f"检索异常（{type(exc).__name__}），可稍后重试"}


def scan_direction_context(context: MemberContext, direction_ids: set[int] | None) -> MemberContext:
    if not direction_ids:
        return context
    directions = [item for item in context.directions if item.direction_id in direction_ids]
    return context.model_copy(
        update={
            "directions": directions,
            "research_direction": "; ".join(direction.name for direction in directions),
            "keywords": list(
                dict.fromkeys(word for direction in directions for word in direction.keywords)
            ),
        }
    )


def is_excluded(paper: PaperCandidate, profile: MemberProfile) -> bool:
    _, _, negatives = build_context_keywords(profile)
    haystack = f"{paper.title}\n{paper.abstract}".casefold()
    return any(keyword.strip().casefold() in haystack for keyword in negatives if keyword.strip())


_MEDICAL_KEYWORDS = (
    "医学",
    "生物",
    "临床",
    "medical",
    "bio",
    "clinical",
    "pubmed",
    "影像",
)


def context_text(context: MemberContext) -> str:
    parts = [context.research_direction, " ".join(context.keywords)]
    for direction in [*context.directions, *context.lab_directions]:
        parts.extend(
            [
                direction.name,
                direction.overview,
                " ".join(direction.keywords),
                direction.matching_summary,
                direction.boundaries,
            ]
        )
    return " ".join(part for part in parts if part).casefold()


def is_medical_context(context: MemberContext) -> bool:
    text = context_text(context)
    return any(keyword.casefold() in text for keyword in _MEDICAL_KEYWORDS)


def _is_rate_limited(exc: BaseException) -> bool:
    message = str(exc).casefold()
    return "429" in message or "rate limit" in message or "too many requests" in message


_GOAL_TABLE_RE = re.compile(r"(?:\btable\s*|表\s*)(\d{1,3}[a-z]?)(?![a-z0-9])", re.I)
_GOAL_ARXIV_RE = re.compile(
    r"(?:\barxiv\s*:\s*|https?://arxiv\.org/(?:abs|pdf)/)(\d{4}\.\d{4,5})(?:v\d+)?\b", re.I
)
_GOAL_DOI_RE = re.compile(r"\b(10\.\d{4,9}/\S+)", re.I)


def _goal_targets_paper(goal: str, paper: PaperCandidate | Paper) -> bool:
    """Return True when an explicit scan goal targets a specific paper or table."""
    clean = " ".join((goal or "").split())
    if not clean:
        return False
    if _GOAL_TABLE_RE.search(clean):
        return True
    ext_base = (paper.external_id or "").split("v", 1)[0].strip().casefold()
    for match in _GOAL_ARXIV_RE.finditer(clean):
        if ext_base and match.group(1).casefold() == ext_base:
            return True
    paper_doi = (paper.doi or "").strip().casefold()
    if paper_doi:
        for match in _GOAL_DOI_RE.finditer(clean):
            if match.group(1).rstrip(".,;)").casefold() == paper_doi:
                return True
    norm_title = " ".join((paper.title or "").split()).casefold()
    return len(norm_title) >= 8 and norm_title in clean.casefold()


_DAILY_DISCOVERY_KINDS = {
    "feishu_digest",
    "daily_digest",
    "scheduled_prepare",
    "feishu_test_digest",
    "retry_daily_digest",
    "manual_digest",
    "continuous_ingest",
}


def _english_search_phrases(phrase: str) -> list[str]:
    """Expand a long English direction into shorter arXiv-friendly phrases.

    A single all:"Event Camera 3D/4D Reconstruction" match is too strict for the
    7-day arXiv window; bigrams / known short forms surface real candidates.
    """
    clean = " ".join(phrase.split())
    if not clean or re.search(r"[\u4e00-\u9fff]", clean):
        return []
    tokens = [token for token in re.split(r"[\s/]+", clean) if token]
    phrases: list[str] = [clean]
    if len(tokens) >= 2:
        for index in range(len(tokens) - 1):
            bigram = f"{tokens[index]} {tokens[index + 1]}"
            phrases.append(bigram)
    # Prefer the first two tokens as a compact topic (e.g. "Event Camera").
    if len(tokens) >= 2:
        phrases.append(f"{tokens[0]} {tokens[1]}")
    # Keep multi-token technical heads with hyphens when present in original.
    if "-" in clean:
        phrases.append(clean)
    return phrases


def terms_from_context(context: MemberContext) -> list[str]:
    """Build arXiv search phrases from a single member without an extra LLM call."""
    terms: list[str] = []
    seen: set[str] = set()

    def _add(value: str) -> None:
        clean = value.strip()
        if not clean:
            return
        key = clean.casefold()
        if key in seen:
            return
        seen.add(key)
        terms.append(clean)

    for lab in context.lab_directions:
        _add(lab.name)
        for keyword in lab.keywords[:2]:
            _add(keyword)
    if context.directions:
        settings = get_settings()
        per_direction = settings.rd_recall_max_queries_per_direction
        total = settings.rd_recall_max_queries_total
        for item in context.directions:
            added = 0
            candidates = [item.name, *item.keywords]
            for value in candidates:
                before = len(terms)
                _add(value)
                if len(terms) > before:
                    added += 1
                if added >= per_direction:
                    break
            if len(terms) >= total:
                break
        if terms:
            return terms[: max(total, min(40, len(context.lab_directions) * 3 + total))]

    direction = (context.research_direction or "").strip()
    if direction:
        _add(direction)
        for piece in _english_search_phrases(direction):
            _add(piece)
        # Chinese / mixed directions often use顿号 already handled by keywords.
        for part in re.split(r"[,，、;；]+", direction):
            _add(part)
    for keyword in context.keywords or []:
        _add(keyword)
        for piece in _english_search_phrases(keyword):
            _add(piece)
    return terms[: max(8, min(40, len(context.lab_directions) * 3 + 8))]


def select_screened_with_member_quota(
    ranked: list[tuple[PaperCandidate, int, str]],
    *,
    member_ids: list[int],
    per_member: dict[str, dict[int, int]] | None,
    limit: int,
    min_per_member: int,
    screen_floor: int,
) -> list[PaperCandidate]:
    """Pick candidates so each member keeps a quota of papers relevant to them."""
    if limit <= 0 or not ranked:
        return []
    if not member_ids or min_per_member <= 0:
        return [paper for paper, _, _ in ranked[:limit]]

    per_member = per_member or {}
    selected: list[PaperCandidate] = []
    selected_keys: set[tuple[str, str]] = set()

    def _key(paper: PaperCandidate) -> tuple[str, str]:
        return (paper.source, paper.external_id)

    def _try_add(paper: PaperCandidate) -> bool:
        key = _key(paper)
        if key in selected_keys:
            return False
        selected_keys.add(key)
        selected.append(paper)
        return True

    # Phase 1: reserve top papers per member by their own scores.
    for member_id in member_ids:
        member_ranked = sorted(
            ranked,
            key=lambda item: (
                -(per_member.get(item[0].external_id, {}).get(member_id, 0)),
                -item[1],
                item[0].external_id,
            ),
        )
        taken = 0
        for paper, global_score, _reason in member_ranked:
            if taken >= min_per_member or len(selected) >= limit:
                break
            member_score = per_member.get(paper.external_id, {}).get(member_id)
            # Without per-member scores, fall back to global ranking later only.
            if per_member and (member_score is None or member_score < screen_floor):
                continue
            if not per_member and global_score < screen_floor:
                continue
            if _try_add(paper):
                taken += 1

    # Phase 2: fill remaining slots by global score order while respecting screen_floor.
    for paper, score, _reason in ranked:
        if len(selected) >= limit:
            break
        if screen_floor > 0 and score < screen_floor:
            continue
        _try_add(paper)

    return selected[:limit]


def _profile_has_content(
    profile: MemberProfile,
    session: Session | None = None,
    settings: Settings | None = None,
) -> bool:
    resolved = settings or get_settings()
    if (
        session is not None
        and resolved.use_confirmed_directions
    ):
        from app.services.research_directions import direction_contexts_for_open_id

        if direction_contexts_for_open_id(
            session, profile.open_id, limit=resolved.rd_context_max_directions
        ):
            return True
    if (
        session is not None
        and not resolved.single_user_mode
        and resolved.lab_recommendations_enabled
    ):
        from app.services.lab_memberships import joined_contexts

        if joined_contexts(session, profile.open_id, resolved):
            return True
    direction = (profile.research_direction or "").strip()
    if direction or profile.keywords:
        return True
    raw = profile.profile_data
    data = raw if isinstance(raw, dict) else {}
    for layer in ("inferred", "temporary"):
        layer_val = data.get(layer)
        if not isinstance(layer_val, dict):
            continue
        for d in layer_val.get("directions") or []:
            if isinstance(d, dict) and str(d.get("name", "")).strip():
                return True
    return False


def _is_explicitly_excluded_term(term: str, excluded_folded: list[str]) -> bool:
    folded = term.strip().casefold()
    if not folded:
        return False
    return any(excl == folded or excl in folded for excl in excluded_folded)


def to_member_context(
    profile: MemberProfile,
    session: Session | None = None,
    settings: Settings | None = None,
) -> MemberContext:
    resolved = settings or get_settings()
    direction, keywords, negatives = build_context_keywords(profile)
    explicitly_excluded = [word.strip().casefold() for word in negatives if word.strip()]
    if session is not None and resolved.member_search_available:
        from app.services.current_focus import active_focus_keywords

        focus = [
            word
            for word in active_focus_keywords(session, profile.id)
            if not _is_explicitly_excluded_term(word, explicitly_excluded)
        ]
        if focus:
            keywords = list(dict.fromkeys([*focus, *keywords]))[:20]
    directions: list[DirectionContext] = []
    if (
        session is not None
        and resolved.use_confirmed_directions
    ):
        from app.services.research_directions import direction_contexts_for_open_id

        raw = direction_contexts_for_open_id(
            session, profile.open_id, limit=resolved.rd_context_max_directions
        )
        directions = [DirectionContext.model_validate(item) for item in raw]
    from app.schemas.llm import LabDirectionContext
    from app.services.lab_memberships import joined_contexts

    lab = (
        [
            LabDirectionContext.model_validate(item)
            for item in joined_contexts(session, profile.open_id, resolved)
        ]
        if (
            session is not None
            and not resolved.single_user_mode
            and resolved.lab_recommendations_enabled
        )
        else []
    )
    fallback_keywords = [
        word
        for word in (profile.keywords or [])
        if not _is_explicitly_excluded_term(word, explicitly_excluded)
    ]
    from app.services.profile_learning import build_inferred_negative_topics

    dir_positive_terms: list[str] = []
    for d in directions:
        dir_positive_terms.extend(
            [d.name, *(d.keywords or []), *(d.methods or []), *(d.tasks or [])]
        )
    soft_negatives = build_inferred_negative_topics(
        profile,
        positive_terms=[*(keywords or fallback_keywords), *dir_positive_terms],
    )
    return MemberContext(
        member_profile_id=profile.id,
        open_id=profile.open_id,
        # Confirmed structured directions replace legacy free text as the
        # primary explicit input; extra keywords stay as independent preferences.
        research_direction="" if directions else (direction or profile.research_direction),
        keywords=keywords or fallback_keywords,
        soft_negative_topics=soft_negatives,
        directions=directions,
        lab_directions=lab,
    )


def personalized_profiles_for_job(
    profiles: list[MemberProfile], parameters: dict[str, object]
) -> list[MemberProfile]:
    target_value = parameters.get("member_profile_id")
    if target_value is None:
        return profiles
    if not isinstance(target_value, int) or isinstance(target_value, bool):
        raise ValueError("Invalid member profile target")
    return [profile for profile in profiles if profile.id == target_value]


class PipelineService:
    def __init__(
        self,
        session: Session,
        settings: Settings | None = None,
        arxiv_service: ArxivService | None = None,
        arxiv_rss_service: ArxivRssService | None = None,
        llm_service: LlmService | None = None,
        feishu_service: FeishuService | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self._limiter: SlidingWindowLimiter | None
        try:
            from app.core.redis import get_redis

            self._limiter = SlidingWindowLimiter(
                get_redis(decode_responses=True),
                window=300,
                max_req=1,
            )
        except Exception:
            self._limiter = None
            logger.warning("rate limiter disabled")
        self._arxiv = arxiv_service or ArxivService(
            self._settings.arxiv_lookback_days,
            self._settings.arxiv_user_agent,
        )
        self._arxiv_rss = arxiv_rss_service or ArxivRssService(self._settings.arxiv_user_agent)
        self._llm = llm_service or LlmService(self._settings)
        self._feishu = feishu_service
        self._cancel_check = cancel_check or (lambda: False)
        existing_cancel = getattr(self._llm, "_cancel_event", None)
        self._cancel_event: threading.Event = (
            existing_cancel if isinstance(existing_cancel, threading.Event) else threading.Event()
        )
        if existing_cancel is None and hasattr(self._llm, "set_cancel_event"):
            self._llm.set_cancel_event(self._cancel_event)
        self._sources: dict[str, PaperSource] = {}
        self._group_follow_cache: dict[str, FollowKeys] = {}
        self._init_sources()

    def _with_news_search(self, job: JobRun, card: dict[str, object]) -> dict[str, object]:
        query = job.parameters.get("query") if isinstance(job.parameters, dict) else None
        if not isinstance(query, str) or not query.strip():
            return card
        from app.services.cards import news_search_elements
        from app.services.news_pipeline import search_news_items

        extras = news_search_elements(
            search_news_items(self._session, query, limit=5, official_only=True)
        )
        if not extras:
            return card
        elements = card.get("elements")
        if not isinstance(elements, list):
            return card
        if elements and isinstance(elements[-1], dict) and elements[-1].get("tag") == "note":
            return {**card, "elements": [*elements[:-1], *extras, elements[-1]]}
        return {**card, "elements": [*elements, *extras]}

    def _init_sources(self) -> None:
        try:
            self._sources["semantic_scholar"] = SemanticScholarSource(
                self._settings.semantic_scholar_api_key.get_secret_value()
            )
        except Exception as exc:
            logger.warning("Failed to initialize Semantic Scholar source: %s", exc)
        try:
            self._sources["crossref"] = CrossrefSource(self._settings.crossref_mailto)
        except Exception as exc:
            logger.warning("Failed to initialize Crossref source: %s", exc)

    def _build_pubmed_source(self) -> PubMedSource:
        return PubMedSource(
            api_key=self._settings.pubmed_api_key.get_secret_value(),
            email=self._settings.crossref_mailto,
        )

    def _source_has_api_key(self, source: str) -> bool:
        if source == "semantic_scholar":
            return bool(self._settings.semantic_scholar_api_key.get_secret_value().strip())
        if source == "pubmed":
            return bool(self._settings.pubmed_api_key.get_secret_value().strip())
        if source == "openalex":
            return bool(self._settings.openalex_api_key.get_secret_value().strip())
        return False

    def _resolve_extra_sources(
        self,
        contexts: list[MemberContext],
        direction_config: dict[str, object] | None = None,
    ) -> list[str]:
        """Enable auxiliary sources for the supplied contexts / group DNA.

        Semantic Scholar: on by default when the client exists; group config may
        set sources.semantic_scholar=false to disable.
        PubMed: if config sets sources.pubmed explicitly, honor that; otherwise
        enable only when medical signals appear in the given contexts.
        """
        enabled: list[str] = []
        s2_flag = source_flag(direction_config, "semantic_scholar")
        if "semantic_scholar" in self._sources and s2_flag is not False:
            enabled.append("semantic_scholar")
        pubmed_flag = source_flag(direction_config, "pubmed")
        if pubmed_flag is True:
            self._sources.setdefault("pubmed", self._build_pubmed_source())
            enabled.append("pubmed")
        elif pubmed_flag is False:
            pass
        elif any(is_medical_context(context) for context in contexts):
            self._sources.setdefault("pubmed", self._build_pubmed_source())
            enabled.append("pubmed")
        return enabled

    def _fetch_extra_candidates(
        self,
        enabled: list[str],
        categories: list[str],
        max_results: int = 30,
    ) -> list[PaperCandidate]:
        if not enabled:
            return []
        from concurrent.futures import ThreadPoolExecutor, as_completed
        from datetime import timedelta

        since = datetime.now(UTC) - timedelta(days=self._settings.arxiv_lookback_days)
        collected: list[PaperCandidate] = []
        with ThreadPoolExecutor(max_workers=min(4, len(enabled))) as executor:
            futures = {
                executor.submit(
                    self._sources[name].fetch_recent, categories, since, max_results
                ): name
                for name in enabled
                if name in self._sources
            }
            for future in as_completed(futures):
                source_name = futures[future]
                try:
                    collected.extend(future.result())
                except Exception as exc:
                    logger.warning("source %s failed: %s", source_name, exc)
        return collected

    def _fetch_mixed_extra_candidates(
        self,
        contexts: list[MemberContext],
        categories: list[str],
        max_results: int = 30,
        direction_config: dict[str, object] | None = None,
    ) -> list[PaperCandidate]:
        """Fetch extras without letting medical sources dominate non-medical members.

        Semantic Scholar runs when enabled; PubMed when config or medical contexts allow.
        """
        if not contexts:
            return []
        collected: list[PaperCandidate] = []
        resolved = self._resolve_extra_sources(contexts, direction_config)
        base_enabled = [name for name in resolved if name != "pubmed"]
        if base_enabled:
            collected.extend(
                self._fetch_extra_candidates(base_enabled, categories, max_results=max_results)
            )
        if "pubmed" in resolved:
            # Explicit pubmed:true or medical contexts may enable PubMed.
            self._sources.setdefault("pubmed", self._build_pubmed_source())
            pubmed_cap = min(
                max_results,
                max(10, self._settings.discovery_per_member_quota * 2),
            )
            collected.extend(
                self._fetch_extra_candidates(["pubmed"], categories, max_results=pubmed_cap)
            )
        return collected

    def _search_terms_for_member(self, context: MemberContext) -> list[str]:
        terms = terms_from_context(context)
        if terms:
            return terms
        try:
            return self._llm.generate_search_terms([context])
        except Exception as exc:
            logger.warning(
                "Failed to generate search terms for member %s: %s",
                context.member_profile_id,
                exc,
            )
            return []

    def _search_with_terms(
        self,
        terms: list[str],
        max_results: int,
        *,
        raise_rate_limit: bool = False,
    ) -> list[PaperCandidate]:
        if not terms or max_results <= 0:
            return []
        backfill_lookback = max(self._settings.arxiv_lookback_days, 30)
        try:
            return [
                from_arxiv_paper(item)
                for item in self._arxiv.search(
                    terms,
                    max_results,
                    lookback_days=backfill_lookback,
                )
            ]
        except Exception as exc:
            if raise_rate_limit and _is_rate_limited(exc):
                raise
            logger.warning("arXiv search failed for terms %s: %s", terms[:3], exc)
            return []

    def _terms_for_cluster(
        self, members: tuple[MemberContext, ...] | list[MemberContext]
    ) -> list[str]:
        buckets = [self._search_terms_for_member(member) for member in members]
        terms: list[str] = []
        seen: set[str] = set()
        remaining = True
        index = 0
        while remaining:
            remaining = False
            for bucket in buckets:
                if index >= len(bucket):
                    continue
                remaining = True
                term = bucket[index]
                key = term.casefold()
                if key not in seen:
                    seen.add(key)
                    terms.append(term)
                    if len(terms) >= 8:
                        return terms
            index += 1
        return terms

    def _backfill_member_candidates(
        self,
        contexts: list[MemberContext],
        per_member_quota: int,
        direction_config: dict[str, object] | None = None,
    ) -> tuple[list[PaperCandidate], list[str]]:
        """Cluster similar members and cap arXiv searches instead of one call per person."""
        if per_member_quota <= 0:
            return [], []
        from concurrent.futures import ThreadPoolExecutor, as_completed

        collected: list[PaperCandidate] = []
        all_terms: list[str] = []
        max_clusters = self._settings.discovery_max_search_clusters
        group_keywords = keywords_from_config(direction_config)
        member_budget = max(1, max_clusters - (1 if group_keywords else 0))
        clusters = cluster_member_contexts(contexts, max_clusters=member_budget)
        rate_limited = False

        def _search_cluster(
            members: tuple[MemberContext, ...],
        ) -> tuple[list[PaperCandidate], list[str]]:
            terms = self._terms_for_cluster(members)
            if not terms:
                return [], []
            quota = min(20, per_member_quota * min(len(members), 3))
            hits = self._search_with_terms(terms, quota, raise_rate_limit=True)
            return hits, terms

        if clusters:
            workers = min(self._settings.discovery_search_concurrency, len(clusters))
            with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
                futures = [
                    executor.submit(_search_cluster, cluster.members) for cluster in clusters
                ]
                for future in as_completed(futures):
                    try:
                        hits, terms = future.result()
                    except Exception as exc:
                        if _is_rate_limited(exc):
                            rate_limited = True
                            logger.warning(
                                "arXiv rate-limited during clustered search; stopping extra recalls"
                            )
                            break
                        logger.warning("Clustered arXiv search failed: %s", exc)
                        continue
                    collected.extend(hits)
                    all_terms.extend(terms)

        if group_keywords and not rate_limited:
            group_hits = self._search_with_terms(group_keywords, per_member_quota)
            collected.extend(group_hits)
            all_terms.extend(group_keywords)

        unique_terms = list(dict.fromkeys(all_terms))
        return collected, unique_terms

    def _rescue_zero_hit_members(
        self,
        contexts: list[MemberContext],
        zero_hit_ids: list[int],
    ) -> list[PaperCandidate]:
        if not zero_hit_ids:
            return []
        by_id = {context.member_profile_id: context for context in contexts}
        budget = min(len(zero_hit_ids), self._settings.discovery_zero_hit_rescue_limit)
        collected: list[PaperCandidate] = []
        for member_id in zero_hit_ids[:budget]:
            context = by_id.get(member_id)
            if context is None:
                continue
            terms = self._search_terms_for_member(context)
            try:
                hits = self._search_with_terms(
                    terms,
                    self._settings.discovery_zero_hit_rescue_limit,
                    raise_rate_limit=True,
                )
            except Exception as exc:
                if _is_rate_limited(exc):
                    logger.warning("arXiv rate-limited during zero-hit rescue; stopping")
                    break
                logger.warning("Zero-hit rescue failed for member %s: %s", member_id, exc)
                continue
            collected.extend(hits)
        return collected

    def _enrich_candidates(self, candidates: list[PaperCandidate]) -> None:
        semantic = self._sources.get("semantic_scholar")
        if semantic is not None:
            for candidate in candidates:
                try:
                    semantic.enrich(candidate)
                except Exception as exc:
                    logger.warning(
                        "Semantic Scholar enrich failed for %s: %s",
                        candidate.external_id,
                        exc,
                    )
        crossref = self._sources.get("crossref")
        if not isinstance(crossref, CrossrefSource):
            return
        for candidate in candidates:
            if candidate.doi:
                continue
            try:
                doi = crossref.resolve_doi(candidate.title)
                if doi:
                    candidate.doi = doi
            except Exception as exc:
                logger.warning("Crossref resolve failed for %s: %s", candidate.external_id, exc)

    def _check_cancelled(self) -> None:
        if self._cancel_event.is_set() or self._cancel_check():
            self._cancel_event.set()
            raise JobCancelledError("Job cancellation was requested")

    def _resolve_chats(self, chat_id: str | None) -> list[FeishuChat]:
        return delivery_chats(self._session, self._settings, chat_id)

    def _profiles_for_chat(self, chat_id: str) -> list[MemberProfile]:
        profiles = profiles_for_chat(self._session, chat_id)
        if is_local_delivery(self._settings, chat_id):
            return [profile for profile in profiles if profile.open_id == LOCAL_SCHOLAR]
        return profiles

    def _group_keys(self, chat_id: str | None) -> FollowKeys:
        if not chat_id or not self._settings.member_follows_enabled:
            return FollowKeys()
        cached = self._group_follow_cache.get(chat_id)
        if cached is not None:
            return cached
        keys = group_follow_keys(self._session, chat_id)
        self._group_follow_cache[chat_id] = keys
        return keys

    def _fetch_followed_author_candidates(
        self, contexts: list[MemberContext], chat_id: str | None = None
    ) -> list[PaperCandidate]:
        if not self._settings.member_follows_enabled or not contexts:
            return []
        search_authors = getattr(self._arxiv, "search_authors", None)
        if search_authors is None:
            return []
        from app.services.follow_service import followed_author_names

        authors: dict[str, str] = {}
        for context in contexts:
            for item in followed_author_names(
                self._session,
                context.open_id,
                limit=self._settings.member_follow_max_authors_per_member,
            ):
                authors.setdefault(str(item["canonical_key"]), str(item["display_name"]))
        group_keys = self._group_keys(chat_id)
        for key in group_keys.author_keys:
            authors.setdefault(key, group_keys.author_names.get(key, key))
        budget = self._settings.member_follow_daily_budget
        collected: list[PaperCandidate] = []
        for name in authors.values():
            if len(collected) >= budget:
                break
            try:
                hits = search_authors(
                    [name],
                    max_results=min(
                        self._settings.member_follow_max_results_per_author,
                        budget - len(collected),
                    ),
                    lookback_days=self._settings.member_follow_lookback_days,
                )
            except Exception as exc:
                logger.warning("Followed-author search failed author=%s: %s", name, exc)
                continue
            collected.extend(from_arxiv_paper(item) for item in hits)
        for candidate in collected:
            candidate.raw["followed_author"] = True
        merged = {(item.source, item.external_id): item for item in collected}
        return dedupe_by_doi(list(merged.values()))[:budget]

    def _fetch_followed_venue_candidates(
        self, contexts: list[MemberContext], chat_id: str | None = None
    ) -> list[PaperCandidate]:
        if not self._settings.member_follows_enabled or not contexts:
            return []
        crossref = self._sources.get("crossref")
        if not isinstance(crossref, CrossrefSource):
            return []
        venues: dict[str, str] = {}
        for context in contexts:
            keys = follow_keys_by_open_id(self._session, [context.open_id]).get(context.open_id)
            if keys is not None:
                venues.update(keys.venue_names)
        group_keys = self._group_keys(chat_id)
        venues.update(group_keys.venue_names)
        if not venues:
            return []
        since = datetime.now(UTC) - timedelta(days=self._settings.member_follow_lookback_days)
        budget = self._settings.member_follow_daily_budget
        collected: list[PaperCandidate] = []
        for name in list(venues.values())[: self._settings.member_follow_max_venues_per_member]:
            if len(collected) >= budget:
                break
            hits = crossref.search_venue(
                name,
                since,
                max_results=min(
                    self._settings.member_follow_max_results_per_venue,
                    budget - len(collected),
                ),
            )
            for candidate in hits:
                candidate.raw["followed_venue"] = True
            collected.extend(hits)
        merged = {(item.source, item.external_id): item for item in collected}
        return dedupe_by_doi(list(merged.values()))[:budget]

    def _update_progress(self, job_id: str, value: int) -> None:
        current = self._session.get(JobRun, job_id)
        if current is not None and current.status == "running":
            current.progress = max(current.progress, min(value, 99))
            self._session.commit()

    def _goal_source(self, name: str) -> PaperSource:
        if name not in self._sources:
            if name == "pubmed":
                self._sources[name] = self._build_pubmed_source()
            elif name == "semantic_scholar":
                self._sources[name] = SemanticScholarSource(
                    api_key=self._settings.semantic_scholar_api_key.get_secret_value()
                )
            else:
                self._sources[name] = CrossrefSource(mailto=self._settings.crossref_mailto)
        return self._sources[name]

    def _adaptive_goal_discovery(
        self,
        goal: str,
        plan: GoalPlan,
        contexts: list[MemberContext],
        limit: int,
        on_progress: Callable[[int], None] | None,
        exclude_identities: set[tuple[str, str]] | None = None,
        exclude_titles: set[str] | None = None,
    ) -> CandidateDiscovery:
        cutoff = datetime.now(UTC) - timedelta(days=plan.lookback_days)
        match = re.search(
            r"(?:\barxiv\s*:\s*|https?://arxiv\.org/(?:abs|pdf)/)"
            r"(\d{4}\.\d{4,5})(v\d+)?\b", goal, re.I,
        )
        reference = match[1] if match else None
        version = (match[2] or "").lower() if match else ""
        identifier = f"{reference}{version}" if reference else ""
        requested_source, exclusive = goal_source_constraint(goal)
        available_sources = (
            (requested_source,) if exclusive and requested_source else ALLOWED_PLAN_SOURCES
        )
        steps: list[dict[str, object]] = []
        failed: list[str] = []
        failure_details: dict[str, dict[str, str]] = {}
        errors: list[str] = []
        sources: list[str] = []
        terms = list(plan.queries)

        def execute(
            step: dict[str, object], source: str, query: str, *, exact: bool = False,
        ) -> list[PaperCandidate]:
            self._check_cancelled()
            sources.append(source)
            step.update(source=source, query=query, failed=False)
            try:
                if exact:
                    paper = self._arxiv.lookup(query)
                    return [from_arxiv_paper(paper)] if paper else []
                if source == "arxiv":
                    relaxed = step.get("stage") == "followup"
                    if relaxed:
                        step["query_mode"] = "all_terms"
                    return [from_arxiv_paper(paper) for paper in self._arxiv.search(
                        [query], limit, lookback_days=plan.lookback_days,
                        **({"relaxed": True} if relaxed else {}),
                    )]
                return self._goal_source(source).search_window(query, cutoff, max_results=limit)
            except (httpx.HTTPError, OSError, RuntimeError, TimeoutError, ValueError) as exc:
                failed.append(source)
                detail = classify_source_failure(
                    source, exc, has_api_key=self._source_has_api_key(source)
                )
                failure_details[source] = detail
                errors.append(f"{source}: {type(exc).__name__}")
                step.update(failed=True, outcome="failed", failure_reason=detail["message"])
                return []

        def screen(
            hits: list[PaperCandidate],
        ) -> tuple[list[PaperCandidate], dict[str, dict[int, int]], list[str], int]:
            if reference:
                exact_items = [
                    p for p in hits
                    if p.source == "arxiv" and p.external_id.split("v", 1)[0] == reference
                    and (not version or p.url.rstrip("/").rsplit("/", 1)[-1] == identifier)
                ]
                # The user's exact reference remains in scope regardless of publication date.
                return exact_items[:1], {}, [], len(hits)
            pool = dedupe_by_doi(
                [p for p in hits if published_since(p, cutoff)]
            )
            if exclude_identities or exclude_titles:
                fresh_pool = [
                    p
                    for p in pool
                    if (p.source, p.external_id) not in (exclude_identities or set())
                    and (
                        not exclude_titles
                        or self._normalized_title_key(p.title) not in exclude_titles
                    )
                ]
                if fresh_pool:
                    pool = fresh_pool
            return self._shortlist_and_screen(
                pool, contexts, limit, lite=len(pool) <= limit, allow_rescue=False,
                on_progress=on_progress,
            )

        primary, query = requested_source or plan.sources[0], plan.queries[0]
        first: dict[str, object] = {"stage": "initial", "action": "search"}
        hits = execute(first, primary, query)
        selected, scores, screen_errors, count = screen(hits)
        first.update(received=len(hits), admitted=len(selected))
        steps.append(first)
        if not selected:
            self._check_cancelled()
            step: dict[str, object] = {"stage": "followup", "action": "stop"}
            steps.append(step)
            hits = []
            if reference and "arxiv" in available_sources:
                step.update(action="lookup_reference", reason="首轮未命中用户指定的 arXiv 编号")
                hits = execute(step, "arxiv", identifier, exact=True)
            elif reference:
                step.update(outcome="stopped", reason="此目标限定了文献源，无法按 arXiv 编号补查")
            else:
                def valid_search(source: str, term: str) -> bool:
                    clean = re.sub(r"[^a-z0-9]+", " ", term.casefold()).strip()
                    original = re.sub(r"[^a-z0-9]+", " ", query.casefold()).strip()
                    return bool(
                        source in available_sources and clean and term.isascii()
                        and not re.search(r"https?://", term, flags=re.I)
                        and (source, clean) != (primary, original)
                    )

                alternatives = [term for term in terms[1:] if valid_search(primary, term)]
                revision = None
                try:
                    revision = self._llm.revise_goal_search({
                        "goal": goal,
                        "first_result": first,
                        "available_sources": available_sources,
                        "alternative_queries": alternatives,
                    })
                except (LlmConfigurationError, LlmUnavailableError, ValueError) as exc:
                    errors.append(f"search_revision: {type(exc).__name__}")
                if revision and revision.action == "stop":
                    step.update(outcome="stopped", reason=revision.reason)
                else:
                    revised_source = (revision.source or primary) if revision else primary
                    revised_query = (revision.query or query) if revision else ""
                    if revision and revision.action == "search" and valid_search(
                        revised_source, revised_query,
                    ):
                        step.update(
                            action="search", reason=revision.reason,
                            model=self._llm.last_call_metadata.get("model")
                            or self._llm.model_in_use(),
                        )
                        hits = execute(step, revised_source, revised_query)
                        terms.append(revised_query)
                    elif alternatives and primary not in failed:
                        step.update(
                            action="search", strategy="planned_query",
                            reason="补查方案不可执行，试用检索计划中的另一条短语",
                        )
                        hits = execute(step, primary, alternatives[0])
                    else:
                        step.update(outcome="rejected", reason="未生成可执行且不同于首轮的补查")
            if "source" in step:
                selected, scores, extra_errors, extra_count = screen(hits)
                screen_errors.extend(extra_errors)
                count += extra_count
                step.update(
                    received=len(hits), admitted=len(selected),
                )
                if not step.get("failed"):
                    step["outcome"] = "matched" if selected else "no_match"
        return CandidateDiscovery(
            candidates=selected, source="goal_plan:" + ",".join(dict.fromkeys(sources)),
            terms=list(dict.fromkeys(terms)), categories=[], screened_count=count,
            screen_scores=scores, errors=tuple(errors + screen_errors),
            failed_sources=tuple(dict.fromkeys(failed)),
            source_failure_details=failure_details,
            search_steps=steps,
        )

    @staticmethod
    def _normalized_title_key(title: str) -> str:
        return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", (title or "").casefold())

    def _discover_from_goal_plan(
        self, goal_plan: GoalPlan, contexts: list[MemberContext], candidate_limit: int,
        on_progress: Callable[[int], None] | None = None,
        retry_sources: list[str] | None = None,
        goal: str = "",
        exclude_identities: set[tuple[str, str]] | None = None,
        exclude_titles: set[str] | None = None,
    ) -> CandidateDiscovery:
        if retry_sources is None and (goal or uses_visual_followup(self._settings)):
            return self._adaptive_goal_discovery(
                goal,
                goal_plan,
                contexts,
                candidate_limit,
                on_progress,
                exclude_identities=exclude_identities,
                exclude_titles=exclude_titles,
            )
        cutoff = datetime.now(UTC) - timedelta(days=goal_plan.lookback_days)
        fetch_pool_target = max(candidate_limit * 2, 16) if not retry_sources else candidate_limit
        per_query_limit = max(6, math.ceil(fetch_pool_target / max(1, len(goal_plan.queries))))
        hits: list[PaperCandidate] = []
        errors: list[str] = []
        failed_sources: set[str] = set()
        fallback_triggered_for: set[str] = set()
        failure_details: dict[str, dict[str, str]] = {}
        executed_sources: list[str] = []
        rss_categories: list[str] = []
        rss_papers: list[PaperCandidate] = []
        fallback_notes: list[str] = []
        sources = list(retry_sources or goal_plan.sources)
        for index, name in enumerate(sources):
            self._check_cancelled()
            if on_progress:
                on_progress(5 + 27 * index // len(sources))
            if name not in ALLOWED_PLAN_SOURCES and name != "arxiv_rss":
                continue
            executed_sources.append(name)
            if name in {"arxiv", "arxiv_rss"}:
                papers = []
                arxiv_failed = False
                if name == "arxiv":
                    try:
                        papers = self._arxiv.search(
                            goal_plan.queries, fetch_pool_target,
                            lookback_days=goal_plan.lookback_days,
                        )
                        if not papers:
                            papers = self._arxiv.search(
                                goal_plan.queries,
                                fetch_pool_target,
                                lookback_days=goal_plan.lookback_days,
                                relaxed=True,
                            )
                    except (httpx.HTTPError, OSError, RuntimeError, TimeoutError) as exc:
                        arxiv_failed = True
                        msg = f"{name}: {exc}"
                        errors.append(msg)
                        failed_sources.add(name)
                        failure_details[name] = classify_source_failure(name, exc)
                hits.extend(from_arxiv_paper(paper) for paper in papers)
                if name == "arxiv_rss" or (not papers and not retry_sources):
                    if name == "arxiv":
                        if arxiv_failed:
                            fallback_triggered_for.add("arxiv")
                        if "crossref" not in sources:
                            sources.append("crossref")
                        note = (
                            f"arXiv 检索失败（{failure_details['arxiv']['message']}），"
                            "已改查 arXiv 公告和 Crossref"
                            if arxiv_failed and "arxiv" in failure_details
                            else "arXiv 检索无匹配结果，已查询 arXiv 公告和 Crossref"
                        )
                        if note not in fallback_notes:
                            fallback_notes.append(note)
                        executed_sources.append("arxiv_rss")
                    try:
                        search_context = MemberContext(
                            member_profile_id=0,
                            open_id="",
                            research_direction="; ".join(goal_plan.queries),
                            keywords=goal_plan.queries,
                        )
                        rss_categories = self._llm.select_arxiv_categories([search_context])
                        rss_papers = [
                            from_arxiv_paper(paper)
                            for paper in self._arxiv_rss.fetch(
                                rss_categories, self._settings.arxiv_rss_max_candidates
                            )
                        ]
                        ranked_rss = sorted(
                            rss_papers, key=lambda p: lexical_score(p, search_context), reverse=True
                        )
                        hits.extend(
                            p for p in ranked_rss[:fetch_pool_target]
                            if lexical_score(p, search_context) > 0
                        )
                    except (JobCancelledError, ScanTimeoutError):
                        raise
                    except (ArxivRssError, ValueError, RuntimeError) as exc:
                        msg = f"arxiv_rss: {exc}"
                        errors.append(msg)
                        failed_sources.add("arxiv_rss")
                        failure_details["arxiv_rss"] = classify_source_failure("arxiv_rss", exc)
                continue
            provider = self._goal_source(name)
            source_hits = 0
            for query in goal_plan.queries:
                self._check_cancelled()
                try:
                    batch = provider.search_window(
                        query, cutoff, max_results=per_query_limit
                    )
                    hits.extend(batch)
                    source_hits += len(batch)
                except (httpx.HTTPError, OSError, RuntimeError, TimeoutError, ValueError) as exc:
                    safe_err = re.sub(r"(api_key=)[^&\s]+", r"\1***", str(exc), flags=re.I)
                    msg = f"{name}: {safe_err}"
                    errors.append(msg)
                    failed_sources.add(name)
                    has_key = self._source_has_api_key(name)
                    failure_details[name] = classify_source_failure(
                        name, exc, has_api_key=has_key
                    )
                    # Rate limits and authorization failures apply to the entire source.
                    if isinstance(exc, httpx.HTTPStatusError) and (
                        exc.response.status_code in (401, 403, 429)
                        or (
                            name == "pubmed"
                            and exc.response.status_code == 400
                            and "api key" in str(exc).casefold()
                        )
                    ):
                        break
            if (
                not retry_sources
                and name == "semantic_scholar"
                and source_hits == 0
                and name in failed_sources
            ):
                fallback_triggered_for.add("semantic_scholar")
                added: list[str] = []
                for backup in ("arxiv", "crossref"):
                    if backup not in sources:
                        sources.append(backup)
                        added.append("arXiv" if backup == "arxiv" else "Crossref")
                s2_msg = failure_details.get("semantic_scholar", {}).get("message")
                if added:
                    s2_note = (
                        f"Semantic Scholar {s2_msg}，已改查 {' 和 '.join(added)}"
                        if s2_msg
                        else f"Semantic Scholar 暂不可用，已改查 {' 和 '.join(added)}"
                    )
                    if s2_note not in fallback_notes:
                        fallback_notes.append(s2_note)
        # Dedupe by DOI and normalized title so cross-source copies (arXiv vs Crossref/S2)
        # do not occupy multiple slots or bypass already-pushed tracking.
        raw_pool = dedupe_by_doi([p for p in hits if published_since(p, cutoff)])
        deduped_pool: list[PaperCandidate] = []
        seen_titles: set[str] = set()
        for candidate in raw_pool:
            tkey = self._normalized_title_key(candidate.title)
            if tkey and len(tkey) >= 12 and tkey in seen_titles:
                continue
            if tkey:
                seen_titles.add(tkey)
            deduped_pool.append(candidate)

        # Exclude already-pushed and recently-rejected papers BEFORE shortlist truncation
        # so fresh papers are never crowded out of the top-K window.
        if exclude_identities or exclude_titles:
            fresh_pool = [
                p
                for p in deduped_pool
                if _goal_targets_paper(goal, p)
                or (
                    (p.source, p.external_id) not in (exclude_identities or set())
                    and (
                        not (tk := self._normalized_title_key(p.title))
                        or len(tk) < 12
                        or tk not in (exclude_titles or set())
                    )
                )
            ]
            # Keep original pool only if every single hit was already pushed and we want
            # accurate "previously_pushed" reporting downstream.
            pool = fresh_pool if fresh_pool else deduped_pool
        else:
            pool = deduped_pool

        # Prefer newer submissions when relevance ties by pre-sorting pool newest-first
        # (stable sort preserves original source order when timestamps tie or are missing).
        pool.sort(
            key=lambda p: p.published_at.timestamp() if p.published_at is not None else 0.0,
            reverse=True,
        )

        # If a failed source triggered an automatic backup that succeeded and delivered
        # candidates, keep failed_sources/errors for transparency and optional retry while
        # recording recovered_sources so routine scans are not falsely marked "partial".
        recovered_sources: tuple[str, ...] = ()
        if not retry_sources and pool and fallback_triggered_for:
            recovered_sources = tuple(sorted(failed_sources & fallback_triggered_for))

        selected, scores, screen_errors, count = self._shortlist_and_screen(
            pool, contexts, candidate_limit,
            lite=self._settings.desktop_managed and len(pool) <= candidate_limit,
            allow_rescue=False, on_progress=on_progress,
        )
        # If LLM screening batch fell back cleanly to lexical shortlist and produced
        # candidates, avoid tainting the whole scan status with a non-fatal screen error.
        reported_screen_errors = [] if selected else list(screen_errors)
        return CandidateDiscovery(
            candidates=selected,
            source="goal_plan:" + ",".join(executed_sources),
            terms=list(goal_plan.queries),
            categories=rss_categories,
            rss_raw_count=len(rss_papers),
            fallback_reason="；".join(fallback_notes) or None,
            errors=tuple(errors + reported_screen_errors),
            failed_sources=tuple(sorted(failed_sources)),
            recovered_sources=recovered_sources,
            source_failure_details=failure_details,
            screen_scores=scores,
            screened_count=count,
        )

    def _discover_candidates(
        self,
        job_kind: str,
        contexts: list[MemberContext],
        query: str | None,
        candidate_limit: int,
        on_progress: Callable[[int], None] | None = None,
        direction_config: dict[str, object] | None = None,
        chat_id: str | None = None,
        goal_plan: GoalPlan | None = None,
        retry_sources: list[str] | None = None,
        goal: str = "",
        exclude_identities: set[tuple[str, str]] | None = None,
        exclude_titles: set[str] | None = None,
    ) -> CandidateDiscovery:
        if goal_plan is not None:
            return self._discover_from_goal_plan(
                goal_plan,
                contexts,
                candidate_limit,
                on_progress,
                retry_sources,
                goal,
                exclude_identities=exclude_identities,
                exclude_titles=exclude_titles,
            )
        config = normalize_direction_config(direction_config)
        if query:
            if on_progress:
                on_progress(3)
            terms = self._llm.normalize_search_query(query)
            if on_progress:
                on_progress(12)
            arxiv_hits = self._arxiv.search(terms, candidate_limit)
            candidates = [from_arxiv_paper(item) for item in arxiv_hits]
            if on_progress:
                on_progress(40)
            return CandidateDiscovery(
                candidates=candidates,
                source="arxiv_search",
                terms=terms,
                categories=[],
            )

        if on_progress:
            on_progress(3)
        categories = categories_from_config(config) or self._llm.select_arxiv_categories(contexts)
        if on_progress:
            on_progress(8)
        lite = job_kind == "continuous_ingest"
        try:
            rss_limit = min(
                self._settings.arxiv_rss_max_candidates,
                max(candidate_limit * 3, 20),
            )
            if job_kind == "feishu_test_digest":
                rss_limit = min(rss_limit, 20)
            elif job_kind == "manual_digest":
                rss_limit = min(rss_limit, 60)
            elif job_kind in _DAILY_DISCOVERY_KINDS:
                rss_limit = min(rss_limit, self._settings.discovery_rss_cap)
            rss_candidates = [
                from_arxiv_paper(item) for item in self._arxiv_rss.fetch(categories, rss_limit)
            ]
            if on_progress:
                on_progress(12)
        except ArxivRssError as exc:
            if on_progress:
                on_progress(15)
            return self._search_fallback(
                contexts,
                categories,
                candidate_limit,
                str(exc),
                direction_config=config,
                lite=lite,
                chat_id=chat_id,
            )

        if not rss_candidates:
            if on_progress:
                on_progress(40)
            return self._search_fallback(
                contexts,
                categories,
                candidate_limit,
                "arXiv RSS returned no new announcements",
                direction_config=config,
                lite=lite,
                chat_id=chat_id,
            )

        if on_progress:
            on_progress(14)
        extra_cap = 15 if lite else 20
        extra_candidates = self._fetch_mixed_extra_candidates(
            contexts, categories, max_results=extra_cap, direction_config=config
        )

        # Clustered member search so minority directions enter the pool without
        # one arXiv call per person.
        per_member_quota = self._settings.discovery_per_member_quota
        backfill_candidates, backfill_terms = self._backfill_member_candidates(
            contexts, per_member_quota, direction_config=config
        )
        follow_candidates = self._fetch_followed_author_candidates(contexts, chat_id)
        follow_venue_candidates = self._fetch_followed_venue_candidates(contexts, chat_id)
        if on_progress:
            on_progress(18)

        merged: dict[tuple[str, str], PaperCandidate] = {
            (item.source, item.external_id): item for item in rss_candidates
        }
        for item in extra_candidates:
            merged[(item.source, item.external_id)] = item
        for item in backfill_candidates:
            merged[(item.source, item.external_id)] = item
        for item in follow_candidates:
            merged[(item.source, item.external_id)] = item
        for item in follow_venue_candidates:
            merged[(item.source, item.external_id)] = item
        pool = dedupe_by_doi(list(merged.values()))
        selected, screen_scores, screening_errors, screened_count = self._shortlist_and_screen(
            pool,
            contexts,
            candidate_limit,
            lite=lite,
            on_progress=on_progress,
        )
        if selected and self._sources:
            self._enrich_candidates(selected)
        if extra_candidates or backfill_candidates or follow_candidates or follow_venue_candidates:
            discovery_source = "multi_source"
        else:
            discovery_source = "arxiv_rss"
        return CandidateDiscovery(
            candidates=selected,
            source=discovery_source,
            terms=backfill_terms,
            categories=categories,
            rss_raw_count=len(rss_candidates),
            screened_count=screened_count,
            errors=tuple(screening_errors),
            screen_scores=screen_scores,
        )

    def _shortlist_and_screen(
        self,
        pool: list[PaperCandidate],
        contexts: list[MemberContext],
        candidate_limit: int,
        *,
        lite: bool,
        on_progress: Callable[[int], None] | None = None,
        allow_rescue: bool = True,
    ) -> tuple[list[PaperCandidate], dict[str, dict[int, int]], list[str], int]:
        shortlist, lexical, zero_hit = select_lexical_shortlist(
            pool,
            contexts,
            min_per_member=self._settings.discovery_min_per_member,
            limit=self._settings.discovery_llm_shortlist_limit,
        )
        if allow_rescue and not lite and zero_hit:
            rescued = self._rescue_zero_hit_members(contexts, zero_hit)
            if rescued:
                merged = {(item.source, item.external_id): item for item in pool}
                for item in rescued:
                    merged[(item.source, item.external_id)] = item
                pool = dedupe_by_doi(list(merged.values()))
                shortlist, lexical, _zero_hit = select_lexical_shortlist(
                    pool,
                    contexts,
                    min_per_member=self._settings.discovery_min_per_member,
                    limit=self._settings.discovery_llm_shortlist_limit,
                )
        member_ids = [context.member_profile_id for context in contexts]
        if lite or not shortlist:
            merged_scores = lexical
            ranked = ranked_from_scores(shortlist, merged_scores)
            errors: list[str] = []
            screened_count = len(ranked)
        else:
            try:
                screening = self._llm.screen_papers(
                    shortlist,
                    contexts,
                    on_batch_complete=(
                        lambda completed, total: (
                            on_progress(18 + int(22 * completed / total)) if on_progress else None
                        )
                    ),
                )
            except (JobCancelledError, ScanTimeoutError):
                raise
            except Exception as exc:
                logger.warning("LLM screening failed; using lexical shortlist: %s", exc)
                screening = PaperScreeningOutcome(
                    ranked=[],
                    errors=[str(exc)],
                    per_member={},
                )
            merged_scores = merge_screen_with_lexical(screening.per_member, lexical)
            if screening.ranked:
                ranked = [
                    (
                        paper,
                        max(merged_scores.get(paper.external_id, {}).values(), default=score),
                        reason,
                    )
                    for paper, score, reason in screening.ranked
                ]
                known = {paper.external_id for paper, _, _ in ranked}
                for paper, score, reason in ranked_from_scores(shortlist, merged_scores):
                    if paper.external_id not in known:
                        ranked.append((paper, score, reason))
                ranked.sort(key=lambda item: item[1], reverse=True)
            else:
                ranked = ranked_from_scores(shortlist, merged_scores)
            errors = list(screening.errors)
            screened_count = len(screening.ranked) or len(ranked)
        selected = select_screened_with_member_quota(
            ranked,
            member_ids=member_ids,
            per_member=merged_scores,
            limit=candidate_limit,
            min_per_member=self._settings.discovery_min_per_member,
            screen_floor=self._settings.discovery_screen_floor,
        )
        selected_scores = {
            paper.external_id: merged_scores.get(paper.external_id, {}) for paper in selected
        }
        return selected, selected_scores, errors, screened_count

    def _search_fallback(
        self,
        contexts: list[MemberContext],
        categories: list[str],
        candidate_limit: int,
        reason: str,
        direction_config: dict[str, object] | None = None,
        lite: bool = False,
        chat_id: str | None = None,
    ) -> CandidateDiscovery:
        """Fallback when RSS fails: clustered search + optional extras, then screen."""
        config = normalize_direction_config(direction_config)
        per_member_quota = max(
            self._settings.discovery_per_member_quota,
            max(1, candidate_limit // max(len(contexts), 1)),
        )
        backfill_candidates, terms = self._backfill_member_candidates(
            contexts, per_member_quota, direction_config=config
        )
        extra_cap = 15 if lite else min(20, candidate_limit)
        extra_candidates = self._fetch_mixed_extra_candidates(
            contexts,
            categories,
            max_results=extra_cap,
            direction_config=config,
        )
        follow_candidates = self._fetch_followed_author_candidates(contexts, chat_id)
        follow_venue_candidates = self._fetch_followed_venue_candidates(contexts, chat_id)
        merged: dict[tuple[str, str], PaperCandidate] = {}
        for item in backfill_candidates:
            merged[(item.source, item.external_id)] = item
        for item in extra_candidates:
            merged[(item.source, item.external_id)] = item
        for item in follow_candidates:
            merged[(item.source, item.external_id)] = item
        for item in follow_venue_candidates:
            merged[(item.source, item.external_id)] = item
        pool = dedupe_by_doi(list(merged.values()))
        if not pool:
            try:
                terms = self._llm.generate_search_terms(contexts)
                pool = [
                    from_arxiv_paper(item) for item in self._arxiv.search(terms, candidate_limit)
                ]
            except Exception as exc:
                raise RuntimeError(f"{reason}; fallback search failed: {exc}") from exc
            return CandidateDiscovery(
                candidates=pool[:candidate_limit],
                source="arxiv_search_fallback",
                terms=terms,
                categories=categories,
                fallback_reason=reason,
            )

        selected, screen_scores, errors, screened_count = self._shortlist_and_screen(
            pool,
            contexts,
            candidate_limit,
            lite=lite,
        )
        if selected and self._sources:
            self._enrich_candidates(selected)
        return CandidateDiscovery(
            candidates=selected,
            source="arxiv_search_fallback",
            terms=terms,
            categories=categories,
            screened_count=screened_count,
            fallback_reason=reason,
            errors=tuple(errors),
            screen_scores=screen_scores,
        )

    def _persist_paper(self, paper: PaperCandidate) -> Paper:
        if self._settings.paper_discovery_enabled:
            from app.services.paper_ingestion import persist_candidate

            return persist_candidate(self._session, paper)
        published_at = paper.published_at or datetime.now(UTC)
        statement = (
            insert(Paper)
            .values(
                source=paper.source,
                external_id=paper.external_id,
                title=paper.title,
                abstract=paper.abstract,
                authors=paper.authors,
                authors_norm=normalize_authors(paper.authors),
                venue_key=extract_venue_key(paper.raw),
                url=paper.url,
                pdf_url=paper.pdf_url,
                doi=paper.doi,
                categories=paper.categories,
                published_at=published_at,
                raw=paper.raw,
            )
            .on_conflict_do_update(
                constraint="uq_paper_source_external",
                set_={
                    "title": paper.title,
                    "abstract": paper.abstract,
                    "authors": paper.authors,
                    "authors_norm": normalize_authors(paper.authors),
                    "venue_key": func.coalesce(extract_venue_key(paper.raw), Paper.venue_key),
                    "url": paper.url,
                    "pdf_url": paper.pdf_url,
                    "doi": paper.doi,
                    "categories": paper.categories,
                    "published_at": published_at,
                    "raw": paper.raw,
                },
            )
            .returning(Paper.id)
        )
        paper_id = self._session.scalar(statement)
        if paper_id is None:
            raise RuntimeError("Paper upsert did not return an ID")
        record = self._session.get(Paper, paper_id)
        if record is None:
            raise RuntimeError("Paper could not be loaded after upsert")
        if paper.doi and not record.doi:
            record.doi = paper.doi
        return record

    def _resolve_direction_aliases(
        self,
        direction: DirectionContext,
        title: str,
        abstract: str,
    ) -> dict[str, list[str]]:
        """Merge persisted term_aliases with cached offline translations for unmapped CJK terms."""
        from app.services.text_grounding import concise_direction_terms, is_term_checkable

        aliases: dict[str, list[str]] = {
            k: list(v) for k, v in (direction.term_aliases or {}).items() if v
        }
        if re.search(r"[\u3400-\u9fff]", f"{title}\n{abstract}"):
            return aliases
        terms = concise_direction_terms(direction.keywords, direction.methods, direction.tasks)
        unmapped_cjk = [
            t
            for t in terms
            if re.search(r"[\u3400-\u9fff]", t) and not is_term_checkable(t, term_aliases=aliases)
        ]
        if unmapped_cjk and hasattr(self._llm, "translate_direction_terms"):
            try:
                translated = self._llm.translate_direction_terms(
                    unmapped_cjk,
                    direction_name=direction.name or "",
                    direction_overview=direction.overview or direction.matching_summary,
                )
                if isinstance(translated, dict):
                    aliases.update(translated)
            except (JobCancelledError, ScanTimeoutError):
                raise
            except Exception:  # noqa: BLE001 - conservative fallback when translator unavailable
                pass
        return aliases

    def _persist_analysis(
        self,
        paper: Paper,
        analysis: PaperAnalysis,
        eligible_profiles: list[MemberProfile],
        query: str | None,
        requester_open_id: str | None,
        contexts: list[MemberContext] | None = None,
        chat_id: str | None = None,
        evaluate_decisions: bool = False,
        profile_version: str = "",
        constraints_version: str = "",
        decision_outcomes: dict[str, int] | None = None,
        allow_deep: bool = True,
        delivery_direction_ids: set[int] | None = None,
        evidence_goal: str = "",
        precomputed_visual: dict[str, Any] | None = None,
    ) -> list[int]:
        from app.services.recommendation_text import (
            compose_recommendation_reason,
            ensure_paper_summary,
            sanitize_core_method,
            truncate_at_sentence_boundary,
        )
        from app.services.text_grounding import concise_direction_terms

        analysis_model = (
            self._settings.minicpm_text_model if self._settings.llm_provider == "ollama"
            else self._settings.openai_model
        )
        all_ctx_terms = [
            term
            for ctx in (contexts or [])
            for d in ctx.directions
            for term in concise_direction_terms(d.keywords, d.methods, d.tasks)
        ]
        all_ctx_aliases: dict[str, list[str]] = {}
        resolved_by_dir: dict[tuple[int, int], dict[str, list[str]]] = {}
        for ctx in contexts or []:
            for d in ctx.directions:
                resolved = self._resolve_direction_aliases(d, paper.title, paper.abstract)
                resolved_by_dir[(d.direction_id, d.version_id)] = resolved
                all_ctx_aliases.update(resolved)
        clean_summary_zh = ensure_paper_summary(
            analysis.summary_zh,
            title=paper.title,
            abstract=paper.abstract,
            direction_terms=all_ctx_terms or None,
            term_aliases=all_ctx_aliases or None,
        )
        clean_method = sanitize_core_method(
            analysis.method,
            title=paper.title,
            abstract=paper.abstract,
            direction_terms=all_ctx_terms or None,
            term_aliases=all_ctx_aliases or None,
        )
        summary_statement = (
            insert(PaperSummary)
            .values(
                paper_id=paper.id,
                summary_zh=clean_summary_zh,
                contributions=analysis.contributions,
                method=clean_method,
                limitations=analysis.limitations,
                keywords=analysis.keywords,
                model=analysis_model,
            )
            .on_conflict_do_update(
                index_elements=[PaperSummary.paper_id],
                set_={
                    "summary_zh": clean_summary_zh,
                    "contributions": analysis.contributions,
                    "method": clean_method,
                    "limitations": analysis.limitations,
                    "keywords": analysis.keywords,
                    "model": analysis_model,
                    "created_at": func.now(),
                },
            )
        )
        self._session.execute(summary_statement)

        profiles_by_id = {profile.id: profile for profile in eligible_profiles}
        assessments = {match.member_profile_id: match for match in analysis.matches}
        contexts_by_profile = {context.member_profile_id: context for context in (contexts or [])}
        direction_hits_by_profile: dict[int, list[tuple[DirectionContext, Any]]] = {}
        haystack = f"{paper.title}\n{paper.abstract}".casefold()
        source_prefs = (
            paper_source_prefs_by_open_id(
                self._session, [profile.open_id for profile in eligible_profiles]
            )
            if self._settings.member_source_prefs_enabled
            else {}
        )
        qualifying_profile_ids: list[int] = []
        match_values: list[dict[str, Any]] = []
        for profile_id, profile in profiles_by_id.items():
            if self._settings.member_source_prefs_enabled and not paper_source_allowed(
                source_prefs.get(profile.open_id), paper.source
            ):
                continue
            assessment = assessments.get(profile_id)
            score = assessment.score if assessment else 0
            reason = (
                truncate_at_sentence_boundary(assessment.reason, 420)
                if assessment
                else "模型未判定为相关"
            )
            matched_keywords = assessment.matched_keywords if assessment else []
            match_type = MATCH_TYPE_PRECISE
            context = contexts_by_profile.get(profile_id)
            if context is not None:
                from app.services.combined_recommendations import fingerprint

                self._session.refresh(profile)
                current_context = scan_direction_context(
                    to_member_context(profile, self._session, self._settings),
                    delivery_direction_ids,
                )
                if fingerprint(context) != fingerprint(current_context):
                    continue
            if context is None:
                context = to_member_context(profile, self._session, self._settings)
            direction_hits_by_profile[profile_id] = []
            if (
                context is not None
                and context.directions
                and assessment is not None
                and assessment.direction_hits
            ):
                known = {item.direction_id: item for item in context.directions}
                kept: list[tuple[DirectionContext, Any]] = []
                for hit in assessment.direction_hits:
                    direction = known.get(hit.direction_id)
                    if direction is None or hit.direction_version_id != direction.version_id:
                        continue
                    # Direction-level exclusions only invalidate this direction;
                    # a global negative keyword was already filtered upstream.
                    if any(
                        topic.strip() and topic.casefold() in haystack
                        for topic in direction.excluded_topics
                    ):
                        continue
                    kept.append((direction, hit))
                direction_hits_by_profile[profile_id] = kept
                if kept:
                    best_direction, best_hit = max(kept, key=lambda pair: pair[1].score)
                    score = best_hit.score
                    matched_keywords = list(best_hit.hit_concepts)[:12]
                    reason = compose_recommendation_reason(
                        paper_summary=clean_summary_zh,
                        match_detail=best_hit.reason or "",
                        direction_name=best_direction.name or "已确认方向",
                        hit_concepts=matched_keywords,
                        direction_terms=concise_direction_terms(
                            best_direction.keywords,
                            best_direction.methods,
                            best_direction.tasks,
                        ),
                        extra_direction_count=len(kept) - 1,
                        title=paper.title,
                        abstract=paper.abstract,
                        direction_context_text=" ".join(
                            [
                                best_direction.name,
                                best_direction.overview,
                                best_direction.matching_summary,
                                *best_direction.keywords,
                                *best_direction.methods,
                                *best_direction.tasks,
                            ]
                        ),
                        term_aliases=(
                            resolved_by_dir.get(
                                (best_direction.direction_id, best_direction.version_id)
                            )
                            or best_direction.term_aliases
                            or None
                        ),
                        paper_method=clean_method,
                    )
                else:
                    score = 0
                    reason = "与已确认方向的排除范围或关注范围不符"
                    matched_keywords = []
                    # Never let explore / group_popular pick this back up.
                    match_type = MATCH_TYPE_EXCLUDED
            elif context is not None and context.directions and assessment is not None:
                # Missing direction evidence is not a legacy match. Do not turn
                # one direction's local exclusion into a global blacklist, or
                # retain an unverifiable score without a version snapshot.
                score = 0
                reason = "本次匹配未提供可核对的方向依据"
                matched_keywords = []
                match_type = MATCH_TYPE_EXCLUDED
                direction_hits_by_profile[profile_id] = []
            combined_evidence: dict[str, Any] = {}
            if context is not None:
                from app.services.combined_recommendations import combine
                from app.services.profile_learning import build_context_keywords

                personal_score = (
                    score
                    if context.directions
                    else (
                        (
                            assessment.personal_score
                            if assessment.personal_score is not None
                            else (0 if context.lab_directions else assessment.score)
                        )
                        if assessment
                        else 0
                    )
                )
                score, reason, combined_evidence = combine(
                    context,
                    assessment,
                    haystack,
                    self._settings.recommendation_threshold,
                    personal_score=personal_score,
                    personal_reason=reason
                    if context.directions
                    else (assessment.personal_reason if assessment else ""),
                )
                _, _, negatives = build_context_keywords(profile)
                if any(n.strip() and n.casefold() in haystack for n in negatives):
                    score, match_type = 0, MATCH_TYPE_EXCLUDED
                    combined_evidence["personal_score"] = 0
                    combined_evidence["lab_hits"] = []
                elif score >= self._settings.recommendation_threshold:
                    match_type = MATCH_TYPE_PRECISE
            raw_score = score
            combined_evidence.update(
                relevance_policy_version=RELEVANCE_POLICY_VERSION,
                raw_relevance_score=raw_score,
                paper_input_hash=paper_input_hash(paper),
                **({"constraints_version": constraints_version} if constraints_version else {}),
                **(
                    {"delivery_direction_ids": sorted(delivery_direction_ids)}
                    if delivery_direction_ids
                    else {}
                ),
            )
            if (
                self._settings.member_follows_enabled
                and raw_score >= relevance_threshold(self._settings)
                and match_type != MATCH_TYPE_EXCLUDED
                and not (query and requester_open_id == profile.open_id)
            ):
                follow_keys = merge_follow_keys(
                    follow_keys_by_open_id(self._session, [profile.open_id]).get(profile.open_id),
                    self._group_keys(chat_id),
                )
                if follow_keys.author_keys or follow_keys.venue_keys:
                    (
                        score,
                        reason,
                        matched_keywords,
                        combined_evidence,
                        follow_hit,
                    ) = apply_follow_boost(
                        paper,
                        follow_keys,
                        score=score,
                        reason=reason,
                        matched_keywords=matched_keywords,
                        combined_evidence=combined_evidence,
                    )
                    if follow_hit:
                        match_type = (
                            MATCH_TYPE_PRECISE
                            if score >= self._settings.recommendation_threshold
                            else MATCH_TYPE_FOLLOW
                        )
            if query and requester_open_id == profile.open_id:
                score = 100
                combined_evidence["explicit_query"] = query
                reason = f"你主动搜索了“{query}”"
                matched_keywords = [query]
                # An explicit query keeps its original meaning (§3.7).
                match_type = MATCH_TYPE_PRECISE
            combined_evidence["ranking_boost"] = score - raw_score
            deliverable = True
            if (
                evaluate_decisions
                and match_type != MATCH_TYPE_EXCLUDED
                and raw_score >= relevance_threshold(self._settings)
            ):
                from app.services.radar_scan import build_profile_input_snapshot

                actual_version = (
                    build_profile_input_snapshot(self._session, profile.open_id)[
                        "constraints_version"
                    ]
                    if constraints_version
                    else None
                )
                wanted_table = re.search(
                    r"(?:\btable\s*|表\s*)(\d{1,3}[a-z]?)(?![a-z0-9])", evidence_goal, re.I,
                )
                decision_kwargs: dict[str, Any] = {}
                if wanted_table:
                    decision_kwargs["requested_table"] = wanted_table[1]
                    decision_kwargs["evidence_focus"] = evidence_goal
                targeted_reeval = _goal_targets_paper(evidence_goal, paper)
                snapshot = evaluate_paper_decision(
                    self._llm,
                    paper=paper,
                    profile=profile,
                    raw_relevance=raw_score,
                    summary_zh=clean_summary_zh,
                    core_method=clean_method,
                    key_results=analysis.contributions,
                    reason=reason,
                    profile_version=profile_version,
                    actual_profile_version=actual_version,
                    expected_constraints_version=constraints_version,
                    settings=self._settings,
                    load_pdf=partial(personal_pdf, self._session, paper, self._settings),
                    confirmed_directions=[d.model_dump() for d in context.directions],
                    allow_deep=allow_deep,
                    precomputed_visual=precomputed_visual,
                    **decision_kwargs,
                    withdrawn=bool((paper.raw or {}).get("withdrawn")),
                    duplicate=False
                    if targeted_reeval
                    else bool(
                        self._session.scalar(
                            select(MemberRecommendation.id)
                            .where(
                                MemberRecommendation.paper_id == paper.id,
                                MemberRecommendation.member_profile_id == profile.id,
                                MemberRecommendation.chat_id == chat_id,
                                MemberRecommendation.status == "pushed",
                            )
                            .limit(1)
                        )
                    ),
                )
                if snapshot["deliverable"] and snapshot["decision"]["tier"] == "must_read":
                    snapshot["local_note_html"], snapshot["note_version"] = render_child_note_html(
                        paper, None, snapshot
                    )
                combined_evidence["decision_snapshot"] = snapshot
                if decision_outcomes is not None and snapshot.get("vision_retryable"):
                    decision_outcomes["vision_unavailable"] = (
                        decision_outcomes.get("vision_unavailable", 0) + 1
                    )
                if decision_outcomes is not None and snapshot.get("model_degraded"):
                    decision_outcomes["model_degraded"] = (
                        decision_outcomes.get("model_degraded", 0) + 1
                    )
                if decision_outcomes is not None and wanted_table and (
                    not snapshot["deliverable"] or snapshot["decision"]["tier"] != "must_read"
                ):
                    decision_outcomes["table_target_unconfirmed"] = (
                        decision_outcomes.get("table_target_unconfirmed", 0) + 1
                    )
                deliverable = snapshot["deliverable"]
            match_values.append(
                {
                    "paper_id": paper.id,
                    "member_profile_id": profile_id,
                    "evidence_chat_id": chat_id,
                    "score": score,
                    "reason": reason,
                    "matched_keywords": matched_keywords,
                    "match_type": match_type,
                    "combined_evidence": combined_evidence,
                }
            )
            if deliverable and (
                raw_score >= relevance_threshold(self._settings)
                or (query and requester_open_id == profile.open_id)
            ):
                qualifying_profile_ids.append(profile_id)
        if match_values:
            bulk_match = (
                insert(PaperMatch)
                .values(match_values)
                .on_conflict_do_update(
                    constraint="uq_paper_member_match",
                    set_={
                        "score": insert(PaperMatch).excluded.score,
                        "evidence_chat_id": insert(PaperMatch).excluded.evidence_chat_id,
                        "reason": insert(PaperMatch).excluded.reason,
                        "matched_keywords": insert(PaperMatch).excluded.matched_keywords,
                        "match_type": insert(PaperMatch).excluded.match_type,
                        "combined_evidence": insert(PaperMatch).excluded.combined_evidence,
                        "created_at": func.now(),
                    },
                )
            )
            self._session.execute(bulk_match)
        self._persist_match_directions(paper, direction_hits_by_profile)
        reassessed_ids = [value["member_profile_id"] for value in match_values]
        for pending in self._session.scalars(
            select(MemberRecommendation).where(
                MemberRecommendation.paper_id == paper.id,
                MemberRecommendation.member_profile_id.in_(reassessed_ids),
                MemberRecommendation.status == "skipped",
                MemberRecommendation.combined_evidence["relevance_recheck_pending"]
                .as_boolean()
                .is_(True),
            )
        ):
            pending.combined_evidence = {
                **pending.combined_evidence,
                "relevance_recheck_pending": False,
                "relevance_rechecked_policy": RELEVANCE_POLICY_VERSION,
            }
        review_requester = (
            requester_open_id
            if query
            and any(
                profile.enabled
                and profile.open_id == requester_open_id
                and profile.id in reassessed_ids
                for profile in eligible_profiles
            )
            else None
        )
        if self._settings.paper_review_enabled and (
            review_requester is not None
            or has_relevant_member(self._session, paper, self._settings)
        ):
            from app.services.paper_reviews import enqueue_review

            enqueue_review(self._session, paper, self._settings, requested_by=review_requester)
        return qualifying_profile_ids

    def _persist_match_directions(
        self,
        paper: Paper,
        hits_by_profile: dict[int, list[tuple[DirectionContext, Any]]],
    ) -> None:
        """Store per-direction evidence; re-analysis replaces old snapshots."""
        if not hits_by_profile:
            return
        rows = self._session.execute(
            select(PaperMatch.member_profile_id, PaperMatch.id).where(
                PaperMatch.paper_id == paper.id,
                PaperMatch.member_profile_id.in_(list(hits_by_profile)),
            )
        ).all()
        match_id_by_profile = {int(profile_id): int(match_id) for profile_id, match_id in rows}
        match_ids = list(match_id_by_profile.values())
        if match_ids:
            self._session.execute(
                delete(PaperMatchDirection).where(PaperMatchDirection.match_id.in_(match_ids))
            )
        values: list[dict[str, Any]] = []
        for profile_id, pairs in hits_by_profile.items():
            match_id = match_id_by_profile.get(profile_id)
            if match_id is None:
                continue
            for direction, hit in pairs:
                values.append(
                    {
                        "match_id": match_id,
                        "direction_id": direction.direction_id,
                        "direction_version_id": direction.version_id,
                        "direction_name": direction.name[:100],
                        "score": int(hit.score),
                        "hit_concepts": list(hit.hit_concepts)[:8],
                        "reason": hit.reason[:500],
                    }
                )
        if values:
            self._session.execute(insert(PaperMatchDirection).values(values))

    def discover_personalized(self, job: JobRun) -> list[int]:
        self._check_cancelled()
        if job.chat_id:
            if self._settings.single_user_mode != (job.chat_id == LOCAL_CHAT):
                raise ValueError("Personalized digest target is outside the delivery scope")
            chat = self._session.scalar(select(FeishuChat).where(FeishuChat.chat_id == job.chat_id))
            if chat is None:
                raise ValueError(f"Personalized digest target chat {job.chat_id} does not exist")
            if not chat.enabled:
                raise ValueError(
                    f"Personalized digest target chat '{chat.chat_name or job.chat_id}' is disabled"
                )
        else:
            chats = self._resolve_chats(None)
            if len(chats) != 1:
                raise ValueError(
                    "Personalized jobs require exactly one enabled Feishu chat "
                    f"(found {len(chats)})"
                )
            chat = chats[0]
        profiles = personalized_profiles_for_job(
            [
                profile
                for profile in self._profiles_for_chat(chat.chat_id)
                if _profile_has_content(profile, self._session, self._settings)
            ],
            job.parameters,
        )
        if job.parameters.get("member_profile_id") is not None and not profiles:
            raise ValueError(
                "Target member is disabled, missing a profile, or belongs to another chat"
            )
        digest_date = job.digest_date or datetime.now(ZoneInfo(chat.timezone)).date()
        job.digest_date = digest_date
        mark_job_running(job)
        initialize_digest_runs(self._session, job, profiles, digest_date, self._settings)
        self._session.commit()
        if not profiles:
            job.result = {
                "chats": {
                    chat.chat_id: {
                        "paper_ids": [],
                        "reason": "no_profiles",
                        "personalized": True,
                        "coverage": {
                            "eligible_members": 0,
                            "covered_members": 0,
                            "no_match_members": 0,
                            "failed_members": 0,
                            "unique_papers": 0,
                        },
                    }
                },
                "candidates": 0,
                "prepared": 0,
            }
            self._session.commit()
            return []

        contexts = [
            to_member_context(profile, self._session, self._settings) for profile in profiles
        ]
        coverage_target = len(profiles) * self._settings.discovery_per_member_quota
        candidate_limit = min(
            self._settings.arxiv_max_candidates,
            max(self._settings.daily_max_papers, coverage_target),
        )
        max_override = job.parameters.get("max_candidates")
        if (
            isinstance(max_override, int)
            and not isinstance(max_override, bool)
            and max_override > 0
        ):
            candidate_limit = min(candidate_limit, max_override)
        if job.kind == "continuous_ingest":
            candidate_limit = min(candidate_limit, self._settings.ingest_max_candidates)
        discovery = self._discover_candidates(
            job.kind,
            contexts,
            None,
            candidate_limit,
            on_progress=lambda value: self._update_progress(job.id, value),
            direction_config=chat.direction_config
            if isinstance(chat.direction_config, dict)
            else {},
            chat_id=chat.chat_id,
        )
        paper_ids: list[int] = []
        screen_by_paper: dict[str, dict[str, int]] = {}
        for candidate in discovery.candidates:
            paper = self._persist_paper(candidate)
            paper_ids.append(paper.id)
            raw_scores = discovery.screen_scores.get(candidate.external_id) or {}
            screen_by_paper[str(paper.id)] = {
                str(key): int(value) for key, value in raw_scores.items()
            }
            existing = self._session.scalar(
                select(JobPaper).where(
                    JobPaper.job_id == job.id,
                    JobPaper.paper_id == paper.id,
                )
            )
            if existing is None:
                self._session.add(JobPaper(job_id=job.id, paper_id=paper.id))
        job.progress = 40
        job.result = {
            "chats": {
                chat.chat_id: {
                    "candidate_paper_ids": paper_ids,
                    "paper_ids": [],
                    "terms": discovery.terms,
                    "categories": discovery.categories,
                    "candidates": len(paper_ids),
                    "candidate_source": discovery.source,
                    "rss_raw_count": discovery.rss_raw_count,
                    "screened_count": discovery.screened_count,
                    "fallback_reason": discovery.fallback_reason,
                    "personalized": True,
                }
            },
            "candidates": len(paper_ids),
            "prepared": 0,
            "candidate_source": discovery.source,
            "selected_categories": discovery.categories,
            "rss_raw_count": discovery.rss_raw_count,
            "screened_count": discovery.screened_count,
            "fallback_reason": discovery.fallback_reason,
            "errors": list(discovery.errors),
            "personalized_digest_mode": "enabled",
            "screen_member_scores": screen_by_paper,
        }
        self._session.commit()
        return paper_ids

    def _papers_needing_analysis(
        self,
        paper_ids: list[int],
        profile_ids: list[int],
    ) -> list[int]:
        """Return papers missing a summary or missing matches for some active members."""
        if not paper_ids:
            return []
        if not profile_ids:
            return paper_ids

        summarized = set(
            self._session.scalars(
                select(PaperSummary.paper_id).where(PaperSummary.paper_id.in_(paper_ids))
            )
        )
        match_rows = list(
            self._session.execute(
                select(PaperMatch.paper_id, PaperMatch.member_profile_id).where(
                    PaperMatch.paper_id.in_(paper_ids),
                    PaperMatch.member_profile_id.in_(profile_ids),
                )
            )
        )
        matched: dict[int, set[int]] = {}
        for paper_id, member_id in match_rows:
            matched.setdefault(int(paper_id), set()).add(int(member_id))

        if matched:
            from app.services.combined_recommendations import fingerprint

            current_profiles = list(
                self._session.scalars(
                    select(MemberProfile).where(MemberProfile.id.in_(profile_ids))
                )
            )
            hashes = {
                p.id: fingerprint(to_member_context(p, self._session, self._settings))
                for p in current_profiles
            }
            paper_hashes = {
                paper.id: paper_input_hash(paper)
                for paper in self._session.scalars(
                    select(Paper)
                    .where(Paper.id.in_(paper_ids))
                    .execution_options(populate_existing=True)
                )
            }
            snapshots = list(
                self._session.scalars(
                    select(PaperMatch).where(
                        PaperMatch.paper_id.in_(paper_ids),
                        PaperMatch.member_profile_id.in_(profile_ids),
                    )
                )
            )
            for match in snapshots:
                snapshot = match.combined_evidence or {}
                if (
                    snapshot.get("context_hash") != hashes.get(match.member_profile_id)
                    or snapshot.get("relevance_policy_version") != RELEVANCE_POLICY_VERSION
                    or "personal_score" not in snapshot
                    or snapshot.get("paper_input_hash") != paper_hashes.get(match.paper_id)
                ):
                    matched.get(match.paper_id, set()).discard(match.member_profile_id)
        profile_set = set(profile_ids)
        need: list[int] = []
        for paper_id in paper_ids:
            if paper_id not in summarized:
                need.append(paper_id)
                continue
            covered = matched.get(paper_id, set())
            if not profile_set.issubset(covered):
                need.append(paper_id)
        return need

    def discover_continuous_ingest(self, job: JobRun) -> list[int]:
        """Discover + persist candidates; return paper_ids that still need LLM analysis."""
        paper_ids = self.discover_personalized(job)
        chats_value = job.result.get("chats", {})
        chats_payload = cast(dict[str, Any], chats_value) if isinstance(chats_value, dict) else {}
        chat_id = job.chat_id or ""
        chat_payload = cast(dict[str, Any], chats_payload.get(chat_id, {}))

        profiles = [
            profile
            for profile in self._profiles_for_chat(chat_id)
            if _profile_has_content(profile, self._session, self._settings)
        ]
        profiles = personalized_profiles_for_job(profiles, job.parameters)
        profile_ids = [profile.id for profile in profiles]
        recheck_ids = list(
            self._session.scalars(
                select(MemberRecommendation.paper_id)
                .where(
                    MemberRecommendation.chat_id == chat_id,
                    MemberRecommendation.member_profile_id.in_(profile_ids),
                    MemberRecommendation.status == "skipped",
                    MemberRecommendation.combined_evidence["relevance_recheck_pending"]
                    .as_boolean()
                    .is_(True),
                )
                .distinct()
                .order_by(MemberRecommendation.paper_id)
                .limit(self._settings.ingest_max_analyze)
            )
        )
        paper_ids = list(dict.fromkeys([*recheck_ids, *paper_ids]))
        for paper_id in recheck_ids:
            existing_job_paper_id = self._session.scalar(
                select(JobPaper.id).where(JobPaper.job_id == job.id, JobPaper.paper_id == paper_id)
            )
            if existing_job_paper_id is None:
                self._session.add(JobPaper(job_id=job.id, paper_id=paper_id))
        self._session.flush()
        analyze_ids = list(
            dict.fromkeys([*recheck_ids, *self._papers_needing_analysis(paper_ids, profile_ids)])
        )

        # Cap analysis work per ingest cycle (cost control).
        max_analyze = self._settings.ingest_max_analyze
        analyze_ids = analyze_ids[:max_analyze]

        chat_payload = {
            **chat_payload,
            "candidate_paper_ids": paper_ids,
            "analyze_paper_ids": analyze_ids,
            "skipped_already_scored": max(0, len(paper_ids) - len(analyze_ids)),
            "continuous_ingest": True,
        }
        job.result = {
            **job.result,
            "chats": {chat_id: chat_payload} if chat_id else job.result.get("chats", {}),
            "continuous_ingest": True,
            "analyze_count": len(analyze_ids),
            "candidate_count": len(paper_ids),
            "relevance_recheck_paper_ids": recheck_ids,
        }
        # Only enqueue JobPaper rows that will be analyzed (discover already added all).
        for paper_id in paper_ids:
            if paper_id in analyze_ids:
                continue
            existing = self._session.scalar(
                select(JobPaper).where(JobPaper.job_id == job.id, JobPaper.paper_id == paper_id)
            )
            if existing is not None and existing.status == "pending":
                existing.status = "skipped"
                existing.finished_at = datetime.now(UTC)
        self._session.commit()
        return analyze_ids

    def _block_recommendation(
        self, recommendation: MemberRecommendation, reason: str, *, recheck: bool = False
    ) -> None:
        if recommendation.status != "selected":
            return
        from app.services.paper_classics import release_classic

        recommendation.status = "skipped"
        recommendation.combined_evidence = {
            **(recommendation.combined_evidence or {}),
            "delivery_blocked_reason": reason,
            "relevance_recheck_pending": recheck,
        }
        if recommendation.content_lane == "classic":
            release_classic(self._session, recommendation)

    @staticmethod
    def _is_requested_search(job: JobRun | None, open_id: str) -> bool:
        if job is None:
            return False
        parameters = job.parameters or {}
        return bool(parameters.get("query")) and parameters.get("requester_open_id") == open_id

    def _refresh_delivery_items(
        self,
        chat_id: str,
        items: list[DigestItem],
        *,
        job: JobRun | None = None,
        realtime: bool = False,
    ) -> list[DigestItem]:
        from app.services.direction_evidence import delivery_allowed, evidence_for_matches
        from app.services.paper_reviews import current_review

        self._session.flush()
        self._session.expire_all()
        refreshed = []
        for item in items:
            paper = self._session.get(Paper, item.paper_id)
            if paper is None:
                continue
            review = current_review(self._session, paper, self._settings)
            members = []
            for member in item.members:
                profile = self._session.scalar(
                    select(MemberProfile).where(MemberProfile.open_id == member.open_id)
                )
                if profile is None:
                    continue
                recommendation = (
                    self._session.scalar(
                        select(MemberRecommendation).where(
                            MemberRecommendation.job_id == job.id,
                            MemberRecommendation.paper_id == paper.id,
                            MemberRecommendation.chat_id == chat_id,
                            MemberRecommendation.member_profile_id == profile.id,
                        )
                    )
                    if job is not None
                    else None
                )
                chats = (job.result or {}).get("chats", {}) if job is not None else {}
                chat_payload = chats.get(chat_id, {}) if isinstance(chats, dict) else {}
                requires_recommendation = item.is_classic or (
                    isinstance(chat_payload, dict) and chat_payload.get("personalized") is True
                )
                if requires_recommendation and (
                    recommendation is None or recommendation.status != "selected"
                ):
                    continue
                match = self._session.scalar(
                    select(PaperMatch).where(
                        PaperMatch.paper_id == paper.id,
                        PaperMatch.member_profile_id == profile.id,
                    )
                )
                if match is None:
                    continue
                evidence = (
                    recommendation.direction_evidence
                    if recommendation is not None
                    else evidence_for_matches(self._session, [match]).get(match.id, [])
                )
                combined = (
                    recommendation.combined_evidence
                    if recommendation is not None
                    else match.combined_evidence
                )
                threshold = relevance_threshold(self._settings, realtime=realtime)
                score = recommendation.score if recommendation is not None else match.score
                explicit_request = self._is_requested_search(job, profile.open_id)
                ok, blocked_reason, needs_recheck = relevance_check(
                    self._session, self._settings, profile, paper, evidence, combined, threshold
                )
                if not explicit_request and not ok:
                    if recommendation is not None:
                        self._block_recommendation(
                            recommendation, blocked_reason, recheck=needs_recheck
                        )
                    continue
                if delivery_allowed(
                    self._session,
                    self._settings,
                    profile,
                    paper,
                    evidence,
                    threshold=threshold,
                    explicit_request=explicit_request,
                    combined_evidence=combined,
                    chat_id=chat_id,
                ):
                    if recommendation is not None and review is not None:
                        recommendation.review_id = review.id
                    members.append(
                        replace(
                            member,
                            score=score,
                            reason=member.reason
                            if explicit_request
                            else current_reason(
                                self._session,
                                self._settings,
                                profile,
                                f"{paper.title}\n{paper.abstract}",
                                combined,
                                member.reason,
                                threshold,
                            ),
                        )
                    )
            if item.is_classic and job is not None:
                from app.services.paper_classics import release_classic

                stale_recommendations = self._session.scalars(
                    select(MemberRecommendation)
                    .join(MemberProfile, MemberProfile.id == MemberRecommendation.member_profile_id)
                    .where(
                        MemberRecommendation.job_id == job.id,
                        MemberRecommendation.chat_id == chat_id,
                        MemberRecommendation.paper_id == item.paper_id,
                        MemberRecommendation.content_lane == "classic",
                        MemberRecommendation.status == "selected",
                        MemberProfile.open_id.in_([member.open_id for member in item.members]),
                        MemberProfile.open_id.not_in([member.open_id for member in members]),
                    )
                )
                for stale in stale_recommendations:
                    release_classic(self._session, stale)
            if members:
                refreshed.append(
                    replace(
                        item, members=members, **card_evidence(self._session, paper, self._settings)
                    )
                )
        return refreshed

    def _send_realtime_direct(
        self,
        chat: FeishuChat,
        item: DigestItem,
        *,
        job: JobRun | None = None,
    ) -> tuple[str | None, list[str], list[str]]:
        """DM the realtime card per member; fall back to one group card on failure.

        Returns ``(first_message_id, delivered_open_ids, fallback_open_ids)`` and
        raises only when nothing could be delivered at all.
        """
        assert self._feishu is not None
        message_id: str | None = None
        delivered: list[str] = []
        failed: list[RecommendedMember] = []
        last_error: Exception | None = None
        for member in item.members:
            personal_items = self._refresh_delivery_items(
                chat.chat_id, [replace(item, members=[member])], job=job, realtime=True
            )
            if not personal_items:
                continue
            personal_item = personal_items[0]
            try:
                sent = self._feishu.send_card_to_user(
                    member.open_id, build_realtime_card(personal_item, personal=True)
                )
                message_id = message_id or sent
                delivered.append(member.open_id)
            except Exception as exc:
                logger.warning(
                    "realtime DM failed chat=%s member=%s, falling back to group: %s",
                    chat.chat_id,
                    member.open_id,
                    exc,
                )
                failed.append(member)
                last_error = exc
        fallback_open_ids: list[str] = []
        if failed:
            fallback_items = self._refresh_delivery_items(
                chat.chat_id, [replace(item, members=failed)], job=job, realtime=True
            )
            if not fallback_items:
                return message_id, delivered, fallback_open_ids
            fallback_item = fallback_items[0]
            try:
                sent = self._feishu.send_card(chat.chat_id, build_realtime_card(fallback_item))
                message_id = message_id or sent
                fallback_open_ids = [member.open_id for member in fallback_item.members]
                delivered.extend(fallback_open_ids)
            except Exception:
                if not delivered:
                    raise
                logger.exception("realtime group fallback failed chat=%s", chat.chat_id)
        if not delivered and last_error is not None:
            raise last_error
        return message_id, delivered, fallback_open_ids

    def route_realtime(
        self,
        job: JobRun,
        *,
        paper_ids: list[int] | None = None,
    ) -> dict[str, object]:
        """Push short cards for high-score (member, paper) hits during daytime."""
        if not self._settings.realtime_push_enabled:
            return {"status": "disabled", "pushed": 0, "skipped": 0}

        chat = self._session.scalar(select(FeishuChat).where(FeishuChat.chat_id == job.chat_id))
        if chat is None:
            return {"status": "no_chat", "pushed": 0, "skipped": 0}
        local = is_local_delivery(self._settings, chat.chat_id)
        if self._settings.single_user_mode != (chat.chat_id == LOCAL_CHAT):
            return {"status": "outside_delivery_scope", "pushed": 0, "skipped": 0}
        if not realtime_enabled_for_chat(chat):
            return {"status": "chat_disabled", "pushed": 0, "skipped": 0}
        if not local and is_night(chat):
            return {"status": "night_skip", "pushed": 0, "skipped": 0}

        if paper_ids is None:
            chats_value = job.result.get("chats", {})
            chats_payload = (
                cast(dict[str, Any], chats_value) if isinstance(chats_value, dict) else {}
            )
            chat_payload = cast(dict[str, Any], chats_payload.get(chat.chat_id, {}))
            raw_ids = chat_payload.get("candidate_paper_ids") or chat_payload.get("paper_ids") or []
            paper_ids = [int(value) for value in raw_ids] if isinstance(raw_ids, list) else []
        if not paper_ids:
            return {"status": "no_candidates", "pushed": 0, "skipped": 0}

        profiles = [
            profile
            for profile in self._profiles_for_chat(chat.chat_id)
            if _profile_has_content(profile, self._session, self._settings) and profile.enabled
        ]
        if not profiles:
            return {"status": "no_profiles", "pushed": 0, "skipped": 0}

        profile_ids = [profile.id for profile in profiles]
        profiles_by_id = {profile.id: profile for profile in profiles}
        threshold = relevance_threshold(self._settings, realtime=True)
        local_date = datetime.now(ZoneInfo(chat.timezone)).date()

        matches = list(
            self._session.scalars(
                select(PaperMatch)
                .where(
                    PaperMatch.paper_id.in_(paper_ids),
                    PaperMatch.member_profile_id.in_(profile_ids),
                    PaperMatch.match_type.in_((MATCH_TYPE_PRECISE, MATCH_TYPE_FOLLOW)),
                    PaperMatch.score >= threshold,
                )
                .order_by(PaperMatch.score.desc(), PaperMatch.paper_id)
            )
        )
        if self._settings.lab_recommendations_enabled:
            matches.sort(key=lambda m: (-priority(m), -m.score, m.paper_id))
        if matches and self._settings.use_confirmed_directions:
            from app.services.research_directions import seed_paper_ids_by_open_id

            seeds = seed_paper_ids_by_open_id(
                self._session,
                {profile.open_id for profile in profiles},
                paper_ids,
            )
            matches = [
                match
                for match in matches
                if match.paper_id
                not in seeds.get(profiles_by_id[match.member_profile_id].open_id, set())
            ]
        if not matches:
            return {"status": "no_high_score", "pushed": 0, "skipped": 0}

        already_pushed = {
            (rec.member_profile_id, rec.paper_id)
            for rec in self._session.scalars(
                select(MemberRecommendation).where(
                    MemberRecommendation.chat_id == chat.chat_id,
                    MemberRecommendation.member_profile_id.in_(profile_ids),
                    MemberRecommendation.paper_id.in_(paper_ids),
                    MemberRecommendation.status == "pushed",
                )
            )
        }

        by_paper: dict[int, list[PaperMatch]] = {}
        from app.services.direction_evidence import delivery_allowed, evidence_for_matches

        match_evidence = (
            evidence_for_matches(self._session, matches)
            if self._settings.use_confirmed_directions
            else {}
        )
        for match in matches:
            by_paper.setdefault(match.paper_id, []).append(match)

        papers = {
            paper.id: paper
            for paper in self._session.scalars(select(Paper).where(Paper.id.in_(by_paper.keys())))
        }
        summaries = {
            summary.paper_id: summary
            for summary in self._session.scalars(
                select(PaperSummary).where(PaperSummary.paper_id.in_(by_paper.keys()))
            )
        }

        pushed = 0
        skipped = 0
        details: list[dict[str, object]] = []
        # Track in-run quota usage so multiple papers don't overshoot the daily cap.
        quota_used: dict[int, int] = {profile.id: 0 for profile in profiles}

        for paper_id, paper_matches in sorted(
            by_paper.items(),
            key=lambda item: max(m.score for m in item[1]),
            reverse=True,
        ):
            paper = papers.get(paper_id)
            summary = summaries.get(paper_id)
            if paper is None or summary is None:
                skipped += 1
                continue
            if self._settings.paper_classics_enabled:
                from app.services.paper_discovery import recent_cutoff

                if paper.published_at < recent_cutoff():
                    skipped += 1
                    continue

            members: list[RecommendedMember] = []
            member_matches: list[tuple[MemberProfile, PaperMatch]] = []
            for match in paper_matches:
                if (match.member_profile_id, paper_id) in already_pushed:
                    continue
                profile = profiles_by_id.get(match.member_profile_id)
                if profile is None:
                    continue
                if not delivery_allowed(
                    self._session,
                    self._settings,
                    profile,
                    paper,
                    match_evidence.get(match.id, []),
                    combined_evidence=match.combined_evidence,
                    threshold=threshold,
                    chat_id=chat.chat_id,
                ):
                    continue
                remaining = member_realtime_quota_remaining(
                    self._session,
                    self._settings,
                    profile.id,
                    chat_id=chat.chat_id,
                    local_date=local_date,
                    timezone_name=chat.timezone or "Asia/Shanghai",
                )
                remaining -= quota_used.get(profile.id, 0)
                if remaining <= 0:
                    continue
                members.append(
                    RecommendedMember(
                        open_id=profile.open_id,
                        score=match.score,
                        reason=current_reason(
                            self._session,
                            self._settings,
                            profile,
                            f"{paper.title}\n{paper.abstract}",
                            match.combined_evidence,
                            match.reason,
                            threshold,
                        ),
                    )
                )
                member_matches.append((profile, match))

            if not members:
                skipped += 1
                continue

            if not local and self._limiter is not None:
                window = min_interval_seconds(chat)
                allowed, wait = self._limiter.allow(f"chat:{chat.chat_id}", window=window)
                if not allowed:
                    logger.info(
                        "realtime rate limited chat=%s wait=%ss paper=%s",
                        chat.chat_id,
                        wait,
                        paper_id,
                    )
                    details.append(
                        {
                            "paper_id": paper_id,
                            "status": "rate_limited",
                            "wait_seconds": wait,
                        }
                    )
                    skipped += 1
                    # Stop further realtime pushes this cycle to respect interval.
                    break

            item = DigestItem(
                paper_id=paper.id,
                title=paper.title,
                url=paper.url,
                summary_zh=summary.summary_zh,
                members=members,
                keywords=summary.keywords or [],
                venue=venue_from_raw(paper.raw),
                source=paper.source,
                categories=list(paper.categories or []),
                published_at=paper.published_at,
                **card_evidence(self._session, paper, self._settings),
            )
            current_items = self._refresh_delivery_items(
                chat.chat_id, [item], job=job, realtime=True
            )
            if not current_items:
                skipped += 1
                continue
            item = current_items[0]
            members = item.members
            log = PushLog(
                chat_id=chat.chat_id,
                paper_id=paper.id,
                job_id=job.id,
                channel=CHANNEL_REALTIME,
                status="pending",
            )
            self._session.add(log)
            self._session.commit()
            log_id = log.id
            direct = push_mode(chat) == PUSH_MODE_DIRECT
            try:
                fallback_open_ids: list[str] = []
                if local:
                    message_id = None
                    delivered_open_ids = [member.open_id for member in members]
                elif direct:
                    if self._feishu is None:
                        self._feishu = FeishuService(self._settings)
                    message_id, delivered_open_ids, fallback_open_ids = self._send_realtime_direct(
                        chat, item, job=job
                    )
                else:
                    if self._feishu is None:
                        self._feishu = FeishuService(self._settings)
                    message_id = self._feishu.send_card(chat.chat_id, build_realtime_card(item))
                    delivered_open_ids = [member.open_id for member in members]
                now = datetime.now(UTC)
                sent_log = self._session.get(PushLog, log_id)
                if sent_log is not None:
                    sent_log.status = "success"
                    sent_log.message_id = message_id
                    sent_log.pushed_at = now
                    sent_log.pushed_to_open_ids = delivered_open_ids
                delivered_set = set(delivered_open_ids)
                for profile, match in member_matches:
                    if profile.open_id not in delivered_set:
                        continue
                    existing = self._session.scalar(
                        select(MemberRecommendation).where(
                            MemberRecommendation.chat_id == chat.chat_id,
                            MemberRecommendation.member_profile_id == profile.id,
                            MemberRecommendation.paper_id == paper.id,
                        )
                    )
                    if existing is None:
                        self._session.add(
                            MemberRecommendation(
                                digest_run_id=None,
                                job_id=job.id,
                                chat_id=chat.chat_id,
                                member_profile_id=profile.id,
                                paper_id=paper.id,
                                score=match.score,
                                reason=match.reason,
                                direction_evidence=match_evidence.get(match.id, []),
                                combined_evidence=dict(match.combined_evidence or {}),
                                rank=1,
                                channel=CHANNEL_REALTIME,
                                status="pushed",
                                pushed_at=now,
                            )
                        )
                    else:
                        existing.job_id = job.id
                        existing.chat_id = chat.chat_id
                        existing.score = match.score
                        existing.reason = match.reason
                        existing.direction_evidence = match_evidence.get(match.id, [])
                        existing.combined_evidence = dict(match.combined_evidence or {})
                        existing.rank = 1
                        existing.channel = CHANNEL_REALTIME
                        existing.status = "pushed"
                        existing.pushed_at = now
                    already_pushed.add((profile.id, paper.id))
                    quota_used[profile.id] = quota_used.get(profile.id, 0) + 1
                self._session.commit()
                pushed += 1
                details.append(
                    {
                        "paper_id": paper_id,
                        "status": "pushed",
                        "members": delivered_open_ids,
                        "score": max(m.score for m in members),
                        **({"dm_fallback": fallback_open_ids} if fallback_open_ids else {}),
                    }
                )
            except Exception as exc:
                self._session.rollback()
                failed_log = self._session.get(PushLog, log_id)
                if failed_log is not None:
                    failed_log.status = "failed"
                    failed_log.error = str(exc)[:4000]
                    self._session.commit()
                logger.exception("realtime push failed chat=%s paper=%s", chat.chat_id, paper_id)
                details.append({"paper_id": paper_id, "status": "failed", "error": str(exc)[:200]})
                skipped += 1

        return {
            "status": "ok",
            "pushed": pushed,
            "skipped": skipped,
            "details": details[:20],
        }

    def finalize_continuous_ingest(self, job: JobRun) -> dict[str, object]:
        """Complete continuous ingest: optional realtime routing, no morning digest push."""
        self._check_cancelled()
        chat = self._session.scalar(select(FeishuChat).where(FeishuChat.chat_id == job.chat_id))
        if chat is None:
            raise ValueError("Feishu chat does not exist")

        chats_value = job.result.get("chats", {})
        chats_payload = cast(dict[str, Any], chats_value) if isinstance(chats_value, dict) else {}
        chat_payload = cast(dict[str, Any], chats_payload.get(chat.chat_id, {}))
        raw_candidates = chat_payload.get("candidate_paper_ids") or []
        candidate_ids = (
            [int(value) for value in raw_candidates] if isinstance(raw_candidates, list) else []
        )
        analyzed = (
            self._session.scalar(
                select(func.count(JobPaper.id)).where(
                    JobPaper.job_id == job.id,
                    JobPaper.status == "completed",
                )
            )
            or 0
        )
        failed = (
            self._session.scalar(
                select(func.count(JobPaper.id)).where(
                    JobPaper.job_id == job.id,
                    JobPaper.status == "failed",
                )
            )
            or 0
        )

        all_failed = int(analyzed) == 0 and int(failed) > 0
        realtime = (
            {"status": "skipped", "pushed": 0, "skipped": 0}
            if all_failed
            else self.route_realtime(job, paper_ids=candidate_ids or None)
        )
        result = {
            **job.result,
            "prepared": 0,
            "analyzed": int(analyzed),
            "analysis_failures": int(failed),
            "realtime": realtime,
            "continuous_ingest": True,
        }
        if all_failed:
            job.result = result
            mark_job_failed(job, "All candidate paper analyses failed")
            self._session.commit()
            return result
        # Keep chats payload; do not set paper_ids for digest push.
        mark_job_completed(job, result)
        self._session.commit()
        return result

    def analyze_personalized_paper(self, job: JobRun, paper_id: int) -> dict[str, object]:
        self._check_cancelled()
        job_paper = self._session.scalar(
            select(JobPaper).where(
                JobPaper.job_id == job.id,
                JobPaper.paper_id == paper_id,
            )
        )
        paper = self._session.get(Paper, paper_id)
        if job_paper is None or paper is None:
            raise ValueError("Job paper does not exist")
        job_paper.status = "running"
        job_paper.attempts += 1
        job_paper.started_at = datetime.now(UTC)
        job_paper.error = None
        self._session.commit()

        rows = self._session.execute(
            select(MemberDigestRun, MemberProfile)
            .join(MemberProfile, MemberProfile.id == MemberDigestRun.member_profile_id)
            .where(MemberDigestRun.job_id == job.id)
        ).all()
        haystack = f"{paper.title}\n{paper.abstract}".casefold()
        remaining_profiles: list[MemberProfile] = []
        for run, profile in rows:
            negatives_value = run.profile_snapshot.get("negative_keywords", [])
            negatives = negatives_value if isinstance(negatives_value, list) else []
            if any(
                str(keyword).strip().casefold() in haystack
                for keyword in negatives
                if str(keyword).strip()
            ):
                continue
            remaining_profiles.append(profile)
        candidate = PaperCandidate(
            source=paper.source,
            external_id=paper.external_id,
            title=paper.title,
            abstract=paper.abstract,
            authors=paper.authors,
            url=paper.url,
            pdf_url=paper.pdf_url,
            doi=paper.doi,
            categories=paper.categories,
            published_at=paper.published_at,
            raw=paper.raw,
        )
        paper_scores = parse_paper_screen_scores(
            (job.result or {}).get("screen_member_scores"), paper_id
        )
        if not paper_scores:
            paper_scores = {
                profile.id: lexical_score(
                    candidate, to_member_context(profile, self._session, self._settings)
                )
                for profile in remaining_profiles
            }
        chosen_ids = eligible_member_ids_for_analysis(
            [profile.id for profile in remaining_profiles],
            paper_scores,
            floor=self._settings.discovery_screen_floor,
            max_members=self._settings.discovery_analyze_max_members,
        )
        recheck_values = (job.result or {}).get("relevance_recheck_paper_ids", [])
        if isinstance(recheck_values, list) and paper_id in recheck_values:
            pending_members = list(
                self._session.scalars(
                    select(MemberRecommendation.member_profile_id).where(
                        MemberRecommendation.paper_id == paper_id,
                        MemberRecommendation.chat_id == job.chat_id,
                        MemberRecommendation.combined_evidence["relevance_recheck_pending"]
                        .as_boolean()
                        .is_(True),
                    )
                )
            )
            chosen_ids = list(dict.fromkeys([*pending_members, *chosen_ids]))[
                : self._settings.discovery_analyze_max_members
            ]
        if job.kind == "material_paper_analysis":
            from app.services.material_candidates import paper_candidate_allowed

            chosen_ids = [
                profile.id for profile in remaining_profiles
                if paper_candidate_allowed(self._session, paper, profile, self._settings)
            ]
        chosen_set = set(chosen_ids)
        eligible_profiles = [profile for profile in remaining_profiles if profile.id in chosen_set]
        eligible_profiles.sort(key=lambda profile: chosen_ids.index(profile.id))
        snapshots = {profile.id: run.profile_snapshot for run, profile in rows}
        contexts = [
            MemberContext.model_validate(snapshots[profile.id]["member_context"])
            if self._settings.use_confirmed_directions
            and snapshots[profile.id].get("member_context")
            else to_member_context(profile, self._session, self._settings)
            for profile in eligible_profiles
        ]
        if eligible_profiles:
            analysis = self._llm.analyze_paper(candidate, contexts)
            self._check_cancelled()
            self._persist_analysis(
                paper,
                analysis,
                eligible_profiles,
                None,
                None,
                contexts=contexts,
                chat_id=job.chat_id,
            )
        job_paper.status = "completed"
        if job.kind == "paper_discovery":
            from app.services.paper_discovery import catalog_analysis_key

            stored_signatures = (paper.raw or {}).get("catalog_analyses")
            signatures = dict(stored_signatures) if isinstance(stored_signatures, dict) else {}
            signatures[job.chat_id or ""] = catalog_analysis_key(
                paper, str((job.result or {}).get("profile_signature") or ""), self._settings
            )
            paper.raw = {**(paper.raw or {}), "catalog_analyses": signatures}
        job_paper.finished_at = datetime.now(UTC)
        completed = (
            self._session.scalar(
                select(func.count(JobPaper.id)).where(
                    JobPaper.job_id == job.id,
                    JobPaper.status.in_(["completed", "failed"]),
                )
            )
            or 0
        )
        total = (
            self._session.scalar(select(func.count(JobPaper.id)).where(JobPaper.job_id == job.id))
            or 1
        )
        job.progress = min(90, 40 + int(50 * completed / total))
        self._session.commit()
        return {"paper_id": paper_id, "status": "completed"}

    def _record_digest_metrics(
        self,
        job: JobRun,
        eligible_members: int,
        covered_members: int,
        llm_total: int,
        llm_failures: int,
    ) -> None:
        explore_count = (
            self._session.scalar(
                select(func.count(MemberRecommendation.id)).where(
                    MemberRecommendation.job_id == job.id,
                    MemberRecommendation.score < self._settings.recommendation_threshold,
                )
            )
            or 0
        )
        values: dict[str, Any] = {
            "job_id": job.id,
            "chat_id": job.chat_id or "",
            "digest_date": job.digest_date or datetime.now(ZoneInfo("UTC")).date(),
            "eligible_members": eligible_members,
            "covered_members": covered_members,
            "explore_impressions": explore_count,
            "llm_total": llm_total,
            "llm_failures": llm_failures,
            "model_in_use": self._llm.model_in_use(),
        }
        session_obj: object = self._session
        bind = session_obj.get_bind() if isinstance(session_obj, Session) else None
        dialect_name = bind.dialect.name if bind is not None else ""
        if dialect_name == "postgresql":
            stmt = insert(DigestMetrics).values(**values)
            self._session.execute(
                stmt.on_conflict_do_update(
                    index_elements=[DigestMetrics.job_id],
                    set_={
                        "chat_id": stmt.excluded.chat_id,
                        "digest_date": stmt.excluded.digest_date,
                        "eligible_members": stmt.excluded.eligible_members,
                        "covered_members": stmt.excluded.covered_members,
                        "explore_impressions": stmt.excluded.explore_impressions,
                        "llm_total": stmt.excluded.llm_total,
                        "llm_failures": stmt.excluded.llm_failures,
                        "model_in_use": stmt.excluded.model_in_use,
                    },
                )
            )
            return
        if isinstance(session_obj, Session):
            existing = session_obj.scalar(
                select(DigestMetrics).where(DigestMetrics.job_id == job.id)
            )
            if existing is not None:
                for key, value in values.items():
                    if key != "job_id":
                        setattr(existing, key, value)
                return
        self._session.add(DigestMetrics(**values))

    def finalize_personalized(self, job: JobRun) -> dict[str, object]:
        self._check_cancelled()
        chat = self._session.scalar(select(FeishuChat).where(FeishuChat.chat_id == job.chat_id))
        if chat is None:
            raise ValueError("Feishu chat does not exist")
        runs = list(
            self._session.scalars(select(MemberDigestRun).where(MemberDigestRun.job_id == job.id))
        )
        profiles = [
            profile
            for run in runs
            if (profile := self._session.get(MemberProfile, run.member_profile_id)) is not None
        ]
        completed_paper_ids = list(
            self._session.scalars(
                select(JobPaper.paper_id).where(
                    JobPaper.job_id == job.id,
                    JobPaper.status == "completed",
                )
            )
        )
        failed_count = (
            self._session.scalar(
                select(func.count(JobPaper.id)).where(
                    JobPaper.job_id == job.id,
                    JobPaper.status == "failed",
                )
            )
            or 0
        )
        total_count = (
            self._session.scalar(select(func.count(JobPaper.id)).where(JobPaper.job_id == job.id))
            or 0
        )
        if total_count and not completed_paper_ids:
            raise RuntimeError("All candidate paper analyses failed")
        explore_boost = 1.0
        allocation = allocate_member_recommendations(
            self._session,
            self._settings,
            job,
            chat.chat_id,
            profiles,
            completed_paper_ids,
            job.digest_date or datetime.now(ZoneInfo(chat.timezone)).date(),
            explore_boost=explore_boost,
        )
        coverage = allocation.as_dict()
        coverage["failed_members"] = 0
        chats_value = job.result.get("chats", {})
        chats_payload = cast(dict[str, Any], chats_value) if isinstance(chats_value, dict) else {}
        chat_payload_value = cast(dict[str, Any], chats_payload.get(chat.chat_id, {}))
        chat_payload = {
            **chat_payload_value,
            "paper_ids": allocation.paper_ids,
            "personalized": True,
            "coverage": coverage,
        }
        self._record_digest_metrics(
            job,
            eligible_members=allocation.eligible_members,
            covered_members=allocation.covered_members,
            llm_total=total_count,
            llm_failures=failed_count,
        )
        errors_value = job.result.get("errors", [])
        errors = [str(value) for value in errors_value] if isinstance(errors_value, list) else []
        result = {
            **job.result,
            "chats": {chat.chat_id: chat_payload},
            "prepared": len(allocation.paper_ids),
            **coverage,
            "analysis_failures": int(failed_count),
            "errors": errors[:20],
        }
        mark_job_completed(job, result)
        self._session.commit()
        return result

    def prepare(
        self,
        job: JobRun,
        query: str | None = None,
        max_results: int | None = None,
        requester_open_id: str | None = None,
        goal_plan: GoalPlan | None = None,
        evaluate_decisions: bool = False,
        profile_version: str = "",
        constraints_version: str = "",
        delivery_direction_ids: set[int] | None = None,
        workspace_progress: Callable[[dict[str, Any]], None] | None = None,
        retry_sources: list[str] | None = None,
        goal: str = "",
    ) -> dict[str, object]:
        self._check_cancelled()
        retry_errors_value = job.result.get("retry_errors", [])
        retry_errors = (
            [str(value) for value in retry_errors_value]
            if isinstance(retry_errors_value, list)
            else []
        )
        mark_job_running(job)
        self._session.commit()
        chat_results: dict[str, object] = {}
        total_candidates = 0
        total_prepared = 0
        analysis_attempts = 0
        analysis_failures = 0
        analysis_successes = 0
        decision_outcomes: dict[str, int] = {}
        paper_errors: list[dict[str, object]] = []
        errors: list[str] = []
        candidate_sources: set[str] = set()
        failed_sources: set[str] = set()
        recovered_sources: set[str] = set()
        source_failure_details: dict[str, dict[str, str]] = {}
        search_steps: list[dict[str, object]] = []
        selected_categories: list[str] = []
        total_rss_raw = 0
        total_screened = 0
        fallback_reasons: list[str] = []
        eligible_members = 0
        covered_members = 0
        no_match_members = 0
        unique_paper_ids: set[int] = set()
        workspace_metrics: dict[str, Any] = {
            "discovery_seconds": 0.0,
            "match_seconds": 0.0,
            "review_seconds": 0.0,
            "analysis_cache_hits": 0,
            "analysis_requests": 0,
            "previously_pushed": 0,
        }

        def progress(stage: str, **details: Any) -> None:
            if workspace_progress:
                workspace_progress({"stage": stage, **workspace_metrics, **details})

        def scan_context(profile: MemberProfile) -> MemberContext:
            return scan_direction_context(
                to_member_context(profile, self._session, self._settings), delivery_direction_ids
            )

        any_personalized = False
        try:
            chats = self._resolve_chats(job.chat_id)
            if not chats:
                raise ValueError("No enabled Feishu chat matches this job")
            for chat in chats:
                self._check_cancelled()
                profiles = self._profiles_for_chat(chat.chat_id)
                active_profiles = [
                    profile
                    for profile in profiles
                    if goal_plan is not None
                    or _profile_has_content(profile, self._session, self._settings)
                    or profile.open_id == requester_open_id
                ]
                if not active_profiles:
                    chat_results[chat.chat_id] = {"paper_ids": [], "reason": "no_profiles"}
                    continue
                contexts = [scan_context(profile) for profile in active_profiles]
                if delivery_direction_ids and not any(context.directions for context in contexts):
                    chat_results[chat.chat_id] = {
                        "paper_ids": [],
                        "reason": "no_selected_directions",
                    }
                    continue
                if query:
                    candidate_limit = min(
                        max_results or self._settings.arxiv_max_candidates,
                        self._settings.arxiv_max_candidates,
                    )
                else:
                    coverage_target = (
                        len(active_profiles) * self._settings.discovery_per_member_quota
                    )
                    desktop_floor = 10 if workspace_progress else self._settings.daily_max_papers
                    candidate_limit = min(
                        self._settings.arxiv_max_candidates,
                        max(desktop_floor, coverage_target),
                    )
                chat_direction = (
                    chat.direction_config if isinstance(chat.direction_config, dict) else {}
                )
                already_pushed: set[int] = set()
                exclude_identities: set[tuple[str, str]] = set()
                exclude_titles: set[str] = set()
                if workspace_progress:
                    profile_ids = [profile.id for profile in active_profiles]
                    pushed_rows = list(
                        self._session.execute(
                            select(Paper.id, Paper.source, Paper.external_id, Paper.title)
                            .join(MemberRecommendation, MemberRecommendation.paper_id == Paper.id)
                            .where(
                                MemberRecommendation.chat_id == chat.chat_id,
                                MemberRecommendation.member_profile_id.in_(profile_ids),
                                MemberRecommendation.status == "pushed",
                            )
                        )
                    )
                    for pid, src, ext_id, ptitle in pushed_rows:
                        already_pushed.add(pid)
                        exclude_identities.add((src, ext_id))
                        if tk := self._normalized_title_key(ptitle):
                            exclude_titles.add(tk)
                    # Also exclude recently-evaluated low-score papers (14d) matching the
                    # current direction constraints, and user-dismissed not_relevant papers
                    # (only when not_relevant is still the latest interest action).
                    if not goal:
                        from app.db.models import MemberFeedback

                        recent_reject_cutoff = datetime.now(UTC) - timedelta(days=14)
                        if not delivery_direction_ids:
                            rejected_rows = list(
                                self._session.execute(
                                    select(
                                        Paper.source,
                                        Paper.external_id,
                                        Paper.title,
                                        PaperMatch.combined_evidence,
                                    )
                                    .join(PaperMatch, PaperMatch.paper_id == Paper.id)
                                    .where(
                                        PaperMatch.member_profile_id.in_(profile_ids),
                                        PaperMatch.score < self._settings.recommendation_threshold,
                                        PaperMatch.created_at >= recent_reject_cutoff,
                                    )
                                    .order_by(PaperMatch.created_at.desc(), PaperMatch.id.desc())
                                    .limit(400)
                                )
                            )
                            for src, ext_id, ptitle, ev in rejected_rows:
                                ev_dict = ev if isinstance(ev, dict) else {}
                                if ev_dict.get("delivery_direction_ids"):
                                    continue
                                recorded_cv = str(ev_dict.get("constraints_version") or "")
                                if (
                                    constraints_version
                                    and recorded_cv
                                    and recorded_cv != constraints_version
                                ):
                                    continue
                                exclude_identities.add((src, ext_id))
                                if tk := self._normalized_title_key(ptitle):
                                    exclude_titles.add(tk)

                        interest_rows = list(
                            self._session.execute(
                                select(
                                    Paper.source,
                                    Paper.external_id,
                                    Paper.title,
                                    MemberFeedback.member_profile_id,
                                    MemberFeedback.paper_id,
                                    MemberFeedback.action,
                                )
                                .join(MemberFeedback, MemberFeedback.paper_id == Paper.id)
                                .where(
                                    MemberFeedback.member_profile_id.in_(profile_ids),
                                    MemberFeedback.action.in_(("interested", "not_relevant")),
                                )
                                .order_by(
                                    MemberFeedback.created_at.desc(),
                                    MemberFeedback.id.desc(),
                                )
                                .limit(800)
                            )
                        )
                        seen_interest_pairs: set[tuple[int, int]] = set()
                        for src, ext_id, ptitle, mp_id, pid, action in interest_rows:
                            pair = (int(mp_id), int(pid))
                            if pair in seen_interest_pairs:
                                continue
                            seen_interest_pairs.add(pair)
                            if action == "not_relevant":
                                exclude_identities.add((src, ext_id))
                                if tk := self._normalized_title_key(ptitle):
                                    exclude_titles.add(tk)
                discovered_at = time.monotonic()
                progress("discovering")
                discover_kwargs: dict[str, Any] = {}
                if retry_sources:
                    discover_kwargs["retry_sources"] = retry_sources
                if goal:
                    discover_kwargs["goal"] = goal
                if exclude_identities or exclude_titles:
                    discover_kwargs["exclude_identities"] = exclude_identities
                    discover_kwargs["exclude_titles"] = exclude_titles
                discovery = self._discover_candidates(
                    job.kind,
                    contexts,
                    query,
                    candidate_limit,
                    on_progress=lambda value: self._update_progress(job.id, value),
                    direction_config=chat_direction,
                    chat_id=chat.chat_id,
                    goal_plan=goal_plan,
                    **discover_kwargs,
                )
                search_steps.extend(discovery.search_steps)
                failed_sources.update(discovery.failed_sources)
                recovered_sources.update(discovery.recovered_sources)
                source_failure_details.update(discovery.source_failure_details)
                if failed_sources:
                    progress(
                        "discovering",
                        failed_sources=sorted(failed_sources),
                        **(
                            {"source_failure_details": dict(source_failure_details)}
                            if source_failure_details
                            else {}
                        ),
                    )
                candidates = discovery.candidates
                workspace_metrics["discovery_seconds"] += round(time.monotonic() - discovered_at, 2)
                candidate_sources.add(discovery.source)
                selected_categories.extend(discovery.categories)
                total_rss_raw += discovery.rss_raw_count
                total_screened += discovery.screened_count
                if discovery.fallback_reason:
                    fallback_reasons.append(discovery.fallback_reason)
                errors.extend(discovery.errors)
                total_candidates += len(candidates)
                prepared_ids: list[int] = []

                # Build (candidate, eligible) pairs, persist papers first (DB is not thread-safe)
                pending: list[tuple[PaperCandidate, list[MemberProfile], Paper]] = []
                for candidate in candidates:
                    self._check_cancelled()
                    eligible = [
                        profile
                        for profile in active_profiles
                        if not is_excluded(candidate, profile)
                    ]
                    if not eligible:
                        continue
                    try:
                        paper = self._persist_paper(candidate)
                        # Each discovered identity is durable before independent
                        # analysis transactions can fail or be retried.
                        self._session.commit()
                        if paper.id in already_pushed and not _goal_targets_paper(goal, candidate):
                            workspace_metrics["previously_pushed"] += 1
                            continue
                        pending.append((candidate, eligible, paper))
                    except Exception as exc:
                        self._session.rollback()
                        analysis_failures += 1
                        logger.exception("Failed to persist paper %s", candidate.external_id)
                        errors.append(f"{candidate.external_id}: {type(exc).__name__}")
                        paper_errors.append({"id": candidate.external_id, "stage": "persistence"})

                # Run LLM analyses in parallel (OpenAI client is thread-safe)
                from concurrent.futures import ThreadPoolExecutor, as_completed

                analyses: dict[int, tuple[PaperCandidate, list[MemberProfile], PaperAnalysis]] = {}
                analysis_contexts: dict[int, list[MemberContext]] = {}
                analysis_errors: list[str] = []
                previews = (
                    [
                        {
                            "id": paper.id,
                            "title": candidate.title,
                            "abstract": candidate.abstract[:340],
                            "url": candidate.url,
                        }
                        for candidate, _, paper in pending[:12]
                    ]
                    if workspace_progress
                    else []
                )
                progress("matching", candidates=len(candidates), previews=previews, matched=0)
                match_start = time.monotonic()
                if pending:
                    max_workers = min(self._settings.llm_analysis_concurrency, len(pending))
                    executor = ThreadPoolExecutor(max_workers=max_workers)
                    cancelled_mid_batch = False
                    try:
                        futures = {}
                        cache_keys: dict[int, str] = {}
                        for candidate, eligible, paper in pending:
                            self._check_cancelled()
                            # Build contexts in the request thread: DB access
                            # inside worker threads is not safe.
                            member_contexts = [scan_context(profile) for profile in eligible]
                            analysis_contexts[paper.id] = member_contexts
                            if workspace_progress:
                                key = cache_fingerprint(
                                    [
                                        "personal-paper-analysis-v3",
                                        profile_version,
                                        constraints_version,
                                        self._settings.llm_provider,
                                        self._llm.model_in_use(),
                                        candidate.source,
                                        candidate.external_id,
                                        candidate.title,
                                        candidate.abstract,
                                        candidate.authors,
                                        candidate.categories,
                                        candidate.published_at,
                                        [
                                            context.model_dump(mode="json")
                                            for context in member_contexts
                                        ],
                                    ]
                                )
                                cache_keys[paper.id] = key
                                cached = self._session.get(DesktopPaperAnalysis, key)
                                if cached and cached.created_at >= datetime.now(UTC) - timedelta(
                                    days=7
                                ):
                                    try:
                                        analyses[paper.id] = (
                                            candidate,
                                            eligible,
                                            PaperAnalysis.model_validate(cached.result),
                                        )
                                        workspace_metrics["analysis_cache_hits"] += 1
                                        continue
                                    except ValueError:
                                        pass
                                workspace_metrics["analysis_requests"] += 1
                            def _analyze_one(
                                cand: PaperCandidate = candidate,
                                ctxs: list[MemberContext] = member_contexts,
                            ) -> PaperAnalysis:
                                if self._cancel_event.is_set():
                                    raise JobCancelledError("Job cancellation was requested")
                                return self._llm.analyze_paper(cand, ctxs)

                            futures[executor.submit(_analyze_one)] = (
                                candidate,
                                eligible,
                                paper,
                            )
                        for future in as_completed(futures):
                            self._check_cancelled()
                            candidate, eligible, paper = futures[future]
                            try:
                                analysis = future.result()
                                analyses[paper.id] = (candidate, eligible, analysis)
                                if workspace_progress:
                                    data = {
                                        "result": analysis.model_dump(mode="json"),
                                        "created_at": datetime.now(UTC),
                                    }
                                    self._session.execute(
                                        insert(DesktopPaperAnalysis)
                                        .values(key=cache_keys[paper.id], **data)
                                        .on_conflict_do_update(index_elements=["key"], set_=data)
                                    )
                                    progress(
                                        "matching",
                                        candidates=len(candidates),
                                        previews=previews,
                                        matched=len(analyses),
                                    )
                            except (JobCancelledError, ScanTimeoutError):
                                cancelled_mid_batch = True
                                self._cancel_event.set()
                                raise
                            except Exception as exc:
                                analysis_failures += 1
                                logger.exception(
                                    "Failed to analyze arXiv paper %s", candidate.external_id
                                )
                                analysis_errors.append(
                                    f"{candidate.external_id}: {type(exc).__name__}"
                                )
                                paper_errors.append(
                                    {"id": candidate.external_id, "stage": "analysis"}
                                )
                    except (JobCancelledError, ScanTimeoutError):
                        cancelled_mid_batch = True
                        self._cancel_event.set()
                        raise
                    finally:
                        executor.shutdown(
                            wait=not cancelled_mid_batch,
                            cancel_futures=cancelled_mid_batch,
                        )

                workspace_metrics["match_seconds"] += round(time.monotonic() - match_start, 2)
                deep_ids: set[int] = set()
                if workspace_progress:
                    paper_by_id = {p.id: p for _, _, p in pending}

                    def _effective_pre_visual_score(
                        paper_id: int,
                        *,
                        _analyses: dict[int, Any] = analyses,
                        _contexts: dict[int, list[MemberContext]] = analysis_contexts,
                        _papers: dict[int, Paper] = paper_by_id,
                    ) -> int:
                        entry = _analyses.get(paper_id)
                        if entry is None:
                            return 0
                        cand_obj, _eligible, analysis_obj = entry
                        paper_obj = _papers.get(paper_id)
                        raw_meta = (
                            (paper_obj.raw if paper_obj is not None else None)
                            or getattr(cand_obj, "raw", None)
                            or {}
                        )
                        if isinstance(raw_meta, dict) and raw_meta.get("withdrawn"):
                            return 0
                        title_text = (
                            paper_obj.title if paper_obj is not None else cand_obj.title
                        ) or ""
                        abstract_text = (
                            paper_obj.abstract if paper_obj is not None else cand_obj.abstract
                        ) or ""
                        haystack = f"{title_text}\n{abstract_text}".casefold()
                        ctx_by_id = {
                            c.member_profile_id: c for c in _contexts.get(paper_id, [])
                        }
                        best = 0
                        for match in analysis_obj.matches:
                            ctx = ctx_by_id.get(match.member_profile_id)
                            if ctx is not None and ctx.directions:
                                dir_map = {d.direction_id: d for d in ctx.directions}
                                kept_scores = [
                                    hit.score
                                    for hit in match.direction_hits
                                    if (d := dir_map.get(hit.direction_id)) is not None
                                    and hit.direction_version_id == d.version_id
                                    and not any(
                                        topic.strip() and topic.casefold() in haystack
                                        for topic in d.excluded_topics
                                    )
                                ]
                                best = max(best, max(kept_scores, default=0))
                            else:
                                best = max(best, match.score)
                        return best

                    scores = {
                        paper_id: _effective_pre_visual_score(paper_id)
                        for paper_id in analyses
                    }
                    pending.sort(
                        key=lambda entry: scores.get(entry[2].id, 0), reverse=True
                    )
                    deep_ids = {
                        entry[2].id for entry in pending[:3] if scores.get(entry[2].id, 0) >= 80
                    }
                    progress(
                        "reviewing",
                        candidates=len(candidates),
                        previews=previews,
                        matched=len(analyses),
                        reviewed=0,
                    )
                review_start = time.monotonic()
                # Phase-batch 1B visual inspections across all deep candidates in one contiguous
                # pass BEFORE 2B reviewing/critic/note synthesis so single-slot Ollama swaps
                # 2B -> 1B -> 2B only twice per scan instead of 2 * N times.
                precomputed_visuals: dict[int, dict[str, Any]] = {}
                if (
                    workspace_progress
                    and evaluate_decisions
                    and deep_ids
                    and self._settings.llm_provider == "ollama"
                    and bool(self._settings.minicpm_vision_model.strip())
                    and not uses_visual_followup(self._settings)
                ):
                    from app.services.paper_decision import prefetch_visual_evidence_for_paper

                    wanted_table_match = re.search(
                        r"(?:\btable\s*|表\s*)(\d{1,3}[a-z]?)(?![a-z0-9])", goal, re.I
                    )
                    wanted_table_arg = wanted_table_match[1] if wanted_table_match else None
                    for candidate, _eligible, paper in pending:
                        if paper.id not in deep_ids or paper.id not in analyses:
                            continue
                        self._check_cancelled()
                        try:
                            precomputed_visuals[paper.id] = prefetch_visual_evidence_for_paper(
                                self._llm,
                                paper=paper,
                                load_pdf=partial(
                                    personal_pdf, self._session, paper, self._settings
                                ),
                                requested_table=wanted_table_arg,
                                evidence_focus=goal if wanted_table_arg else "",
                            )
                            self._session.commit()
                        except (JobCancelledError, ScanTimeoutError):
                            raise
                        except Exception:  # noqa: BLE001
                            self._session.rollback()
                            logger.warning(
                                "Batched visual prefetch failed for paper %s; falling back inline",
                                candidate.external_id,
                                exc_info=True,
                            )

                # Persist analyses sequentially (DB session is not thread-safe)
                for candidate, eligible, paper in pending:
                    self._check_cancelled()
                    analysis_attempts += 1
                    progress_value = min(90, 40 + int(50 * analysis_attempts / len(pending)))
                    result_tuple = analyses.get(paper.id)
                    if result_tuple is None:
                        prefix = f"{candidate.external_id}:"
                        errors.extend([e for e in analysis_errors if e.startswith(prefix)])
                        continue
                    try:
                        _, _, analysis = result_tuple
                        persist_kwargs: dict[str, Any] = {}
                        if workspace_progress:
                            persist_kwargs["allow_deep"] = paper.id in deep_ids
                        if goal:
                            persist_kwargs["evidence_goal"] = goal
                        if delivery_direction_ids:
                            persist_kwargs["delivery_direction_ids"] = delivery_direction_ids
                        if paper.id in precomputed_visuals:
                            persist_kwargs["precomputed_visual"] = precomputed_visuals[paper.id]
                        qualifying = self._persist_analysis(
                            paper,
                            analysis,
                            eligible,
                            query,
                            requester_open_id,
                            contexts=analysis_contexts.get(paper.id),
                            chat_id=job.chat_id,
                            evaluate_decisions=evaluate_decisions,
                            profile_version=profile_version,
                            constraints_version=constraints_version,
                            decision_outcomes=decision_outcomes,
                            **persist_kwargs,
                        )
                        # Fold the progress bump into the same transaction as the
                        # analysis persist so each paper costs one commit, not two.
                        current_job = self._session.get(JobRun, job.id)
                        if current_job is not None:
                            current_job.progress = progress_value
                        self._session.commit()
                        analysis_successes += 1
                        if qualifying:
                            prepared_ids.append(paper.id)
                            total_prepared += 1
                        progress(
                            "reviewing",
                            candidates=len(candidates),
                            previews=previews,
                            matched=len(analyses),
                            reviewed=analysis_successes,
                            eligible=total_prepared,
                        )
                    except (JobCancelledError, ScanTimeoutError):
                        raise
                    except Exception as exc:
                        self._session.rollback()
                        analysis_failures += 1
                        logger.exception("Failed to analyze arXiv paper %s", candidate.external_id)
                        errors.append(f"{candidate.external_id}: {type(exc).__name__}")
                        paper_errors.append({"id": candidate.external_id, "stage": "decision"})

                workspace_metrics["review_seconds"] += round(time.monotonic() - review_start, 2)
                personalized = (
                    self._settings.personalized_digest_mode in {"shadow", "enabled"}
                    and query is None
                )
                any_personalized = any_personalized or personalized
                coverage: dict[str, int] | None = None
                selected_ids = prepared_ids
                if personalized or (self._settings.paper_classics_enabled and query is None):
                    digest_date = job.digest_date or datetime.now(ZoneInfo(chat.timezone)).date()
                    explore_boost = 1.0
                    allocation = allocate_member_recommendations(
                        self._session,
                        self._settings,
                        job,
                        chat.chat_id,
                        active_profiles,
                        prepared_ids,
                        digest_date,
                        explore_boost=explore_boost,
                        classic_only=not personalized,
                    )
                    self._session.commit()
                    coverage = allocation.as_dict()
                    eligible_members += allocation.eligible_members
                    covered_members += allocation.covered_members
                    no_match_members += allocation.no_match_members
                    unique_paper_ids.update(allocation.paper_ids)
                    if self._settings.personalized_digest_mode == "enabled":
                        selected_ids = allocation.paper_ids
                    elif self._settings.paper_classics_enabled:
                        from app.services.paper_discovery import recent_cutoff

                        classic_ids = list(
                            self._session.scalars(
                                select(Paper.id).where(
                                    Paper.id.in_(allocation.paper_ids),
                                    Paper.published_at < recent_cutoff(),
                                )
                            )
                        )
                        selected_ids = list(dict.fromkeys([*prepared_ids, *classic_ids]))

                chat_results[chat.chat_id] = {
                    "paper_ids": selected_ids,
                    "terms": discovery.terms,
                    "categories": discovery.categories,
                    "candidates": len(candidates),
                    "candidate_source": discovery.source,
                    "rss_raw_count": discovery.rss_raw_count,
                    "screened_count": discovery.screened_count,
                    "fallback_reason": discovery.fallback_reason,
                    "personalized": personalized
                    and self._settings.personalized_digest_mode == "enabled",
                    "coverage": coverage,
                }
            if analysis_failures and not analysis_successes:
                raise RuntimeError("All candidate paper analyses failed")
            result: dict[str, object] = {
                "chats": chat_results,
                "candidates": total_candidates,
                "prepared": total_prepared,
                "candidate_source": (
                    next(iter(candidate_sources))
                    if len(candidate_sources) == 1
                    else "mixed"
                    if candidate_sources
                    else "none"
                ),
                "selected_categories": list(dict.fromkeys(selected_categories)),
                "rss_raw_count": total_rss_raw,
                "screened_count": total_screened,
                "fallback_reason": "; ".join(fallback_reasons) or None,
                "failed_sources": sorted(failed_sources),
                **(
                    {"recovered_sources": sorted(recovered_sources)}
                    if recovered_sources
                    else {}
                ),
                **(
                    {"source_failure_details": dict(source_failure_details)}
                    if source_failure_details
                    else {}
                ),
                **({"search_steps": search_steps} if search_steps else {}),
                "errors": errors[:20],
                "paper_errors": paper_errors[:20],
                "analysis_failures": analysis_failures,
                **decision_outcomes,
                "retry_errors": retry_errors[-3:],
                "eligible_members": eligible_members,
                "covered_members": covered_members,
                "no_match_members": no_match_members,
                "failed_members": 0,
                "unique_papers": len(unique_paper_ids),
                "personalized_digest_mode": self._settings.personalized_digest_mode,
                **({"performance": workspace_metrics} if workspace_progress else {}),
            }
            if any_personalized:
                self._record_digest_metrics(
                    job,
                    eligible_members=eligible_members,
                    covered_members=covered_members,
                    llm_total=analysis_attempts,
                    llm_failures=analysis_failures,
                )
            mark_job_completed(job, result)
            self._session.commit()
            return result
        except JobCancelledError:
            self._session.rollback()
            raise
        except Exception as exc:
            self._session.rollback()
            refreshed_job = self._session.get(JobRun, job.id)
            if refreshed_job is not None:
                mark_job_failed(refreshed_job, str(exc))
                self._session.commit()
            raise

    def reanalyze_existing(self, job: JobRun, paper_id: int) -> dict[str, object]:
        self._check_cancelled()
        paper = self._session.get(Paper, paper_id)
        if paper is None:
            raise ValueError("Paper does not exist")
        profiles_by_id: dict[int, MemberProfile] = {}
        for chat in self._resolve_chats(job.chat_id):
            for profile in self._profiles_for_chat(chat.chat_id):
                profiles_by_id.setdefault(profile.id, profile)
        eligible = [profile for profile in profiles_by_id.values() if profile.enabled]
        if not eligible:
            raise ValueError("No enabled member profiles are available")
        candidate = PaperCandidate(
            source=paper.source,
            external_id=paper.external_id,
            title=paper.title,
            abstract=paper.abstract,
            authors=paper.authors,
            url=paper.url,
            pdf_url=paper.pdf_url,
            doi=paper.doi,
            categories=paper.categories,
            published_at=paper.published_at,
            raw=paper.raw,
        )
        mark_job_running(job)
        self._session.commit()
        contexts = [
            to_member_context(profile, self._session, self._settings) for profile in eligible
        ]
        analysis = self._llm.analyze_paper(candidate, contexts)
        self._check_cancelled()
        qualifying = self._persist_analysis(
            paper,
            analysis,
            eligible,
            None,
            None,
            contexts=contexts,
            chat_id=job.chat_id,
        )
        result: dict[str, object] = {
            "paper_id": paper.id,
            "profiles_analyzed": len(eligible),
            "qualifying_profiles": qualifying,
        }
        mark_job_completed(job, result)
        self._session.commit()
        return result

    def _build_digest_items(
        self,
        job_id: str,
        chat_id: str,
        paper_ids: list[int],
        *,
        personalized: bool = False,
        include_pushed: bool = False,
    ) -> list[DigestItem]:
        if not paper_ids:
            return []
        if not personalized and (
            self._settings.paper_classics_enabled or self._settings.paper_review_gate_enabled
        ):
            classic_ids = list(
                self._session.scalars(
                    select(MemberRecommendation.paper_id)
                    .where(
                        MemberRecommendation.job_id == job_id,
                        MemberRecommendation.chat_id == chat_id,
                        MemberRecommendation.content_lane == "classic",
                        MemberRecommendation.paper_id.in_(paper_ids),
                    )
                    .distinct()
                )
            )
            if classic_ids:
                regular = [paper_id for paper_id in paper_ids if paper_id not in classic_ids]
                return [
                    *self._build_digest_items(
                        job_id, chat_id, regular, include_pushed=include_pushed
                    ),
                    *self._build_digest_items(
                        job_id,
                        chat_id,
                        classic_ids,
                        personalized=True,
                        include_pushed=include_pushed,
                    ),
                ]

        # Batch 1: PushLog existence check (non-personalized only)
        pushed_paper_ids: set[int] = set()
        if not personalized and not include_pushed:
            pushed_rows = self._session.execute(
                select(PushLog.paper_id).where(
                    PushLog.chat_id == chat_id,
                    PushLog.paper_id.in_(paper_ids),
                    PushLog.status == "success",
                )
            ).all()
            pushed_paper_ids = {row[0] for row in pushed_rows}

        # Batch 2: all papers
        paper_rows = list(self._session.scalars(select(Paper).where(Paper.id.in_(paper_ids))))
        papers_by_id = {paper.id: paper for paper in paper_rows}

        # Batch 3: all summaries
        summary_rows = list(
            self._session.scalars(select(PaperSummary).where(PaperSummary.paper_id.in_(paper_ids)))
        )
        summaries_by_paper = {s.paper_id: s for s in summary_rows}

        source_job = self._session.get(JobRun, job_id)

        # Batch 4: member-specific recommendation evidence
        members_by_paper: dict[int, list[RecommendedMember]] = {}
        explore_papers: set[int] = set()
        classic_papers: set[int] = set()
        if personalized:
            rec_rows = self._session.execute(
                select(MemberRecommendation, MemberProfile)
                .join(
                    MemberProfile,
                    MemberProfile.id == MemberRecommendation.member_profile_id,
                )
                .where(
                    MemberRecommendation.job_id == job_id,
                    MemberRecommendation.chat_id == chat_id,
                    MemberRecommendation.paper_id.in_(paper_ids),
                    MemberRecommendation.status == "selected",
                )
                .order_by(MemberRecommendation.paper_id, MemberRecommendation.score.desc())
            ).all()
            member_ids = {profile.id for _, profile in rec_rows}
            already_pushed_pairs: set[tuple[int, int]] = set()
            if member_ids and not include_pushed:
                pushed_rec_rows = self._session.execute(
                    select(
                        MemberRecommendation.paper_id,
                        MemberRecommendation.member_profile_id,
                    ).where(
                        MemberRecommendation.chat_id == chat_id,
                        MemberRecommendation.paper_id.in_(paper_ids),
                        MemberRecommendation.member_profile_id.in_(member_ids),
                        MemberRecommendation.status == "pushed",
                        MemberRecommendation.job_id != job_id,
                    )
                ).all()
                already_pushed_pairs = {
                    (int(row[0]), int(row[1])) for row in pushed_rec_rows
                }
            match_types: dict[tuple[int, int], str] = {}
            if member_ids:
                type_rows = self._session.execute(
                    select(
                        PaperMatch.paper_id,
                        PaperMatch.member_profile_id,
                        PaperMatch.match_type,
                    ).where(
                        PaperMatch.paper_id.in_(paper_ids),
                        PaperMatch.member_profile_id.in_(member_ids),
                    )
                ).all()
                for paper_id_row, member_id, match_type in type_rows:
                    match_types[(paper_id_row, member_id)] = match_type or MATCH_TYPE_PRECISE
            for recommendation, profile in rec_rows:
                if (recommendation.paper_id, profile.id) in already_pushed_pairs:
                    self._block_recommendation(recommendation, "已在其他扫描中推送")
                    continue
                if recommendation.content_lane == "classic":
                    classic_papers.add(recommendation.paper_id)
                from app.services.direction_evidence import delivery_allowed

                paper = papers_by_id.get(recommendation.paper_id)
                mtype = str(
                    (recommendation.combined_evidence or {}).get("recommendation_match_type")
                    or match_types.get((recommendation.paper_id, profile.id), MATCH_TYPE_PRECISE)
                )
                floor = relevance_threshold(self._settings)
                if paper is None or not delivery_allowed(
                    self._session,
                    self._settings,
                    profile,
                    paper,
                    recommendation.direction_evidence,
                    combined_evidence=recommendation.combined_evidence,
                    threshold=floor,
                    chat_id=chat_id,
                    explicit_request=self._is_requested_search(source_job, profile.open_id),
                ):
                    reason = "全文评审、来源、订阅或经典投递资格复核未通过"
                    needs_recheck = False
                    if paper is not None:
                        relevant, relevance_reason, needs_recheck = relevance_check(
                            self._session,
                            self._settings,
                            profile,
                            paper,
                            recommendation.direction_evidence,
                            recommendation.combined_evidence,
                            floor,
                        )
                        if not relevant:
                            reason = relevance_reason
                    self._block_recommendation(recommendation, reason, recheck=needs_recheck)
                    continue
                members_by_paper.setdefault(recommendation.paper_id, []).append(
                    RecommendedMember(
                        open_id=profile.open_id,
                        score=recommendation.score,
                        reason=recommendation.reason
                        if self._is_requested_search(source_job, profile.open_id)
                        else current_reason(
                            self._session,
                            self._settings,
                            profile,
                            f"{paper.title}\n{paper.abstract}",
                            recommendation.combined_evidence,
                            recommendation.reason,
                            floor,
                        ),
                    )
                )
                mtype = match_types.get((recommendation.paper_id, profile.id), MATCH_TYPE_PRECISE)
                if mtype in (MATCH_TYPE_EXPLORE, MATCH_TYPE_GROUP_POPULAR):
                    explore_papers.add(recommendation.paper_id)
        else:
            open_ids = open_ids_for_chat(self._session, chat_id)
            match_rows = self._session.execute(
                select(PaperMatch, MemberProfile)
                .join(MemberProfile, MemberProfile.id == PaperMatch.member_profile_id)
                .where(
                    PaperMatch.paper_id.in_(paper_ids),
                    MemberProfile.open_id.in_(open_ids),
                    PaperMatch.score >= self._settings.recommendation_threshold,
                )
                .order_by(PaperMatch.paper_id, PaperMatch.score.desc())
            ).all()
            for paper_match, profile in match_rows:
                from app.services.direction_evidence import delivery_allowed, evidence_for_matches

                paper = papers_by_id.get(paper_match.paper_id)
                evidence = (
                    evidence_for_matches(self._session, [paper_match])
                    if self._settings.use_confirmed_directions
                    else {}
                )
                if paper is None or not delivery_allowed(
                    self._session,
                    self._settings,
                    profile,
                    paper,
                    evidence.get(paper_match.id, []),
                    combined_evidence=paper_match.combined_evidence,
                    threshold=relevance_threshold(self._settings),
                    chat_id=chat_id,
                    explicit_request=self._is_requested_search(source_job, profile.open_id),
                ):
                    continue
                members_by_paper.setdefault(paper_match.paper_id, []).append(
                    RecommendedMember(
                        open_id=profile.open_id,
                        score=paper_match.score,
                        reason=paper_match.reason
                        if self._is_requested_search(source_job, profile.open_id)
                        else current_reason(
                            self._session,
                            self._settings,
                            profile,
                            f"{paper.title}\n{paper.abstract}",
                            paper_match.combined_evidence,
                            paper_match.reason,
                            self._settings.recommendation_threshold,
                        ),
                    )
                )
                if (paper_match.match_type or MATCH_TYPE_PRECISE) in (
                    MATCH_TYPE_EXPLORE,
                    MATCH_TYPE_GROUP_POPULAR,
                ):
                    explore_papers.add(paper_match.paper_id)

        # Assemble in-memory
        items: list[DigestItem] = []
        for paper_id in paper_ids:
            if not personalized and paper_id in pushed_paper_ids:
                continue
            paper = papers_by_id.get(paper_id)
            summary = summaries_by_paper.get(paper_id)
            if paper is None or summary is None:
                continue
            members = members_by_paper.get(paper_id, [])
            if not members:
                continue
            items.append(
                DigestItem(
                    paper_id=paper.id,
                    title=paper.title,
                    url=paper.url,
                    summary_zh=summary.summary_zh,
                    members=members,
                    is_explore=paper_id in explore_papers,
                    is_classic=paper_id in classic_papers,
                    keywords=summary.keywords or [],
                    venue=venue_from_raw(paper.raw),
                    source=paper.source,
                    categories=list(paper.categories or []),
                    published_at=paper.published_at,
                    **card_evidence(self._session, paper, self._settings),
                )
            )
        if self._settings.paper_review_enabled:
            items.sort(
                key=lambda item: (
                    -int(any(member.joint for member in item.members)),
                    -(max(member.score for member in item.members) // 5),
                    -(item.quality_score if item.quality_score is not None else -1),
                    -max(member.score for member in item.members),
                    item.paper_id,
                )
            )
        else:
            items.sort(key=lambda item: max(member.score for member in item.members), reverse=True)
        return items if personalized else items[: self._settings.daily_max_papers]

    def _push_digest_direct(
        self,
        job: JobRun,
        chat_id: str,
        items: list[DigestItem],
        *,
        personalized: bool,
    ) -> dict[str, object]:
        """Direct-message mode: DM each member their own digest; group card as fallback."""
        assert self._feishu is not None
        max_items = self._settings.daily_card_max_items

        def _with_members(item: DigestItem, members: list[RecommendedMember]) -> DigestItem:
            return replace(item, members=members)

        # Split the merged digest into per-member views.
        per_member: dict[str, list[DigestItem]] = {}
        for item in items:
            for member in item.members:
                per_member.setdefault(member.open_id, []).append(_with_members(item, [member]))

        message_ids: list[str] = []
        delivered: dict[int, set[str]] = {}
        fallback_members: dict[int, list[RecommendedMember]] = {}
        dm_ok: set[str] = set()
        dm_failed: list[str] = []
        receipt_by_paper: dict[int, str | None] = {}
        dm_message_ids: dict[str, list[str]] = {}
        last_error: Exception | None = None

        for open_id, member_items in per_member.items():
            batches = [
                member_items[index : index + max_items]
                for index in range(0, len(member_items), max_items)
            ]
            failed_from: int | None = None
            for batch_index, batch in enumerate(batches, start=1):
                batch = self._refresh_delivery_items(chat_id, batch, job=job)
                if not batch:
                    continue
                try:
                    message_id = self._feishu.send_card_to_user(
                        open_id,
                        self._with_news_search(
                            job,
                            build_digest_card(
                                merge_same_topic(batch),
                                part=(batch_index, len(batches)),
                                personal=True,
                            ),
                        ),
                    )
                except Exception as exc:
                    logger.warning(
                        "digest DM failed chat=%s member=%s, falling back to group: %s",
                        chat_id,
                        open_id,
                        exc,
                    )
                    failed_from = batch_index - 1
                    last_error = exc
                    break
                if message_id:
                    message_ids.append(message_id)
                    dm_message_ids.setdefault(open_id, []).append(message_id)
                dm_ok.add(open_id)
                for item in batch:
                    delivered.setdefault(item.paper_id, set()).add(open_id)
                    receipt_by_paper.setdefault(item.paper_id, message_id)
            if failed_from is not None:
                dm_failed.append(open_id)
                for batch in batches[failed_from:]:
                    for item in batch:
                        fallback_members.setdefault(item.paper_id, []).append(item.members[0])

        # Undelivered member items fall back to one group card with @mentions.
        group_error: str | None = None
        if fallback_members:
            group_items = [
                _with_members(item, fallback_members[item.paper_id])
                for item in items
                if item.paper_id in fallback_members
            ]
            group_batches = [
                group_items[index : index + max_items]
                for index in range(0, len(group_items), max_items)
            ]
            try:
                for batch_index, batch in enumerate(group_batches, start=1):
                    batch = self._refresh_delivery_items(chat_id, batch, job=job)
                    if not batch:
                        continue
                    message_id = self._feishu.send_card(
                        chat_id,
                        self._with_news_search(
                            job,
                            build_digest_card(batch, part=(batch_index, len(group_batches))),
                        ),
                    )
                    if message_id:
                        message_ids.append(message_id)
                    for item in batch:
                        delivered.setdefault(item.paper_id, set()).update(
                            member.open_id for member in item.members
                        )
                        receipt_by_paper.setdefault(item.paper_id, message_id)
            except Exception as exc:
                group_error = str(exc)[:4000]
                last_error = exc
                logger.exception("digest group fallback failed chat=%s", chat_id)

        now = datetime.now(UTC)
        profile_ids_by_open_id = {
            profile.open_id: profile.id
            for profile in self._session.scalars(
                select(MemberProfile).where(
                    MemberProfile.open_id.in_(open_ids_for_chat(self._session, chat_id))
                )
            )
        }
        for item in items:
            log = self._session.scalar(
                select(PushLog).where(
                    PushLog.job_id == job.id,
                    PushLog.chat_id == chat_id,
                    PushLog.paper_id == item.paper_id,
                )
            )
            if log is None:
                log = PushLog(
                    chat_id=chat_id,
                    paper_id=item.paper_id,
                    job_id=job.id,
                    channel=CHANNEL_DIGEST,
                )
                self._session.add(log)
            log.channel = CHANNEL_DIGEST
            got = delivered.get(item.paper_id, set())
            previous = set(log.pushed_to_open_ids or []) if log.status == "success" else set()
            recipients = previous | got
            if recipients:
                log.status = "success"
                log.message_id = receipt_by_paper.get(item.paper_id) or log.message_id
                if got:
                    log.pushed_at = now
                log.pushed_to_open_ids = sorted(recipients)
                log.error = None
            else:
                failed = any(member.open_id in dm_failed for member in item.members)
                log.status = "failed" if failed else "skipped"
                log.error = group_error or (
                    "direct push failed" if failed else "发送前资格复核后暂无合格接收者"
                )
            if (personalized or item.is_classic) and got:
                delivered_profile_ids = {
                    profile_ids_by_open_id[open_id]
                    for open_id in got
                    if open_id in profile_ids_by_open_id
                }
                recommendations = self._session.scalars(
                    select(MemberRecommendation).where(
                        MemberRecommendation.job_id == job.id,
                        MemberRecommendation.chat_id == chat_id,
                        MemberRecommendation.paper_id == item.paper_id,
                        MemberRecommendation.status == "selected",
                    )
                )
                for recommendation in recommendations:
                    if recommendation.member_profile_id not in delivered_profile_ids:
                        continue
                    recommendation.status = "pushed"
                    recommendation.channel = CHANNEL_DIGEST
                    recommendation.pushed_at = now
                    from app.services.paper_classics import mark_classic_sent

                    mark_classic_sent(self._session, recommendation)
        self._session.flush()
        if personalized:
            failed_profile_ids = {
                profile_ids_by_open_id[open_id]
                for open_id in dm_failed
                if open_id in profile_ids_by_open_id
            }
            for recommendation in self._session.scalars(
                select(MemberRecommendation).where(
                    MemberRecommendation.job_id == job.id,
                    MemberRecommendation.chat_id == chat_id,
                    MemberRecommendation.status == "selected",
                )
            ):
                if recommendation.member_profile_id not in failed_profile_ids:
                    recommendation.status = "skipped"
                    recommendation.combined_evidence = {
                        **(recommendation.combined_evidence or {}),
                        "delivery_blocked_reason": (recommendation.combined_evidence or {}).get(
                            "delivery_blocked_reason", "发送前资格复核后暂无可投递论文"
                        ),
                    }
            delivered_profile_ids = set(
                self._session.scalars(
                    select(MemberRecommendation.member_profile_id).where(
                        MemberRecommendation.job_id == job.id,
                        MemberRecommendation.chat_id == chat_id,
                        MemberRecommendation.status == "pushed",
                    )
                )
            )
            runs = self._session.scalars(
                select(MemberDigestRun).where(
                    MemberDigestRun.job_id == job.id,
                    MemberDigestRun.status.in_(["ready", "failed", "skipped"]),
                )
            )
            for run in runs:
                if run.member_profile_id in delivered_profile_ids:
                    run.status = "pushed"
                    run.error = None
                else:
                    failed = run.member_profile_id in failed_profile_ids
                    run.status = "failed" if failed else "skipped"
                    run.error = (
                        (group_error or "私信及群兜底投递失败")
                        if failed
                        else "发送前资格复核后暂无可投递论文"
                    )
                run.finished_at = now
        self._session.commit()

        if not delivered and last_error is not None:
            raise last_error

        prior_push = (job.result or {}).get("push") or {}
        prior = prior_push.get(chat_id, {}) if isinstance(prior_push, dict) else {}
        prior_ids = (prior.get("message_ids") or []) if isinstance(prior, dict) else []
        all_logs = list(
            self._session.scalars(
                select(PushLog).where(
                    PushLog.job_id == job.id,
                    PushLog.chat_id == chat_id,
                    PushLog.status == "success",
                )
            )
        )
        all_recipients = {open_id for log in all_logs for open_id in log.pushed_to_open_ids or []}
        previous_fallback = (prior.get("fallback_members") or []) if isinstance(prior, dict) else []
        member_receipts = dict(prior.get("dm_message_ids") or {}) if isinstance(prior, dict) else {}
        for open_id, ids in dm_message_ids.items():
            member_receipts[open_id] = list(
                dict.fromkeys([*(member_receipts.get(open_id) or []), *ids])
            )
        all_message_ids = list(dict.fromkeys([*prior_ids, *message_ids]))
        result: dict[str, object] = {
            "count": len(all_logs),
            "mode": "direct",
            "dm_members": len(
                (all_recipients - set(previous_fallback) - set(dm_failed))
                | dm_ok
                | set(member_receipts)
            ),
            "fallback_members": dm_failed,
            "filtered_members": sorted(set(per_member) - dm_ok - set(dm_failed)),
            "message_id": next(iter(all_message_ids), ""),
            "message_ids": all_message_ids,
            "dm_message_ids": member_receipts,
            "summary_sent": bool(all_recipients),
        }
        if group_error:
            result["group_fallback_error"] = group_error
        return result

    def push(
        self,
        job: JobRun,
        result: dict[str, object] | None = None,
        *,
        force: bool = False,
    ) -> dict[str, object]:
        self._check_cancelled()
        job_result = result or job.result
        chats_payload = cast(dict[str, Any], job_result.get("chats", {}))
        prior_push = cast(dict[str, Any], job_result.get("push") or {})
        pushed: dict[str, object] = {}
        for chat_id, chat_payload_value in chats_payload.items():
            self._check_cancelled()
            if self._settings.single_user_mode != (chat_id == LOCAL_CHAT):
                continue
            local = is_local_delivery(self._settings, chat_id)
            chat_payload = cast(dict[str, Any], chat_payload_value)
            prior = prior_push.get(chat_id)
            if (
                isinstance(prior, dict)
                and prior.get("summary_sent")
                and prior.get("status") not in {"rate_limited", "night_queued"}
            ):
                pending = self._session.scalar(
                    select(MemberRecommendation.id)
                    .where(
                        MemberRecommendation.job_id == job.id,
                        MemberRecommendation.chat_id == chat_id,
                        MemberRecommendation.status == "selected",
                    )
                    .limit(1)
                )
                if pending is None or force:
                    pushed[chat_id] = prior
                    continue
            chat_row = self._session.scalar(select(FeishuChat).where(FeishuChat.chat_id == chat_id))

            if not local and not force and chat_row is not None and is_night(chat_row):
                NightQueueService(self._session).enqueue(
                    chat_id=chat_id,
                    job_id=str(job.id),
                    message_type="daily_digest",
                    payload={"job_id": str(job.id)},
                )
                self._session.commit()
                logger.info("night queued push job=%s chat=%s", job.id, chat_id)
                pushed[chat_id] = {
                    **(prior if isinstance(prior, dict) else {}),
                    "count": 0,
                    "status": "night_queued",
                    "summary_sent": False,
                }
                continue

            if not local and not force and self._limiter is not None:
                window = min_interval_seconds(chat_row)
                allowed, wait = self._limiter.allow(f"chat:{chat_id}", window=window)
                if not allowed:
                    logger.info("rate limited push job=%s chat=%s wait=%ss", job.id, chat_id, wait)
                    from app.workers.tasks import retry_push

                    # Keep at most one pending retry per job: unconditional
                    # rescheduling multiplied parallel retry chains, and each
                    # chain re-sent the digest once its window opened.
                    dedupe_key = f"push_retry:{job.id}"
                    scheduled = bool(
                        self._limiter.redis.set(dedupe_key, "1", nx=True, ex=int(wait) + 30)
                    )
                    if scheduled:
                        retry_push.apply_async(kwargs={"job_id": str(job.id)}, countdown=wait)
                    else:
                        logger.info("retry already pending job=%s", job.id)
                    pushed[chat_id] = {
                        **(prior if isinstance(prior, dict) else {}),
                        "count": 0,
                        "status": "rate_limited",
                        "wait_seconds": wait,
                        "summary_sent": False,
                    }
                    continue
                with suppress(Exception):
                    self._limiter.redis.delete(f"push_retry:{job.id}")

            paper_ids = [int(value) for value in chat_payload.get("paper_ids", [])]
            personalized = bool(chat_payload.get("personalized")) and (local or not force)
            coverage_value = chat_payload.get("coverage")
            coverage = (
                {str(key): int(value) for key, value in coverage_value.items()}
                if personalized and isinstance(coverage_value, dict)
                else None
            )
            items = self._build_digest_items(
                job.id,
                chat_id,
                paper_ids,
                personalized=personalized,
                include_pushed=force,
            )
            direct = not local and push_mode(chat_row) == PUSH_MODE_DIRECT
            if not direct:
                items = merge_same_topic(items)
            if personalized and not items:
                self._session.flush()
                statuses = set(
                    self._session.scalars(
                        select(MemberRecommendation.status).where(
                            MemberRecommendation.job_id == job.id,
                            MemberRecommendation.chat_id == chat_id,
                        )
                    )
                )
                if statuses:
                    reason = "already_pushed" if "pushed" in statuses else "no_eligible_items"
                    if "selected" in statuses or "skipped" in statuses:
                        reason = "no_eligible_items"
                        for run in self._session.scalars(
                            select(MemberDigestRun).where(
                                MemberDigestRun.job_id == job.id,
                                MemberDigestRun.status == "ready",
                            )
                        ):
                            run.status = "skipped"
                            run.error = "发送前资格复核后暂无可投递论文"
                    pushed[chat_id] = {
                        **(prior if isinstance(prior, dict) else {}),
                        "count": int(prior.get("count", 0)) if isinstance(prior, dict) else 0,
                        "reason": reason,
                        "summary_sent": "pushed" in statuses,
                    }
                    continue
            if direct:
                # Direct-message mode: no group card, coverage summary is skipped.
                if not items:
                    pushed[chat_id] = {
                        "count": 0,
                        "reason": "no_new_matches",
                        "mode": "direct",
                        "summary_sent": False,
                    }
                    continue
                if self._feishu is None:
                    self._feishu = FeishuService(self._settings)
                pushed[chat_id] = self._push_digest_direct(
                    job, chat_id, items, personalized=personalized
                )
                continue
            if not items and (coverage is None or int(coverage.get("covered_members", 0)) <= 0):
                # Nothing matched and nobody was covered: a bare coverage
                # card would arrive as an empty message, so stay silent.
                pushed[chat_id] = {
                    "count": 0,
                    "reason": "no_new_matches",
                    "summary_sent": False,
                }
                continue
            batches = [
                items[index : index + self._settings.daily_card_max_items]
                for index in range(0, len(items), self._settings.daily_card_max_items)
            ] or [[]]
            message_ids: list[str] = []
            sent_paper_ids: set[int] = set()
            for batch_index, batch in enumerate(batches, start=1):
                had_items = bool(batch)
                batch = self._refresh_delivery_items(chat_id, batch, job=job)
                if had_items and not batch:
                    continue
                logs: list[PushLog] = []
                for item in batch:
                    log = self._session.scalar(
                        select(PushLog).where(
                            PushLog.job_id == job.id,
                            PushLog.chat_id == chat_id,
                            PushLog.paper_id == item.paper_id,
                        )
                    )
                    if log is None:
                        log = PushLog(
                            chat_id=chat_id,
                            paper_id=item.paper_id,
                            job_id=job.id,
                            channel=CHANNEL_DIGEST,
                        )
                        self._session.add(log)
                    log.status = "pending"
                    log.channel = CHANNEL_DIGEST
                    log.error = None
                    logs.append(log)
                self._session.commit()

                try:
                    message_id = None
                    if not local:
                        if self._feishu is None:
                            self._feishu = FeishuService(self._settings)
                        message_id = self._feishu.send_card(
                            chat_id,
                            self._with_news_search(
                                job,
                                build_digest_card(
                                    batch,
                                    coverage=coverage if batch_index == 1 else None,
                                    part=(batch_index, len(batches)),
                                ),
                            ),
                        )
                    now = datetime.now(UTC)
                    if message_id:
                        message_ids.append(message_id)
                    for log, item in zip(logs, batch, strict=True):
                        sent_paper_ids.add(item.paper_id)
                        log.status = "success"
                        log.message_id = message_id
                        log.pushed_at = now
                        log.channel = CHANNEL_DIGEST
                        log.pushed_to_open_ids = [member.open_id for member in item.members]
                        if personalized or item.is_classic:
                            recommendations = self._session.scalars(
                                select(MemberRecommendation).where(
                                    MemberRecommendation.job_id == job.id,
                                    MemberRecommendation.chat_id == chat_id,
                                    MemberRecommendation.paper_id == item.paper_id,
                                    MemberRecommendation.status == "selected",
                                    MemberRecommendation.member_profile_id.in_(
                                        select(MemberProfile.id).where(
                                            MemberProfile.open_id.in_(
                                                [member.open_id for member in item.members]
                                            )
                                        )
                                    ),
                                )
                            )
                            for recommendation in recommendations:
                                recommendation.status = "pushed"
                                recommendation.channel = CHANNEL_DIGEST
                                recommendation.pushed_at = now
                                from app.services.paper_classics import mark_classic_sent

                                mark_classic_sent(self._session, recommendation)
                    self._session.commit()
                except Exception as exc:
                    self._session.rollback()
                    for log in logs:
                        refreshed = self._session.get(PushLog, log.id)
                        if refreshed is not None:
                            refreshed.status = "failed"
                            refreshed.error = str(exc)[:4000]
                    self._session.commit()
                    raise

            self._session.flush()
            if personalized:
                for run in self._session.scalars(
                    select(MemberDigestRun).where(
                        MemberDigestRun.job_id == job.id, MemberDigestRun.status == "ready"
                    )
                ):
                    sent = self._session.scalar(
                        select(MemberRecommendation.id)
                        .where(
                            MemberRecommendation.job_id == job.id,
                            MemberRecommendation.member_profile_id == run.member_profile_id,
                            MemberRecommendation.status == "pushed",
                        )
                        .limit(1)
                    )
                    run.status = "pushed" if sent is not None else "skipped"
                    run.error = None if sent is not None else "发送前原始相关性或推荐资格复核未通过"
                    run.finished_at = datetime.now(UTC)
            logs = list(
                self._session.scalars(
                    select(PushLog).where(
                        PushLog.job_id == job.id,
                        PushLog.chat_id == chat_id,
                        PushLog.status == "success",
                    )
                )
            )
            all_ids = list(
                dict.fromkeys(
                    [
                        *((prior.get("message_ids") or []) if isinstance(prior, dict) else []),
                        *[log.message_id for log in logs if log.message_id],
                        *message_ids,
                    ]
                )
            )
            pushed[chat_id] = {
                "count": len({log.paper_id for log in logs}),
                "message_id": next(iter(all_ids), ""),
                "message_ids": all_ids,
                "summary_sent": bool(logs) if local else bool(all_ids),
                **({"status": "published"} if local and logs else {}),
            }
        merged_result = {**job_result, "push": pushed}
        mark_job_completed(job, merged_result)
        self._session.commit()
        return merged_result
