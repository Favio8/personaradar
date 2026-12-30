from __future__ import annotations

import logging
import math
import re
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session, object_session
from sqlalchemy.orm.attributes import flag_modified

from app.db.models import MemberProfile, ProfileEvent
from app.services.commands import split_topics

logger = logging.getLogger(__name__)

W: dict[str, float] = {
    "interested": 0.3,
    "deep_dive": 0.5,
    "zotero_saved": 0.4,
    "not_relevant": 0.2,
    "comment_positive": 0.4,
    "comment_negative": 0.3,
    "search": 0.1,
    "daily_decay": 0.98,
    "min_weight": 0.1,
    "temp_days": 7,
    "half_life_days": 30,
    "inferred_cap": 0.8,
    "event_ttl_days": 90,
}

FEEDBACK_EVENT_TYPES = {
    "interested": "feedback_interested",
    "deep_dive": "feedback_deep_dive",
    "not_relevant": "feedback_not_relevant",
    "comment_positive": "feedback_comment",
    "comment_negative": "feedback_comment_negative",
}

# Event types whose topics count against the member (inferred negative_topics).
NEGATIVE_EVENT_TYPES = frozenset({"feedback_not_relevant", "feedback_comment_negative"})


def empty_profile_data() -> dict[str, Any]:
    return {
        "explicit": {"directions": [], "negative_topics": []},
        "inferred": {"directions": [], "negative_topics": []},
        "temporary": {"directions": []},
    }


def _normalize_profile_data(raw: Any) -> dict[str, Any]:
    data: dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
    base = empty_profile_data()
    for layer in ("explicit", "inferred"):
        layer_value = data.get(layer)
        layer_data: dict[str, Any] = layer_value if isinstance(layer_value, dict) else {}
        base[layer] = {
            "directions": list(layer_data.get("directions") or []),
            "negative_topics": list(layer_data.get("negative_topics") or []),
        }
    temp_value = data.get("temporary")
    temp: dict[str, Any] = temp_value if isinstance(temp_value, dict) else {}
    base["temporary"] = {"directions": list(temp.get("directions") or [])}
    return base


def ensure_profile_data(profile: MemberProfile) -> dict[str, Any]:
    base = _normalize_profile_data(profile.profile_data)
    profile.profile_data = base
    return base


def _lock_profile_row(session: Session, profile: MemberProfile) -> None:
    """Acquire a FOR UPDATE lock on the profile row and refresh unedited profile_data."""
    session_obj: object = session
    if not isinstance(session_obj, Session) or profile.id is None:
        return
    state = sa_inspect(profile, raiseerr=False)
    has_local_data_edit = bool(
        state is not None and state.attrs.profile_data.history.has_changes()
    )
    with session_obj.no_autoflush:
        latest_data = session_obj.scalar(
            select(MemberProfile.profile_data)
            .where(MemberProfile.id == profile.id)
            .with_for_update()
        )
    if not has_local_data_edit and isinstance(latest_data, dict):
        profile.profile_data = dict(latest_data)


def _flag(profile: MemberProfile) -> None:
    flag_modified(profile, "profile_data")


def _topic_items(names: list[str], weight: float = 1.0) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for name in names:
        clean = name.strip()
        if not clean:
            continue
        key = clean.casefold()
        if key in seen:
            continue
        seen.add(key)
        items.append({"name": clean, "weight": weight})
    return items


def sync_explicit_layer(profile: MemberProfile) -> None:
    data = ensure_profile_data(profile)
    directions = (profile.research_direction or "").splitlines()
    directions.extend(profile.keywords or [])
    data["explicit"] = {
        "directions": _topic_items(directions, 1.0),
        "negative_topics": _topic_items(list(profile.negative_keywords or []), 1.0),
    }
    profile.profile_data = data
    _flag(profile)


def record_event(
    session: Session,
    member_profile_id: int,
    event_type: str,
    payload: dict[str, Any] | None = None,
) -> ProfileEvent:
    event = ProfileEvent(
        member_profile_id=member_profile_id,
        event_type=event_type,
        payload=payload,
    )
    session.add(event)
    return event


def record_admin_update(profile: MemberProfile, source: str = "admin") -> ProfileEvent | None:
    session = object_session(profile)
    if session is not None and profile.id is not None:
        _lock_profile_row(session, profile)
    sync_explicit_layer(profile)
    if session is None or profile.id is None:
        return None
    event = record_event(
        session,
        profile.id,
        "admin_update",
        {
            "source": source,
            "research_direction": profile.research_direction,
            "keywords": list(profile.keywords or []),
            "negative_keywords": list(profile.negative_keywords or []),
        },
    )
    # Explicit settings are person-shared: fan them out to other chats.
    from app.services.profiles import propagate_explicit_profile

    propagate_explicit_profile(profile)
    return event


def record_feedback_event(
    session: Session,
    member_profile_id: int,
    paper_id: int,
    action: str,
    topics: list[str] | None = None,
) -> ProfileEvent | None:
    event_type = FEEDBACK_EVENT_TYPES.get(action)
    if event_type is None:
        return None
    delta_key = action if action in W else "search"
    event = record_event(
        session,
        member_profile_id,
        event_type,
        {
            "paper_id": paper_id,
            "topics": [item["name"] for item in _topic_items(topics or [])],
            "weight_delta": W[delta_key],
        },
    )
    # Record the serialized action time, not the start of a transaction waiting for the lock.
    event.created_at = datetime.now(UTC)
    return event


def record_zotero_saved_event(
    session: Session,
    member_profile_id: int,
    paper_id: int,
    topics: list[str] | None = None,
) -> ProfileEvent | None:
    # Serialize simultaneous saves with an exclusive row lock before checking the event.
    session.execute(
        select(MemberProfile.id)
        .where(MemberProfile.id == member_profile_id)
        .with_for_update()
    )
    existing = session.scalar(
        select(ProfileEvent.id).where(
            ProfileEvent.member_profile_id == member_profile_id,
            ProfileEvent.event_type == "zotero_saved",
            ProfileEvent.payload["paper_id"].as_integer() == paper_id,
        )
    )
    if existing is not None:
        return None
    event = record_event(
        session,
        member_profile_id,
        "zotero_saved",
        {
            "paper_id": paper_id,
            "topics": [item["name"] for item in _topic_items(topics or [])],
            "weight_delta": W["zotero_saved"],
            "source": "zotero_manual",
        },
    )
    session.flush()
    update_inferred_profile(session, member_profile_id)
    return event


def _load_profile_for_update(session: Session, member_profile_id: int) -> MemberProfile | None:
    # Unit tests occasionally pass a lightweight mock session that only implements .get().
    session_obj: object = session
    if isinstance(session_obj, Session):
        profile = session_obj.get(MemberProfile, member_profile_id)
        if profile is not None:
            _lock_profile_row(session_obj, profile)
        return profile
    return session.get(MemberProfile, member_profile_id)


def record_search_event(
    session: Session,
    member_profile_id: int,
    search_query: str,
) -> ProfileEvent:
    topics = split_topics(search_query) or [part for part in search_query.split() if part.strip()]
    event = record_event(
        session,
        member_profile_id,
        "search",
        {
            "search_query": search_query,
            "topics": topics,
            "weight_delta": W["search"],
        },
    )
    profile = _load_profile_for_update(session, member_profile_id)
    if profile is not None and topics:
        data = ensure_profile_data(profile)
        expires = (datetime.now(UTC).date() + timedelta(days=int(W["temp_days"]))).isoformat()
        temporary = {
            str(item.get("name", "")).casefold(): dict(item)
            for item in data["temporary"]["directions"]
            if isinstance(item, dict)
        }
        for topic in topics:
            folded = topic.casefold()
            # Renewed topics belong at the recent end before enforcing the cap.
            entry = temporary.pop(folded, {"name": topic, "weight": 0.6})
            temporary[folded] = {**entry, "expires_at": expires}
        data["temporary"]["directions"] = list(temporary.values())[-20:]
        profile.profile_data = data
        _flag(profile)
    return event


def _parse_event_time(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _clamp_inferred(weight: float) -> float:
    return max(0.0, min(float(W["inferred_cap"]), weight))


_ARXIV_BROAD_CATEGORY_RE = re.compile(
    r"^(?:cs|stat|math|physics|q-bio|q-fin|econ|eess)\.[a-z]{2,4}$",
    re.IGNORECASE,
)
_GENERIC_INFERRED_TOPICS = frozenset(
    {
        "ai",
        "artificial intelligence",
        "machine learning",
        "deep learning",
        "neural network",
        "neural networks",
        "large language model",
        "large language models",
        "language model",
        "language models",
        "llm",
        "llms",
        "agent",
        "agents",
        "ai agent",
        "ai agents",
        "benchmark",
        "benchmarks",
        "evaluation",
        "framework",
        "system",
        "systems",
        "dataset",
        "datasets",
        "reasoning",
        "optimization",
        "generation",
        "representation",
        "training",
        "inference",
        "model",
        "models",
        "大模型",
        "大语言模型",
        "人工智能",
        "机器学习",
        "深度学习",
        "基准测试",
        "评估",
    }
)


def is_generic_inferred_topic(term: str) -> bool:
    """Return True for broad subject codes or generic AI buzzwords that pollute inferred weights."""
    cleaned = term.strip().casefold()
    if not cleaned or len(cleaned) < 2:
        return True
    if _ARXIV_BROAD_CATEGORY_RE.match(cleaned):
        return True
    return cleaned in _GENERIC_INFERRED_TOPICS


def update_inferred_profile(session: Session, member_profile_id: int) -> dict[str, Any]:
    profile = _load_profile_for_update(session, member_profile_id)
    if profile is None:
        return {}

    data = ensure_profile_data(profile)
    ninety_ago = datetime.now(UTC) - timedelta(days=int(W["event_ttl_days"]))
    events = list(
        session.scalars(
            select(ProfileEvent)
            .where(
                ProfileEvent.member_profile_id == member_profile_id,
                ProfileEvent.created_at >= ninety_ago,
            )
            .order_by(ProfileEvent.created_at.asc(), ProfileEvent.id.asc())
        )
    )

    topic_weights: dict[str, float] = {}
    neg_topic_weights: dict[str, float] = {}
    topic_labels: dict[str, str] = {}
    neg_topic_labels: dict[str, str] = {}
    lam = math.log(2) / W["half_life_days"]
    now = datetime.now(UTC)

    latest_interest: dict[int, ProfileEvent] = {}
    latest_deep_dive: dict[int, ProfileEvent] = {}
    latest_not_relevant_idx: dict[int, int] = {}
    interest_types = {"feedback_interested", "feedback_not_relevant"}
    for idx, event in enumerate(events):
        paper_id = event.payload.get("paper_id") if isinstance(event.payload, dict) else None
        if isinstance(paper_id, int) and not isinstance(paper_id, bool):
            if event.event_type in interest_types:
                latest_interest[paper_id] = event
            if event.event_type == "feedback_not_relevant":
                latest_not_relevant_idx[paper_id] = idx
            if event.event_type == "feedback_deep_dive":
                latest_deep_dive[paper_id] = event

    for idx, event in enumerate(events):
        payload = event.payload if isinstance(event.payload, dict) else {}
        paper_id = payload.get("paper_id")
        if isinstance(paper_id, int) and not isinstance(paper_id, bool):
            if event.event_type in interest_types and latest_interest[paper_id] is not event:
                continue
            if event.event_type == "feedback_deep_dive":
                if latest_deep_dive[paper_id] is not event:
                    continue
                current_interest = latest_interest.get(paper_id)
                if (
                    current_interest is not None
                    and current_interest.event_type == "feedback_not_relevant"
                    and paper_id in latest_not_relevant_idx
                    and idx < latest_not_relevant_idx[paper_id]
                ):
                    continue
        raw_topics = payload.get("topics")
        topics: list[str] = []
        if isinstance(raw_topics, list):
            topics = [str(item).strip() for item in raw_topics if str(item).strip()]
        elif payload.get("topic"):
            topics = [str(payload["topic"]).strip()]
        if not topics:
            continue
        created = _parse_event_time(event.created_at)
        days = max(0.0, (now - created).total_seconds() / 86400)
        decay = math.exp(-lam * days)
        try:
            raw_delta = payload.get("weight_delta", 0)
            base_delta = float(str(raw_delta))
        except (TypeError, ValueError):
            base_delta = 0.0
        if not math.isfinite(base_delta) or base_delta <= 0:
            continue
        delta = base_delta * decay
        if not math.isfinite(delta) or delta <= 0:
            continue
        is_neg = event.event_type in NEGATIVE_EVENT_TYPES
        target = neg_topic_weights if is_neg else topic_weights
        labels = neg_topic_labels if is_neg else topic_labels
        seen_in_event: set[str] = set()
        # Drop overly broad category codes / generic AI buzzwords when specific topics exist.
        specific_topics = [t for t in topics if not is_generic_inferred_topic(t)]
        effective_topics = specific_topics if specific_topics else []
        for topic in effective_topics:
            key = topic.casefold()
            if key in seen_in_event:
                continue
            seen_in_event.add(key)
            labels.setdefault(key, topic)
            target[key] = target.get(key, 0.0) + delta

    inferred_dirs_pairs = [
        (topic_labels[key], round(_clamp_inferred(weight), 2))
        for key, weight in topic_weights.items()
        if weight >= W["min_weight"]
    ]
    inferred_dirs_pairs.sort(key=lambda pair: pair[1], reverse=True)
    inferred_dirs = [{"name": name, "weight": weight} for name, weight in inferred_dirs_pairs[:20]]

    inferred_neg_pairs = [
        (neg_topic_labels[key], round(_clamp_inferred(weight), 2))
        for key, weight in neg_topic_weights.items()
        if weight >= W["min_weight"]
    ]
    inferred_neg_pairs.sort(key=lambda pair: pair[1], reverse=True)
    inferred_neg = [{"name": name, "weight": weight} for name, weight in inferred_neg_pairs[:10]]

    today = datetime.now(UTC).date()
    temporary: list[dict[str, Any]] = []
    for item in data["temporary"]["directions"]:
        if not isinstance(item, dict):
            continue
        expires_raw = item.get("expires_at")
        if expires_raw:
            try:
                expires = date.fromisoformat(str(expires_raw)[:10])
            except ValueError:
                continue
            if expires < today:
                continue
        temporary.append(item)

    data["inferred"] = {"directions": inferred_dirs, "negative_topics": inferred_neg}
    data["temporary"]["directions"] = temporary
    profile.profile_data = data
    _flag(profile)
    return data


def daily_decay_all(session: Session) -> dict[str, int]:
    profiles_touched = 0
    last_id = 0
    batch_size = 100
    while True:
        profiles = list(
            session.scalars(
                select(MemberProfile)
                .where(MemberProfile.enabled.is_(True), MemberProfile.id > last_id)
                .order_by(MemberProfile.id)
                .limit(batch_size)
                .with_for_update()
            )
        )
        if not profiles:
            break
        for profile in profiles:
            data = ensure_profile_data(profile)
            inferred = data.get("inferred", {})
            for list_name in ("directions", "negative_topics"):
                items = inferred.get(list_name) if isinstance(inferred, dict) else []
                kept: list[dict[str, Any]] = []
                if isinstance(items, list):
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        try:
                            weight = float(item.get("weight", 0)) * W["daily_decay"]
                        except (TypeError, ValueError):
                            continue
                        weight = round(weight, 4)
                        if weight >= W["min_weight"]:
                            kept.append({"name": str(item.get("name", "")), "weight": weight})
                if isinstance(inferred, dict):
                    inferred[list_name] = kept
            data["inferred"] = (
                inferred
                if isinstance(inferred, dict)
                else {"directions": [], "negative_topics": []}
            )
            today = datetime.now(UTC).date()
            temporary: list[dict[str, Any]] = []
            for item in data["temporary"]["directions"]:
                if not isinstance(item, dict):
                    continue
                expires_raw = item.get("expires_at")
                if expires_raw:
                    try:
                        if date.fromisoformat(str(expires_raw)[:10]) < today:
                            continue
                    except ValueError:
                        continue
                temporary.append(item)
            data["temporary"]["directions"] = temporary
            profile.profile_data = data
            _flag(profile)
            profiles_touched += 1
        session.flush()
        next_id = profiles[-1].id
        if isinstance(session, Session):
            session.commit()
        if next_id is None or next_id <= last_id:
            break
        last_id = next_id

    cutoff = datetime.now(UTC) - timedelta(days=int(W["event_ttl_days"]))
    # An expired save no longer contributes weight, but still identifies a repeat save.
    result = session.execute(
        delete(ProfileEvent).where(
            ProfileEvent.created_at < cutoff, ProfileEvent.event_type != "zotero_saved"
        )
    )
    purged = int(getattr(result, "rowcount", 0) or 0)
    return {"profiles": profiles_touched, "purged_events": purged}


def _unique_sorted(items: list[tuple[str, float]], limit: int | None) -> list[str]:
    best: dict[str, float] = {}
    labels: dict[str, str] = {}
    for name, weight in items:
        key = name.casefold()
        if weight > best.get(key, -1.0):
            best[key] = weight
            labels[key] = name
    ordered = sorted(best.items(), key=lambda pair: pair[1], reverse=True)
    if limit is not None:
        ordered = ordered[:limit]
    return [labels[key] for key, _ in ordered]


def build_context_keywords(
    profile: MemberProfile,
) -> tuple[str, list[str], list[str]]:
    data = _normalize_profile_data(profile.profile_data)
    positives: list[tuple[str, float]] = []
    negatives: list[tuple[str, float]] = []

    today = datetime.now(UTC).date()

    def collect(layer: str, list_name: str, target: list[tuple[str, float]], cap: float) -> None:
        layer_data = data.get(layer)
        if not isinstance(layer_data, dict):
            return
        items = layer_data.get(list_name)
        if not isinstance(items, list):
            return
        for item in items:
            if not isinstance(item, dict):
                continue
            if layer == "temporary" and item.get("expires_at"):
                try:
                    if date.fromisoformat(str(item["expires_at"])[:10]) < today:
                        continue
                except ValueError:
                    continue
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            try:
                weight = min(cap, float(item.get("weight", 0)))
            except (TypeError, ValueError):
                weight = 0.0
            if weight >= W["min_weight"]:
                target.append((name, weight))

    collect("explicit", "directions", positives, 1.0)
    collect("temporary", "directions", positives, 0.8)
    collect("inferred", "directions", positives, float(W["inferred_cap"]))
    # Hard exclusions come ONLY from explicit user-authored negatives, never inferred ones.
    collect("explicit", "negative_topics", negatives, 1.0)

    for keyword in profile.keywords or []:
        clean = keyword.strip()
        if clean:
            positives.append((clean, 1.0))
    for keyword in profile.negative_keywords or []:
        clean = keyword.strip()
        if clean:
            negatives.append((clean, 1.0))

    direction = (profile.research_direction or "").strip()
    negative_keywords = _unique_sorted(negatives, None)
    explicitly_excluded = {word.strip().casefold() for word in negative_keywords if word.strip()}
    positive_keywords = _unique_sorted(
        [item for item in positives if item[0].casefold() not in explicitly_excluded], 12,
    )
    if not positive_keywords and direction:
        positive_keywords = [
            word for word in (split_topics(direction) or [direction])
            if word.casefold() not in explicitly_excluded
        ]
    return direction, positive_keywords, negative_keywords


def build_inferred_negative_topics(
    profile: MemberProfile,
    *,
    positive_terms: Iterable[str] = (),
) -> list[str]:
    """Return soft inferred negative topics for LLM guidance, never for hard exclusion.

    Any inferred negative topic overlapping with explicit positive keywords,
    explicit directions, or caller-supplied confirmed direction terms is stripped.
    """
    data = _normalize_profile_data(profile.profile_data)
    inferred_layer = data.get("inferred")
    raw_items = inferred_layer.get("negative_topics") if isinstance(inferred_layer, dict) else []
    if not isinstance(raw_items, list) or not raw_items:
        return []

    explicit_positives: set[str] = set()
    direction = (profile.research_direction or "").strip()
    if direction:
        explicit_positives.add(direction.casefold())
        for part in split_topics(direction):
            if part.strip():
                explicit_positives.add(part.strip().casefold())
    for keyword in profile.keywords or []:
        if keyword.strip():
            explicit_positives.add(keyword.strip().casefold())
    explicit_layer = data.get("explicit")
    if isinstance(explicit_layer, dict):
        for item in explicit_layer.get("directions") or []:
            if isinstance(item, dict) and str(item.get("name", "")).strip():
                explicit_positives.add(str(item["name"]).strip().casefold())
    for term in positive_terms:
        clean = str(term).strip()
        if clean:
            explicit_positives.add(clean.casefold())

    explicit_negatives = {
        word.strip().casefold() for word in (profile.negative_keywords or []) if word.strip()
    }
    if isinstance(explicit_layer, dict):
        for item in explicit_layer.get("negative_topics") or []:
            if isinstance(item, dict) and str(item.get("name", "")).strip():
                explicit_negatives.add(str(item["name"]).strip().casefold())

    def _overlaps_positive(folded: str) -> bool:
        for pos in explicit_positives:
            if folded == pos:
                return True
            if len(folded) >= 2 and len(pos) >= 2 and (folded in pos or pos in folded):
                return True
        return False

    candidates: list[tuple[str, float]] = []
    cap = float(W["inferred_cap"])
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        try:
            weight = min(cap, float(item.get("weight", 0)))
        except (TypeError, ValueError):
            weight = 0.0
        if weight < W["min_weight"]:
            continue
        folded = name.casefold()
        if folded in explicit_negatives or _overlaps_positive(folded):
            continue
        candidates.append((name, weight))
    return _unique_sorted(candidates, 10)
