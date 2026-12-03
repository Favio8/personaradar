"""Deterministic and bounded semantic grouping of the same fact."""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from pydantic import ValidationError

TRACKING_KEYS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "fbclid",
    "gclid",
}
_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")
RULE_VERSION = "content-events-v2"


class PairClassifier(Protocol):
    def __call__(self, left: ContentRecord, right: ContentRecord) -> PairJudgement: ...


@dataclass(frozen=True, slots=True)
class PairJudgement:
    relation: str
    confidence: float
    left_evidence: str = ""
    right_evidence: str = ""


@dataclass(slots=True)
class ContentRecord:
    key: str
    title: str
    summary: str
    url: str
    original_url: str | None = None
    doi: str | None = None
    provider_item_id: str | None = None
    story_id: str | None = None
    published_at: datetime | None = None
    content_updated_at: datetime | None = None
    source_name: str = ""
    version: str = ""
    first_party: bool = False
    subjects: tuple[str, ...] = ()
    action: str = ""
    object: str = ""
    event_date: str = ""
    evidence: str = ""
    kind: str = "news"
    diagnostic: str = ""


@dataclass(slots=True)
class FactGroup:
    fact_key: str
    event_key: str
    representative_key: str
    member_keys: list[str] = field(default_factory=list)
    relation: str = "same_fact"


def canonical_content_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return raw
    query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in TRACKING_KEYS
    ]
    host = parsed.hostname.lower()
    if parsed.port:
        host = f"{host}:{parsed.port}"
    path = parsed.path or ""
    return urlunparse((parsed.scheme.lower(), host, path, "", urlencode(query), ""))


def desktop_news_key(url: str, item_id: int) -> str:
    try:
        canonical = canonical_content_url(url)
    except ValueError:
        canonical = ""
    return hashlib.sha256((canonical or f"item:{item_id}").encode()).hexdigest()


def identity_hash(namespace: str, value: str) -> str:
    return hashlib.sha256(f"{namespace}\n{value}".encode()).hexdigest()


def _tokens(text: str) -> set[str]:
    return {match.group(0).lower() for match in _TOKEN_RE.finditer(text or "")}


def jaccard(left: str, right: str) -> float:
    a = _tokens(left)
    b = _tokens(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def strong_document_key(record: ContentRecord) -> str | None:
    keys = identity_keys(record)
    return keys[0] if keys else None


def identity_keys(record: ContentRecord) -> list[str]:
    keys: list[str] = []
    if record.provider_item_id:
        keys.append(f"aihot_item:{record.provider_item_id}")
    doi = (record.doi or "").strip().lower()
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi)
    if not doi:
        match = re.match(r"https?://(?:dx\.)?doi\.org/(10\.[^\s]+)", record.url, re.I)
        doi = match.group(1).lower() if match else ""
    if re.fullmatch(r"10\.\d{4,9}/\S+", doi):
        keys.append(f"doi:{doi}")
    original = canonical_content_url(record.original_url or "")
    if original:
        keys.append(f"canonical_url:{original}")
    url = canonical_content_url(record.url)
    if url:
        keys.append(f"canonical_url:{url}")
    return list(dict.fromkeys(keys))


def _event_key(record: ContentRecord, document_key: str) -> str:
    if record.story_id:
        return f"story:{record.story_id}"
    return f"doc:{document_key}"


def _fact_fingerprint(record: ContentRecord) -> str:
    published = record.published_at.date().isoformat() if record.published_at else ""
    raw = "|".join(
        [
            normalize_piece(record.title),
            record.version.strip().lower(),
            published,
            strong_document_key(record) or record.key,
        ]
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def normalize_piece(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip().lower())


def _compatible(left: ContentRecord, right: ContentRecord, *, semantic: bool = False) -> bool:
    left_version = left.version.strip().lower()
    right_version = right.version.strip().lower()
    if left_version and right_version and left_version != right_version:
        return False
    # Verbatim action/object strings differ across paraphrases and languages. A validated
    # same_fact judgement may resolve those differences, but never a version/date conflict.
    for name in ("event_date",) if semantic else ("action", "object", "event_date"):
        a, b = normalize_piece(getattr(left, name)), normalize_piece(getattr(right, name))
        if a and b and a != b:
            return False
    return not (left.subjects and right.subjects and not set(left.subjects) & set(right.subjects))


def group_content_facts(
    records: list[ContentRecord],
    *,
    classifier: PairClassifier | None = None,
    max_pairs: int = 20,
    confidence: float = 0.9,
    semantic_enabled: bool = True,
    now: datetime | None = None,
    window_days: int = 7,
) -> list[FactGroup]:
    """Group records. Same document and confirmed same_fact share a fact slot."""
    if not records:
        return []
    parent: dict[str, str] = {record.key: record.key for record in records}
    event_of: dict[str, str] = {}
    by_key = {record.key: record for record in records}

    def find(key: str) -> str:
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    def union(left: str, right: str) -> None:
        a, b = find(left), find(right)
        if a != b:
            parent[b] = a

    doc_owner: dict[str, str] = {}
    for record in records:
        document_key = strong_document_key(record) or f"solo:{record.key}"
        event_of[record.key] = _event_key(record, document_key)
        for identity in identity_keys(record):
            owner = doc_owner.get(identity)
            if owner is None:
                doc_owner[identity] = record.key
            elif _compatible(by_key[find(owner)], record):
                union(owner, record.key)
            else:
                record.diagnostic = "identity_conflict"
                event_of[record.key] = event_of[owner]

    pairs = 0
    compared: set[tuple[str, ...]] = set()
    if semantic_enabled and classifier is not None and max_pairs > 0:
        moment = now or datetime.now(UTC)

        def recent(item: ContentRecord) -> bool:
            published = item.published_at
            if published is None:
                return False
            published = published if published.tzinfo else published.replace(tzinfo=UTC)
            return moment - timedelta(days=window_days) < published <= moment

        ordered = sorted(
            [item for item in records if recent(item) and item.subjects],
            key=lambda item: item.published_at.timestamp() if item.published_at else 0,
            reverse=True,
        )
        for record in ordered:
            candidates = sorted(
                [
                    other
                    for other in ordered
                    if other.key != record.key
                    and set(record.subjects) & set(other.subjects)
                    and (
                        jaccard(record.title, other.title) >= 0.2
                        or bool(record.version and record.version == other.version)
                        or len(set(record.subjects) & set(other.subjects)) >= 2
                    )
                ],
                key=lambda other: (-jaccard(record.title, other.title), other.key),
            )[:5]
            for other in candidates:
                if pairs >= max_pairs:
                    break
                if find(record.key) == find(other.key):
                    continue
                # Compare fixed group representatives, never transitively merge through a member.
                record = by_key[find(record.key)]
                other = by_key[find(other.key)]
                pair = tuple(sorted((record.key, other.key)))
                if pair in compared:
                    continue
                compared.add(pair)
                pairs += 1
                try:
                    judgement = classifier(record, other)
                except Exception:
                    record.diagnostic = other.diagnostic = "semantic_error"
                    continue
                supported = (
                    bool(judgement.left_evidence)
                    and bool(judgement.right_evidence)
                    and judgement.left_evidence in f"{record.title}\n{record.summary}"
                    and judgement.right_evidence in f"{other.title}\n{other.summary}"
                )
                if (
                    judgement.relation == "same_fact"
                    and judgement.confidence >= confidence
                    and _compatible(record, other, semantic=True)
                    and supported
                ):
                    union(record.key, other.key)
                    old = event_of[other.key]
                    event_of = {
                        k: event_of[record.key] if v == old else v for k, v in event_of.items()
                    }
                elif (
                    judgement.relation == "development"
                    and supported
                    and judgement.confidence >= confidence
                ):
                    shared = event_of[record.key] if record.story_id else event_of[other.key]
                    old_events = {event_of[record.key], event_of[other.key]}
                    event_of = {k: shared if v in old_events else v for k, v in event_of.items()}
                    event_of[record.key] = shared
                    event_of[other.key] = shared
            if pairs >= max_pairs:
                for pending in ordered:
                    if not pending.diagnostic:
                        pending.diagnostic = "budget_limited"
                break

    buckets: dict[str, list[ContentRecord]] = {}
    for record in records:
        buckets.setdefault(find(record.key), []).append(record)
    groups: list[FactGroup] = []
    for members in buckets.values():
        representative = _choose_representative(members)
        groups.append(
            FactGroup(
                fact_key=_fact_fingerprint(representative),
                event_key=event_of[representative.key],
                representative_key=representative.key,
                member_keys=[item.key for item in members],
                relation="same_fact" if len(members) > 1 else "single",
            )
        )
    return groups


def _choose_representative(members: list[ContentRecord]) -> ContentRecord:
    first = members[0]
    same_aihot_item = (
        bool(first.provider_item_id)
        and all(item.provider_item_id == first.provider_item_id for item in members)
    ) or (
        urlparse(first.url).hostname == "aihot.news"
        and all(
            canonical_content_url(item.url) == canonical_content_url(first.url) for item in members
        )
    )
    if same_aihot_item:

        def version_rank(item: ContentRecord) -> tuple[float, int, str]:
            stamp = item.content_updated_at or item.published_at
            return (
                -(stamp.timestamp() if stamp else 0),
                int(item.key) if item.key.isdigit() else 0,
                item.key,
            )

        return min(members, key=version_rank)

    def rank(item: ContentRecord) -> tuple[int, int, float, str]:
        published = (
            item.published_at.timestamp() if item.published_at is not None else float("-inf")
        )
        return (1 if item.first_party else 0, len(item.summary or ""), published, item.key)

    return sorted(members, key=rank, reverse=True)[0]


def select_visible_representatives(
    groups: list[FactGroup],
    visible_keys: set[str],
) -> list[FactGroup]:
    selected: list[FactGroup] = []
    for group in groups:
        visible = [key for key in group.member_keys if key in visible_keys]
        if not visible:
            continue
        representative = (
            group.representative_key if group.representative_key in visible else visible[0]
        )
        selected.append(
            FactGroup(
                fact_key=group.fact_key,
                event_key=group.event_key,
                representative_key=representative,
                member_keys=visible,
                relation=group.relation,
            )
        )
    return selected


def group_with_llm(
    records: list[ContentRecord],
    llm: Any,
    settings: Any,
    *,
    cache: Any = None,
    now: datetime | None = None,
) -> list[FactGroup]:
    """Validate extracted facts and copied quotes before bounded pair decisions."""
    if not settings.event_dedup_enabled or settings.event_dedup_max_pairs == 0:
        return group_content_facts(records, semantic_enabled=False)
    moment = now or datetime.now(UTC)
    recent = [
        r
        for r in records
        if r.published_at is not None
        and moment - timedelta(days=settings.event_dedup_window_days)
        < r.published_at.replace(tzinfo=r.published_at.tzinfo or UTC)
        <= moment
    ]
    for offset in range(0, len(recent), 8):
        batch = recent[offset : offset + 8]
        try:
            extracted = llm.extract_content_facts(
                [{"key": r.key, "title": r.title, "summary": r.summary[:4500]} for r in batch]
            )
            by_key = {str(row["key"]): row for row in extracted}
            for record in batch:
                row = by_key.get(record.key, {})
                text = f"{record.title}\n{record.summary}"
                quote = str(row.get("evidence") or "")
                subjects = row.get("subjects") or []
                if not quote or quote not in text or not isinstance(subjects, list):
                    record.diagnostic = "unsupported_extraction"
                    continue
                record.subjects = tuple(
                    normalize_piece(str(s))
                    for s in subjects
                    if str(s).casefold() in text.casefold() and str(s).strip()
                )
                record.evidence = quote
                for name in ("action", "object", "version", "event_date"):
                    value = str(row.get(name) or "")
                    if value and value.casefold() not in text.casefold():
                        record.diagnostic = "unsupported_extraction"
                        record.subjects = ()
                        break
                    setattr(record, name, value)
        except Exception:
            for record in batch:
                record.diagnostic = "semantic_error"

    calls = 0

    def classify(left: ContentRecord, right: ContentRecord) -> PairJudgement:
        nonlocal calls
        texts = [f"{left.title}\n{left.summary}", f"{right.title}\n{right.summary}"]
        fingerprint = hashlib.sha256(
            json.dumps(
                [RULE_VERSION, str(llm.model_in_use()), sorted(texts)],
                ensure_ascii=False,
            ).encode()
        ).hexdigest()
        key = "content-pair:" + fingerprint
        value = None
        if cache is not None:
            try:
                raw = cache.get(key)
                value = json.loads(raw) if raw else None
            except Exception:
                pass
        # Cache canonical ordering so quote direction cannot swap on a cache hit.
        ordered = sorted(texts)
        if not valid_pair_evidence(value, ordered):
            if value is not None and cache is not None:
                with contextlib.suppress(Exception):
                    cache.delete(key)
            value = None
            for attempt in range(2):
                if calls >= settings.event_dedup_max_pairs:
                    left.diagnostic = right.diagnostic = "budget_limited"
                    return PairJudgement("uncertain", 0)
                calls += 1
                payload = {"left": ordered[0], "right": ordered[1]}
                if attempt:
                    payload["evidence_requirement"] = (
                        "Previous response had invalid evidence. Copy a nonempty contiguous "
                        "substring from EACH corresponding input. Never insert ellipses, "
                        "paraphrases or join separated spans. Return uncertain if unsupported."
                    )
                try:
                    answers = llm.classify_content_pairs([payload])
                except (ValidationError, json.JSONDecodeError):
                    answers = []
                candidate = answers[0] if isinstance(answers, list) and len(answers) == 1 else None
                if valid_pair_evidence(candidate, ordered):
                    value = candidate
                    break
            if value is None:
                left.diagnostic = right.diagnostic = "unsupported_pair_evidence"
                return PairJudgement("uncertain", 0)
            if cache is not None:
                with contextlib.suppress(Exception):
                    cache.set(key, json.dumps(value), ex=7 * 86400)
        assert isinstance(value, dict)
        a, b = str(value.get("left_evidence") or ""), str(value.get("right_evidence") or "")
        if texts != ordered:
            a, b = b, a
        return PairJudgement(str(value["relation"]), float(value["confidence"]), a, b)

    return group_content_facts(
        records,
        classifier=classify,
        now=moment,
        max_pairs=settings.event_dedup_max_pairs,
        confidence=settings.event_dedup_confidence,
        window_days=settings.event_dedup_window_days,
    )


def valid_pair_evidence(value: Any, texts: list[str]) -> bool:
    """Validate cache hits and model output before either can support a merge."""
    if not isinstance(value, dict) or not isinstance(value.get("relation"), str):
        return False
    if value["relation"] not in {
        "same_fact",
        "development",
        "different",
        "uncertain",
    }:
        return False
    confidence = value.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        return False
    if not 0 <= confidence <= 1 or not math.isfinite(confidence):
        return False
    return all(
        isinstance(value.get(key), str) and bool(value[key].strip()) and value[key] in text
        for key, text in zip(("left_evidence", "right_evidence"), texts, strict=True)
    )


def _carry_publisher_history(session: Any, fact_id: str, old_event: str, new_event: str) -> None:
    """Regrouping facts must not make previously seen publishers look new."""
    if old_event == new_event:
        return
    from sqlalchemy import func, select
    from sqlalchemy.dialects.postgresql import insert

    from app.db.models import HotObservation, HotPublisherFirstSeen

    histories = session.scalars(
        select(HotPublisherFirstSeen).where(
            HotPublisherFirstSeen.event_id == old_event,
            select(HotObservation.id)
            .where(
                HotObservation.fact_id == fact_id,
                HotObservation.feed_id == HotPublisherFirstSeen.feed_id,
                HotObservation.publisher_key == HotPublisherFirstSeen.publisher_key,
            )
            .exists(),
        )
    )
    for history in histories:
        statement = insert(HotPublisherFirstSeen).values(
            event_id=new_event,
            feed_id=history.feed_id,
            publisher_key=history.publisher_key,
            first_observed_at=history.first_observed_at,
            first_source_at=history.first_source_at,
            bootstrap=history.bootstrap,
        )
        session.execute(
            statement.on_conflict_do_update(
                constraint="uq_hot_publisher_first_seen",
                set_={
                    "first_observed_at": func.least(
                        HotPublisherFirstSeen.first_observed_at,
                        statement.excluded.first_observed_at,
                    ),
                    "first_source_at": func.least(
                        HotPublisherFirstSeen.first_source_at, statement.excluded.first_source_at
                    ),
                    "bootstrap": HotPublisherFirstSeen.bootstrap | statement.excluded.bootstrap,
                },
            )
        )


def persist_fact_groups(
    session: Any, records: list[ContentRecord], groups: list[FactGroup]
) -> dict[str, str]:
    """Short, serialized identity transaction; all model work must precede this call."""
    from uuid import uuid4

    from sqlalchemy import select, text, update

    from app.db.models import ContentEvent, ContentFact, ContentIdentity, HotObservation, NewsItem

    if session.bind.dialect.name == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(72919041)"))
    records_by_key = {r.key: r for r in records}
    values = {key for r in records for key in identity_keys(r)}
    hashes = {identity_hash(*value.split(":", 1)): value for value in values}
    identities = list(
        session.scalars(
            select(ContentIdentity).where(
                ContentIdentity.identity_hash.in_(hashes or [""]),
            )
        )
    )
    identities_by_key = {f"{i.namespace}:{i.identity_value}": i for i in identities}
    facts = {
        f.id: f
        for f in session.scalars(
            select(ContentFact)
            .where(
                ContentFact.id.in_({i.fact_id for i in identities} or [""]),
            )
            .order_by(ContentFact.id)
            .with_for_update()
        )
    }
    event_ids: dict[str, str] = {}
    assigned: dict[str, str] = {}
    for group in groups:
        members = [records_by_key[k] for k in group.member_keys]
        keys = {key for r in members for key in identity_keys(r)}
        known = sorted({identities_by_key[k].fact_id for k in keys if k in identities_by_key})
        representative = records_by_key[group.representative_key]
        conflicting = [
            fid
            for fid in known
            if any(
                normalize_piece(str(facts[fid].facts.get(name) or ""))
                and normalize_piece(getattr(representative, name))
                and normalize_piece(str(facts[fid].facts[name]))
                != normalize_piece(getattr(representative, name))
                for name in ("version", "action", "object", "event_date")
            )
        ]
        if conflicting:
            representative.diagnostic = "identity_conflict"
            event_ids.setdefault(group.event_key, facts[conflicting[0]].event_id)
            known = [fid for fid in known if fid not in conflicting]
        fact = facts.get(known[0]) if known else None
        if fact is not None:
            event_id = fact.event_id
            event_ids.setdefault(group.event_key, event_id)
        else:
            event_id = event_ids.get(group.event_key, "")
            if not event_id and representative.story_id:
                event = session.scalar(
                    select(ContentEvent).where(
                        ContentEvent.external_namespace == "aihot_story",
                        ContentEvent.external_id == representative.story_id,
                    )
                )
                event_id = event.id if event else ""
            if not event_id:
                event_id = str(uuid4())
                session.add(
                    ContentEvent(
                        id=event_id,
                        title=representative.title,
                        external_namespace="aihot_story" if representative.story_id else None,
                        external_id=representative.story_id,
                        first_seen_at=representative.published_at,
                        latest_at=representative.published_at,
                    )
                )
                session.flush()
            event_ids[group.event_key] = event_id
            fact = ContentFact(
                id=str(uuid4()),
                event_id=event_id,
                fingerprint=group.fact_key,
                facts={
                    "subjects": list(representative.subjects),
                    "action": representative.action,
                    "object": representative.object,
                    "version": representative.version,
                    "event_date": representative.event_date,
                    "evidence": representative.evidence,
                },
                rule_version=RULE_VERSION,
            )
            prior = session.scalar(
                select(ContentFact).where(
                    ContentFact.event_id == event_id, ContentFact.fingerprint == group.fact_key
                )
            )
            if prior is not None:
                fact = prior
            else:
                session.add(fact)
                session.flush()
            facts[fact.id] = fact
        target_event = event_ids[group.event_key]
        if fact.event_id != target_event:
            _carry_publisher_history(session, fact.id, fact.event_id, target_event)
            fact.event_id = target_event
        # Merge known same-fact identities in a stable order while retaining item IDs.
        for duplicate_id in known[1:]:
            duplicate = facts[duplicate_id]
            a, b = str(fact.facts.get("version") or ""), str(duplicate.facts.get("version") or "")
            if a and b and a != b:
                continue
            _carry_publisher_history(session, duplicate_id, duplicate.event_id, target_event)
            session.execute(
                update(ContentIdentity)
                .where(ContentIdentity.fact_id == duplicate_id)
                .values(fact_id=fact.id)
            )
            session.execute(
                update(NewsItem)
                .where(NewsItem.event_fact_id == duplicate_id)
                .values(event_fact_id=fact.id)
            )
            session.execute(
                update(HotObservation)
                .where(HotObservation.fact_id == duplicate_id)
                .values(fact_id=fact.id)
            )
        for record in members:
            assigned[record.key] = fact.id
            for key in identity_keys(record):
                namespace, value = key.split(":", 1)
                if key not in identities_by_key:
                    identity = ContentIdentity(
                        namespace=namespace,
                        identity_value=value,
                        identity_hash=identity_hash(namespace, value),
                        fact_id=fact.id,
                        content_hash=hashlib.sha256(record.summary.encode()).hexdigest(),
                    )
                    session.add(identity)
                    identities_by_key[key] = identity
                elif identities_by_key[key].fact_id == fact.id:
                    identities_by_key[key].content_hash = hashlib.sha256(
                        record.summary.encode()
                    ).hexdigest()
    session.flush()
    return assigned
