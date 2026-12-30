"""Personal followed authors/venues/sources and their matching rules."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.db.models import (
    MemberNewsFeedPref,
    NewsFeed,
    Paper,
    PaperSummary,
)
from app.db.models_follows import (
    FollowedEntity,
    FollowGroupBinding,
    MemberFollow,
    MemberPaperSourcePref,
    WebSourceWatch,
)
from app.services.news_feeds import (
    MEMBER_WEB,
    NewsFeedPrefError,
    effective_feed_ids_for_open_id,
    hostname_as_name,
    normalize_feed_url,
    save_member_feed_prefs,
)

FOLLOW_MIN_SCORE = 55
FOLLOW_AUTHOR_BOOST = 15
FOLLOW_AUTHOR_NAME_ONLY_BOOST = 6
FOLLOW_VENUE_BOOST = 12
FOLLOW_BOOST_CAP = 20

_VENUE_ALIASES: tuple[tuple[str, str], ...] = (
    ("neural information processing systems", "neurips"),
    ("neurips", "neurips"),
    ("nips", "neurips"),
    ("computer vision and pattern recognition", "cvpr"),
    ("cvpr", "cvpr"),
    ("international conference on computer vision", "iccv"),
    ("iccv", "iccv"),
    ("european conference on computer vision", "eccv"),
    ("eccv", "eccv"),
    ("international conference on learning representations", "iclr"),
    ("iclr", "iclr"),
    ("international conference on machine learning", "icml"),
    ("icml", "icml"),
    ("association for computational linguistics", "acl"),
    ("conference on empirical methods in natural language processing", "emnlp"),
    ("emnlp", "emnlp"),
    ("naacl", "naacl"),
    ("aaai", "aaai"),
    ("ijcai", "ijcai"),
    ("knowledge discovery and data mining", "kdd"),
    ("kdd", "kdd"),
    ("sigir", "sigir"),
    ("the web conference", "www"),
    ("www", "www"),
    ("acm multimedia", "mm"),
    ("pattern analysis and machine intelligence", "tpami"),
    ("tpami", "tpami"),
    ("journal of machine learning research", "jmlr"),
    ("jmlr", "jmlr"),
)

_STOP_VENUE_WORDS = re.compile(
    r"\b(proceedings|proc|of|the|conference|international|annual|on|workshop|symposium)\b"
)
_AUTHOR_SUFFIX = re.compile(r"\b(jr|sr)\.?\b")
_NON_WORD = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)


def normalize_author(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "").casefold()
    text = _AUTHOR_SUFFIX.sub(" ", text)
    text = _NON_WORD.sub(" ", text)
    tokens = [token for token in text.split() if token]
    return " ".join(sorted(tokens))


def normalize_authors(values: list[str] | None) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values or []:
        key = normalize_author(str(value))
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def normalize_venue(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "").casefold()
    text = text.replace("&", " and ")
    text = re.sub(r"\b(19|20)\d{2}\b", " ", text)
    text = re.sub(r"\b\d{1,3}(st|nd|rd|th)\b", " ", text)
    text = text.replace("proceedings of the", " ").replace("proceedings of", " ")
    text = _NON_WORD.sub(" ", text)
    text = " ".join(text.split())
    for alias, key in _VENUE_ALIASES:
        if re.search(rf"\b{re.escape(alias)}\b", text):
            return key
    text = _STOP_VENUE_WORDS.sub(" ", text)
    return " ".join(text.split())


def extract_venue_key(raw: dict[str, Any] | None) -> str | None:
    if not isinstance(raw, dict):
        return None
    venue = str(raw.get("venue") or "").strip()
    journal = str(raw.get("journal_ref") or "").strip()
    comment = str(raw.get("comment") or "").strip()
    for candidate in (venue, journal):
        if candidate:
            key = normalize_venue(candidate)
            if key:
                return key
    if comment:
        lowered = comment.casefold()
        for alias, key in _VENUE_ALIASES:
            if re.search(rf"\b{re.escape(alias)}\b", lowered):
                return key
        if "accepted" in lowered or "to appear" in lowered:
            key = normalize_venue(comment)
            if key:
                return key
    return None


def paper_author_keys(paper: Paper) -> set[str]:
    keys = {str(item) for item in (paper.authors_norm or []) if str(item).strip()}
    if keys:
        return keys
    return set(normalize_authors(list(paper.authors or [])))


def paper_author_ids(paper: Paper) -> set[str]:
    raw = paper.raw if isinstance(paper.raw, dict) else {}
    values = raw.get("author_ids")
    if not isinstance(values, list):
        return set()
    return {str(value) for value in values if value}


def paper_venue_key(paper: Paper) -> str | None:
    if paper.venue_key:
        return paper.venue_key
    return extract_venue_key(paper.raw)


@dataclass(frozen=True, slots=True)
class FollowKeys:
    author_keys: frozenset[str] = frozenset()
    venue_keys: frozenset[str] = frozenset()
    feed_ids: frozenset[int] = frozenset()
    author_names: dict[str, str] = field(default_factory=dict)
    venue_names: dict[str, str] = field(default_factory=dict)
    name_only_authors: frozenset[str] = frozenset()
    s2_author_ids: frozenset[str] = frozenset()
    author_id_names: dict[str, str] = field(default_factory=dict)
    venue_alias_keys: dict[str, str] = field(default_factory=dict)


def merge_follow_keys(*values: FollowKeys | None) -> FollowKeys:
    authors: set[str] = set()
    venues: set[str] = set()
    feeds: set[int] = set()
    author_names: dict[str, str] = {}
    venue_names: dict[str, str] = {}
    name_only: set[str] = set()
    s2_ids: set[str] = set()
    author_id_names: dict[str, str] = {}
    venue_alias_keys: dict[str, str] = {}
    for value in values:
        if value is None:
            continue
        authors.update(value.author_keys)
        venues.update(value.venue_keys)
        feeds.update(value.feed_ids)
        author_names.update(value.author_names)
        venue_names.update(value.venue_names)
        name_only.update(value.name_only_authors)
        s2_ids.update(value.s2_author_ids)
        author_id_names.update(value.author_id_names)
        venue_alias_keys.update(value.venue_alias_keys)
    return FollowKeys(
        author_keys=frozenset(authors),
        venue_keys=frozenset(venues),
        feed_ids=frozenset(feeds),
        author_names=author_names,
        venue_names=venue_names,
        name_only_authors=frozenset(name_only),
        s2_author_ids=frozenset(s2_ids),
        author_id_names=author_id_names,
        venue_alias_keys=venue_alias_keys,
    )


def _warnings_for_entity(
    entity: FollowedEntity,
    *,
    kind: str,
    display_name: str,
    metadata: dict[str, Any],
) -> list[str]:
    warnings: list[str] = []
    if entity.display_name and entity.display_name.casefold() != display_name.casefold():
        warnings.append("已存在同名/相似实体，已合并到现有条目")
    if kind == "author" and not metadata.get("s2_author_id") and not metadata.get("orcid"):
        warnings.append("仅按姓名匹配，可能为同名作者；建议补充机构、S2 ID 或 ORCID")
    return warnings


def _source_entity(
    session: Session,
    *,
    open_id: str,
    payload: Any,
) -> tuple[FollowedEntity, list[str]]:
    feed_url = (getattr(payload, "feed_url", None) or "").strip()
    homepage = (getattr(payload, "homepage", None) or "").strip()
    if not feed_url and not homepage:
        raise ValueError("关注实验室/网站需要 RSS 或主页地址")
    web_only = not feed_url
    try:
        normalized_url = normalize_feed_url(feed_url or homepage)
    except Exception as exc:
        label = "主页" if web_only else "RSS"
        raise ValueError(f"{label}地址无效：{exc}") from exc
    existing_feed = session.scalar(select(NewsFeed).where(NewsFeed.url == normalized_url))
    if (
        existing_feed is not None
        and existing_feed.visibility == "private"
        and existing_feed.owner_open_id not in (None, open_id)
    ):
        raise ValueError("该源已被其他成员私有订阅")

    feed: NewsFeed | None = existing_feed
    if not web_only:
        effective = effective_feed_ids_for_open_id(session, open_id)
        feeds = [(feed_id, True) for feed_id in effective]
        try:
            save_member_feed_prefs(
                session,
                open_id,
                feeds=feeds,
                add_url=normalized_url,
                add_name=(
                    getattr(payload, "feed_name", None) or getattr(payload, "display_name", None)
                ),
            )
        except NewsFeedPrefError as exc:
            raise ValueError(str(exc)) from exc
        feed = session.scalar(select(NewsFeed).where(NewsFeed.url == normalized_url))
        if feed is None:
            raise ValueError("RSS 源创建失败")
        if feed.visibility != "official":
            feed.visibility = "private"
            if not feed.owner_open_id:
                feed.owner_open_id = open_id
    elif feed is None:
        feed = NewsFeed(
            name=(getattr(payload, "display_name", None) or hostname_as_name(normalized_url))[:255],
            url=normalized_url,
            homepage=normalized_url,
            source_kind=MEMBER_WEB,
            visibility="private",
            owner_open_id=open_id,
            enabled=True,
        )
        session.add(feed)
        session.flush()
    if feed is None:
        raise ValueError("关注源创建失败")

    key = f"feed:{feed.id}"
    web_watch = bool(web_only and feed.source_kind == MEMBER_WEB)
    entity = session.scalar(
        select(FollowedEntity).where(
            FollowedEntity.kind == "source", FollowedEntity.canonical_key == key
        )
    )
    if entity is None:
        entity = FollowedEntity(
            kind="source",
            canonical_key=key,
            display_name=(getattr(payload, "display_name", None) or feed.name)[:255],
            aliases=[],
            metadata_json={
                "feed_id": feed.id,
                "homepage": feed.homepage or feed.url,
                "web_watch": web_watch,
            },
            created_by_open_id=open_id,
        )
        session.add(entity)
        session.flush()
    elif web_watch:
        entity.metadata_json = {**(entity.metadata_json or {}), "web_watch": True}
    if web_watch:
        watch = session.scalar(
            select(WebSourceWatch).where(WebSourceWatch.entity_id == entity.id)
        )
        if watch is None:
            session.add(
                WebSourceWatch(
                    entity_id=entity.id,
                    feed_id=feed.id,
                    url=normalized_url,
                    enabled=True,
                )
            )
            session.flush()
    return entity, []


def create_follow(
    session: Session,
    *,
    open_id: str,
    payload: Any,
) -> tuple[FollowedEntity, MemberFollow, list[str]]:
    kind = str(payload.kind)
    entity: FollowedEntity | None
    if kind == "source":
        entity, warnings = _source_entity(session, open_id=open_id, payload=payload)
    else:
        display_name = str(payload.display_name).strip()
        if not display_name:
            raise ValueError("名称不能为空")
        if kind == "author":
            canonical_key = normalize_author(display_name)
            metadata: dict[str, Any] = {
                "s2_author_id": getattr(payload, "s2_author_id", None) or None,
                "orcid": getattr(payload, "orcid", None) or None,
                "name_only": not (
                    getattr(payload, "s2_author_id", None) or getattr(payload, "orcid", None)
                ),
            }
        elif kind == "venue":
            canonical_key = normalize_venue(display_name)
            metadata = {"homepage": getattr(payload, "homepage", None) or None}
        else:
            raise ValueError("不支持的关注类型")
        if not canonical_key:
            raise ValueError("名称无法规范化")
        entity = session.scalar(
            select(FollowedEntity).where(
                FollowedEntity.kind == kind,
                FollowedEntity.canonical_key == canonical_key,
            )
        )
        warnings = []
        if entity is None:
            entity = FollowedEntity(
                kind=kind,
                canonical_key=canonical_key,
                display_name=display_name[:255],
                aliases=list(getattr(payload, "aliases", []) or [])[:20],
                metadata_json=metadata,
                created_by_open_id=open_id,
            )
            session.add(entity)
            session.flush()
        else:
            warnings = _warnings_for_entity(
                entity, kind=kind, display_name=display_name, metadata=metadata
            )
            aliases = list(entity.aliases or [])
            if display_name not in aliases and display_name != entity.display_name:
                aliases.append(display_name)
                entity.aliases = aliases[:20]
            if metadata.get("s2_author_id") or metadata.get("orcid"):
                entity.metadata_json = {**(entity.metadata_json or {}), **metadata}
    if entity is None:
        raise ValueError("关注实体创建失败")
    follow = session.scalar(
        select(MemberFollow).where(
            MemberFollow.open_id == open_id,
            MemberFollow.entity_id == entity.id,
        )
    )
    if follow is None:
        follow = MemberFollow(
            open_id=open_id,
            entity_id=entity.id,
            enabled=True,
            source="self",
        )
        session.add(follow)
    else:
        follow.enabled = True
    session.flush()
    return entity, follow, warnings


def list_follows(
    session: Session, open_id: str, *, kind: str | None = None
) -> list[dict[str, Any]]:
    query = (
        select(MemberFollow, FollowedEntity)
        .join(FollowedEntity, FollowedEntity.id == MemberFollow.entity_id)
        .where(MemberFollow.open_id == open_id, FollowedEntity.status == "active")
        .order_by(FollowedEntity.kind, FollowedEntity.display_name)
    )
    if kind:
        query = query.where(FollowedEntity.kind == kind)
    result: list[dict[str, Any]] = []
    for follow, entity in session.execute(query).all():
        metadata = entity.metadata_json or {}
        result.append(
            {
                "follow_id": follow.id,
                "entity_id": entity.id,
                "kind": entity.kind,
                "display_name": entity.display_name,
                "canonical_key": entity.canonical_key,
                "aliases": list(entity.aliases or []),
                "metadata": metadata,
                "enabled": bool(follow.enabled),
                "weight": float(follow.weight),
                "name_only": bool(metadata.get("name_only")),
                "feed_id": metadata.get("feed_id"),
            }
        )
    return result


def get_follow(session: Session, open_id: str, follow_id: int) -> MemberFollow | None:
    return session.scalar(
        select(MemberFollow)
        .join(FollowedEntity, FollowedEntity.id == MemberFollow.entity_id)
        .where(MemberFollow.id == follow_id, MemberFollow.open_id == open_id)
    )


def update_follow(
    session: Session,
    *,
    open_id: str,
    follow_id: int,
    enabled: bool | None,
    weight: float | None,
    aliases: list[str] | None = None,
) -> dict[str, Any] | None:
    follow = get_follow(session, open_id, follow_id)
    if follow is None:
        return None
    if enabled is not None:
        follow.enabled = enabled
    if weight is not None:
        follow.weight = weight
    entity = session.get(FollowedEntity, follow.entity_id)
    if entity is None:
        return None
    if enabled is not None and entity.kind == "source":
        binding = session.scalar(
            select(FollowGroupBinding.id).where(FollowGroupBinding.entity_id == entity.id)
        )
        for watch in session.scalars(
            select(WebSourceWatch).where(WebSourceWatch.entity_id == entity.id)
        ):
            watch.enabled = bool(enabled or binding is not None)
    if aliases is not None:
        entity.aliases = list(
            dict.fromkeys(str(alias).strip()[:255] for alias in aliases if str(alias).strip())
        )[:20]
    session.flush()
    return {
        "follow_id": follow.id,
        "entity_id": entity.id,
        "kind": entity.kind,
        "display_name": entity.display_name,
        "enabled": bool(follow.enabled),
        "weight": float(follow.weight),
        "aliases": list(entity.aliases or []),
    }


def delete_follow(session: Session, *, open_id: str, follow_id: int) -> bool:
    follow = get_follow(session, open_id, follow_id)
    if follow is None:
        return False
    entity = session.get(FollowedEntity, follow.entity_id)
    if entity is not None:
        from app.db.models import MemberProfile, ProfileEvent

        profile = session.scalar(
            select(MemberProfile).where(MemberProfile.open_id == open_id)
        )
        if profile is not None:
            session.add(
                ProfileEvent(
                    member_profile_id=profile.id,
                    event_type="follow_removed",
                    payload={
                        "kind": entity.kind,
                        "canonical_key": entity.canonical_key,
                    },
                )
            )
    if entity is not None and entity.kind == "source":
        feed_id = (entity.metadata_json or {}).get("feed_id")
        if isinstance(feed_id, int):
            pref = session.scalar(
                select(MemberNewsFeedPref).where(
                    MemberNewsFeedPref.open_id == open_id,
                    MemberNewsFeedPref.feed_id == feed_id,
                )
            )
            if pref is not None:
                session.delete(pref)
            binding = session.scalar(
                select(FollowGroupBinding.id).where(
                    FollowGroupBinding.entity_id == entity.id
                )
            )
            if binding is None:
                watch = session.scalar(
                    select(WebSourceWatch).where(
                        WebSourceWatch.entity_id == entity.id,
                        WebSourceWatch.feed_id == feed_id,
                    )
                )
                if watch is not None:
                    session.delete(watch)
                feed = session.get(NewsFeed, feed_id)
                if (
                    feed is not None
                    and feed.source_kind == MEMBER_WEB
                    and feed.owner_open_id == open_id
                ):
                    feed.enabled = False
    session.delete(follow)
    session.flush()
    return True


def follow_keys_by_open_id(
    session: Session, open_ids: list[str]
) -> dict[str, FollowKeys]:
    if not open_ids:
        return {}
    rows = session.execute(
        select(MemberFollow.open_id, FollowedEntity)
        .join(FollowedEntity, FollowedEntity.id == MemberFollow.entity_id)
        .where(
            MemberFollow.open_id.in_(open_ids),
            MemberFollow.enabled.is_(True),
            FollowedEntity.status == "active",
        )
    ).all()
    author_keys: dict[str, set[str]] = {}
    venue_keys: dict[str, set[str]] = {}
    feed_ids: dict[str, set[int]] = {}
    author_names: dict[str, dict[str, str]] = {}
    venue_names: dict[str, dict[str, str]] = {}
    name_only: dict[str, set[str]] = {}
    s2_ids: dict[str, set[str]] = {}
    author_id_names: dict[str, dict[str, str]] = {}
    venue_alias_keys: dict[str, dict[str, str]] = {}
    for open_id, entity in rows:
        metadata = entity.metadata_json or {}
        if entity.kind == "author":
            author_keys.setdefault(open_id, set()).add(entity.canonical_key)
            author_names.setdefault(open_id, {})[entity.canonical_key] = entity.display_name
            if metadata.get("name_only"):
                name_only.setdefault(open_id, set()).add(entity.canonical_key)
            s2_id = str(metadata.get("s2_author_id") or "").strip()
            if s2_id:
                s2_ids.setdefault(open_id, set()).add(s2_id)
                author_id_names.setdefault(open_id, {})[s2_id] = entity.display_name
        elif entity.kind == "venue":
            venue_keys.setdefault(open_id, set()).add(entity.canonical_key)
            venue_names.setdefault(open_id, {})[entity.canonical_key] = entity.display_name
            for alias in entity.aliases or []:
                alias_key = normalize_venue(str(alias))
                if alias_key and alias_key != entity.canonical_key:
                    venue_alias_keys.setdefault(open_id, {})[
                        alias_key
                    ] = entity.canonical_key
        elif entity.kind == "source":
            feed_id = metadata.get("feed_id")
            if isinstance(feed_id, int):
                feed_ids.setdefault(open_id, set()).add(feed_id)
    return {
        open_id: FollowKeys(
            author_keys=frozenset(author_keys.get(open_id, set())),
            venue_keys=frozenset(venue_keys.get(open_id, set())),
            feed_ids=frozenset(feed_ids.get(open_id, set())),
            author_names=author_names.get(open_id, {}),
            venue_names=venue_names.get(open_id, {}),
            name_only_authors=frozenset(name_only.get(open_id, set())),
            s2_author_ids=frozenset(s2_ids.get(open_id, set())),
            author_id_names=author_id_names.get(open_id, {}),
            venue_alias_keys=venue_alias_keys.get(open_id, {}),
        )
        for open_id in open_ids
    }


def apply_follow_boost(
    paper: Paper,
    keys: FollowKeys,
    *,
    score: int,
    reason: str,
    matched_keywords: list[str],
    combined_evidence: dict[str, Any],
) -> tuple[int, str, list[str], dict[str, Any], bool]:
    if not keys.author_keys and not keys.venue_keys and not keys.s2_author_ids:
        return score, reason, matched_keywords, combined_evidence, False
    authors = paper_author_keys(paper)
    paper_ids = paper_author_ids(paper)
    venue = paper_venue_key(paper)
    author_hits = sorted(authors & keys.author_keys)
    s2_hits = sorted(paper_ids & keys.s2_author_ids)
    venue_hit_key = None
    if venue:
        venue_hit_key = (
            venue
            if venue in keys.venue_keys
            else keys.venue_alias_keys.get(venue)
        )
    if not author_hits and not s2_hits and venue_hit_key is None:
        return score, reason, matched_keywords, combined_evidence, False
    corroborated = venue_hit_key is not None or score >= 50
    boost = 0
    labels: list[str] = []
    hits: list[dict[str, Any]] = []
    if author_hits or s2_hits:
        boost += FOLLOW_AUTHOR_BOOST if corroborated else FOLLOW_AUTHOR_NAME_ONLY_BOOST
        for key in author_hits:
            name = keys.author_names.get(key, key)
            labels.append(f"关注作者『{name}』")
            hits.append(
                {
                    "kind": "author",
                    "key": key,
                    "display_name": name,
                    "name_only": key in keys.name_only_authors,
                }
            )
        for s2_id in s2_hits:
            name = keys.author_id_names.get(s2_id, s2_id)
            labels.append(f"关注作者『{name}』")
            hits.append(
                {
                    "kind": "author",
                    "key": f"s2:{s2_id}",
                    "display_name": name,
                    "name_only": False,
                }
            )
    if venue_hit_key is not None:
        boost += FOLLOW_VENUE_BOOST
        name = keys.venue_names.get(venue_hit_key, venue_hit_key)
        labels.append(f"关注会议/期刊『{name}』")
        hits.append({"kind": "venue", "key": venue_hit_key, "display_name": name})
    boost = min(boost, FOLLOW_BOOST_CAP)
    new_score = min(100, max(0, score) + boost)
    if new_score < FOLLOW_MIN_SCORE:
        new_score = FOLLOW_MIN_SCORE
    new_reason = "；".join(labels)
    if reason:
        new_reason = f"{new_reason}；{reason}"
    new_keywords = list(
        dict.fromkeys(
            [
                *matched_keywords,
                *[f"author:{hit['key']}" for hit in hits if hit["kind"] == "author"],
                *[f"venue:{hit['key']}" for hit in hits if hit["kind"] == "venue"],
            ]
        )
    )
    evidence = dict(combined_evidence or {})
    evidence["follow_hits"] = hits
    evidence["follow_base_score"] = score
    return new_score, new_reason, new_keywords, evidence, True


def apply_news_follow_boost(
    *,
    author: str,
    title: str,
    summary: str,
    keys: FollowKeys,
    score: int,
    reason: str,
    combined_evidence: dict[str, Any],
) -> tuple[int, str, dict[str, Any], bool]:
    if not keys.author_keys and not keys.venue_keys:
        return score, reason, combined_evidence, False
    author_key = normalize_author(author)
    author_hit = author_key in keys.author_keys
    corpus = f"{title}\n{summary}".casefold()
    venue_hit = next(
        (
            key
            for key, name in keys.venue_names.items()
            if name.casefold() in corpus or key in corpus
        ),
        None,
    )
    if not author_hit and venue_hit is None:
        return score, reason, combined_evidence, False
    labels: list[str] = []
    hits: list[dict[str, Any]] = []
    boost = 0
    if author_hit:
        boost += 10
        name = keys.author_names.get(author_key, author_key)
        labels.append(f"关注作者『{name}』")
        hits.append({"kind": "author", "key": author_key, "display_name": name})
    if venue_hit is not None:
        boost += 8
        name = keys.venue_names.get(venue_hit, venue_hit)
        labels.append(f"关注会议/期刊『{name}』")
        hits.append({"kind": "venue", "key": venue_hit, "display_name": name})
    new_score = min(100, max(0, score) + min(boost, 15))
    new_reason = "；".join(labels)
    if reason:
        new_reason = f"{new_reason}；{reason}"
    evidence = dict(combined_evidence or {})
    evidence["follow_hits"] = hits
    evidence["follow_base_score"] = score
    return new_score, new_reason, evidence, True


def follow_delivery_allowed(
    session: Session,
    *,
    open_id: str,
    paper: Paper,
    combined_evidence: dict[str, Any] | None,
    threshold: int,
    chat_id: str | None = None,
) -> bool:
    hits = (combined_evidence or {}).get("follow_hits")
    if not hits:
        return True
    keys = follow_keys_by_open_id(session, [open_id]).get(open_id)
    if chat_id:
        from app.services.follow_groups import group_follow_keys

        keys = merge_follow_keys(keys, group_follow_keys(session, chat_id))
    if keys is None:
        return False
    authors = paper_author_keys(paper)
    paper_ids = paper_author_ids(paper)
    venue = paper_venue_key(paper)
    current = False
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        key = str(hit.get("key") or "")
        if hit.get("kind") == "author":
            if key.startswith("s2:"):
                if key[3:] in paper_ids and key[3:] in keys.s2_author_ids:
                    current = True
            elif key in authors and key in keys.author_keys:
                current = True
        if (
            hit.get("kind") == "venue"
            and key in keys.venue_keys
            and (venue == key or keys.venue_alias_keys.get(str(venue)) == key)
        ):
            current = True
    if current:
        return True
    base_score = int((combined_evidence or {}).get("follow_base_score") or 0)
    return base_score >= max(1, threshold)


def follow_matches(
    session: Session,
    *,
    open_id: str,
    account_id: int | None = None,
    days: int = 90,
    limit: int = 50,
) -> list[dict[str, Any]]:
    keys = follow_keys_by_open_id(session, [open_id]).get(open_id)
    if keys is None:
        return []
    conditions = []
    if keys.author_keys:
        conditions.append(Paper.authors_norm.op("&&")(list(keys.author_keys)))
    venue_keys = set(keys.venue_keys) | set(keys.venue_alias_keys)
    if venue_keys:
        conditions.append(Paper.venue_key.in_(list(venue_keys)))
    if keys.s2_author_ids:
        conditions.append(
            Paper.raw["author_ids"].op("?|")(list(keys.s2_author_ids))
        )
    if not conditions:
        return []
    since = datetime.now(UTC) - timedelta(days=max(1, days))
    query = (
        select(Paper, PaperSummary.summary_zh)
        .outerjoin(PaperSummary, PaperSummary.paper_id == Paper.id)
        .where(Paper.published_at >= since, or_(*conditions))
    )
    if account_id is not None:
        from app.services.material_candidates import readable_papers_filter

        query = query.where(readable_papers_filter(account_id))
    rows = session.execute(
        query.order_by(Paper.published_at.desc()).limit(max(1, min(limit, 100)))
    ).all()
    result: list[dict[str, Any]] = []
    for paper, summary in rows:
        authors = paper_author_keys(paper)
        author_ids = paper_author_ids(paper)
        venue = paper_venue_key(paper)
        venue_entity_key = (
            venue
            if venue in keys.venue_keys
            else keys.venue_alias_keys.get(str(venue))
        )
        matched: list[dict[str, str]] = []
        for key in sorted(authors & keys.author_keys):
            matched.append(
                {"kind": "author", "key": key, "display_name": keys.author_names.get(key, key)}
            )
        for s2_id in sorted(author_ids & keys.s2_author_ids):
            matched.append(
                {
                    "kind": "author",
                    "key": f"s2:{s2_id}",
                    "display_name": keys.author_id_names.get(s2_id, s2_id),
                }
            )
        if venue_entity_key is not None:
            matched.append(
                {
                    "kind": "venue",
                    "key": venue_entity_key,
                    "display_name": keys.venue_names.get(venue_entity_key, venue_entity_key),
                }
            )
        result.append(
            {
                "paper_id": paper.id,
                "title": paper.title,
                "url": paper.url,
                "pdf_url": paper.pdf_url,
                "authors": list(paper.authors or []),
                "venue": venue,
                "published_at": paper.published_at,
                "summary_zh": summary,
                "matched_follows": matched,
            }
        )
    return result


def followed_author_names(
    session: Session, open_id: str, *, limit: int = 10
) -> list[dict[str, Any]]:
    rows = session.execute(
        select(FollowedEntity)
        .join(MemberFollow, MemberFollow.entity_id == FollowedEntity.id)
        .where(
            MemberFollow.open_id == open_id,
            MemberFollow.enabled.is_(True),
            FollowedEntity.kind == "author",
            FollowedEntity.status == "active",
        )
        .order_by(FollowedEntity.display_name)
        .limit(max(1, limit))
    ).scalars()
    return [
        {
            "display_name": entity.display_name,
            "canonical_key": entity.canonical_key,
            "metadata": entity.metadata_json or {},
        }
        for entity in rows
    ]


PAPER_SOURCES: tuple[str, ...] = ("arxiv", "semantic_scholar", "pubmed", "openalex")


def paper_source_prefs_by_open_id(
    session: Session, open_ids: list[str]
) -> dict[str, dict[str, bool]]:
    if not open_ids:
        return {}
    rows = session.execute(
        select(MemberPaperSourcePref).where(
            MemberPaperSourcePref.open_id.in_(open_ids)
        )
    ).scalars()
    result: dict[str, dict[str, bool]] = {}
    for row in rows:
        result.setdefault(row.open_id, {})[row.source] = bool(row.enabled)
    return result


def paper_source_allowed(prefs: dict[str, bool] | None, source: str) -> bool:
    if source in {"arxiv", "crossref"}:
        return True
    if not prefs:
        return True
    return bool(prefs.get(source, source == "openalex"))


def set_paper_source_prefs(
    session: Session, open_id: str, values: dict[str, bool | None]
) -> dict[str, Any]:
    source_prefs = {source: bool(values.get(source)) for source in PAPER_SOURCES}
    source_prefs["arxiv"] = True
    existing = {
        row.source: row
        for row in session.scalars(
            select(MemberPaperSourcePref).where(MemberPaperSourcePref.open_id == open_id)
        )
    }
    if values.get("openalex") is None:
        previous = existing.get("openalex")
        source_prefs["openalex"] = previous.enabled if previous is not None else True
    for source, enabled in source_prefs.items():
        row = existing.get(source)
        if row is None:
            session.add(MemberPaperSourcePref(open_id=open_id, source=source, enabled=enabled))
        else:
            row.enabled = enabled
    session.flush()
    return paper_sources_payload(session, open_id)


def paper_sources_payload(session: Session, open_id: str) -> dict[str, Any]:
    prefs = paper_source_prefs_by_open_id(session, [open_id]).get(open_id, {})
    customized = bool(prefs)
    return {
        "customized": customized,
        "items": {
            "arxiv": True,
            "semantic_scholar": prefs.get("semantic_scholar", True),
            "pubmed": prefs.get("pubmed", False),
            "openalex": prefs.get("openalex", True),
        },
    }
