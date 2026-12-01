"""merge chat profiles into one person profile (M3)

Revision ID: d6a9b3c4e5f7
Revises: c5f8a2d3e4b6
Create Date: 2026-11-03 19:00:00

M3 is destructive: duplicate open_id rows are merged into one keeper. An
archive row is written for every merged open_id. Automatic downgrade is only
allowed when the archive is empty (no merges happened); a multi-group
deployment must restore the pre-migration database backup instead.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "d6a9b3c4e5f7"
down_revision: str | Sequence[str] | None = "c5f8a2d3e4b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MATCH_TYPE_PRIORITY = {
    "excluded": 0,
    "group_popular": 1,
    "explore": 2,
    "follow": 3,
    "precise": 4,
}


def _ts(value: Any) -> float:
    if isinstance(value, datetime):
        return value.timestamp()
    return 0.0


def _max_dt(left: Any, right: Any) -> datetime | None:
    left_dt = left if isinstance(left, datetime) else None
    right_dt = right if isinstance(right, datetime) else None
    if left_dt is not None and right_dt is not None:
        return max(left_dt, right_dt)
    return left_dt or right_dt


def _list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        key = value.casefold()
        if key and key not in seen:
            seen.add(key)
            out.append(value)
    return out


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


def _merge_weighted(items: list[Any], cap: float, limit: int) -> list[dict[str, Any]]:
    weights: dict[str, float] = defaultdict(float)
    display: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        key = name.casefold()
        display.setdefault(key, name)
        try:
            weight = float(item.get("weight") or 0)
        except (TypeError, ValueError):
            weight = 0.0
        if weight > 0:
            weights[key] += weight
    merged = [
        {"name": display[key], "weight": round(min(value, cap), 2)}
        for key, value in weights.items()
    ]
    merged.sort(key=lambda item: (-item["weight"], item["name"].casefold()))
    return merged[:limit]


def _merge_temporary(items: list[Any], now: datetime) -> list[dict[str, Any]]:
    best: dict[str, tuple[float, dict[str, Any]]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        expires = _parse_dt(item.get("expires_at"))
        if expires is None or expires <= now:
            continue
        try:
            weight = float(item.get("weight") or 0)
        except (TypeError, ValueError):
            weight = 0.0
        if weight <= 0:
            continue
        key = name.casefold()
        current = best.get(key)
        if current is None or weight > current[0]:
            best[key] = (weight, {"name": name, "weight": weight, "expires_at": expires.isoformat()})
    merged = [value for _, value in best.values()]
    merged.sort(key=lambda item: (-item["weight"], item["name"].casefold()))
    return merged[:20]


def _confirmed_keywords(connection: sa.Connection, open_id: str) -> set[str]:
    rows = connection.execute(
        sa.text(
            """
            SELECT v.structured
            FROM research_directions rd
            JOIN member_accounts ma ON ma.id = rd.owner_account_id
            JOIN research_direction_versions v ON v.id = rd.active_version_id
            WHERE ma.open_id = :open_id
              AND rd.archived_at IS NULL
              AND rd.active_version_id IS NOT NULL
            """
        ),
        {"open_id": open_id},
    ).mappings()
    keys: set[str] = set()
    for row in rows:
        structured = row["structured"]
        if not isinstance(structured, dict):
            continue
        for field in ("keywords_zh", "keywords_en"):
            for item in structured.get(field) or []:
                if isinstance(item, str) and item.strip():
                    keys.add(item.strip().casefold())
    return keys


def _merge_profile_data(
    profiles: list[dict[str, Any]],
    research_direction: str,
    keywords: list[str],
    negative_keywords: list[str],
    now: datetime,
) -> dict[str, Any]:
    base: dict[str, Any] = {}
    for profile in profiles:
        data = profile.get("profile_data")
        if isinstance(data, dict):
            base.update(data)
    inferred_directions: list[Any] = []
    inferred_negatives: list[Any] = []
    temporary: list[Any] = []
    for profile in profiles:
        data = profile.get("profile_data")
        if not isinstance(data, dict):
            continue
        inferred = data.get("inferred")
        if isinstance(inferred, dict):
            inferred_directions.extend(inferred.get("directions") or [])
            inferred_negatives.extend(inferred.get("negative_topics") or [])
        temp = data.get("temporary")
        if isinstance(temp, dict):
            temporary.extend(temp.get("directions") or [])
    base["explicit"] = {
        "directions": [
            {"name": name, "weight": 1.0}
            for name in _dedupe(
                ([research_direction] if research_direction else []) + keywords
            )
            if name
        ],
        "negative_topics": [
            {"name": name, "weight": 1.0} for name in negative_keywords if name
        ],
    }
    base["inferred"] = {
        "directions": _merge_weighted(inferred_directions, 0.8, 20),
        "negative_topics": _merge_weighted(inferred_negatives, 0.8, 10),
    }
    base["temporary"] = {"directions": _merge_temporary(temporary, now)}
    return base


def _merge_evidence(keeper: Any, donor: Any) -> dict[str, Any]:
    merged: dict[str, Any] = dict(keeper) if isinstance(keeper, dict) else {}
    if not isinstance(donor, dict):
        return merged
    for key, value in donor.items():
        if key not in merged:
            merged[key] = value
            continue
        current = merged[key]
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = _merge_evidence(current, value)
        elif isinstance(current, list) and isinstance(value, list):
            merged[key] = current + [item for item in value if item not in current]
    return merged


def _better_match_type(left: Any, right: Any) -> str:
    left_value = str(left or "precise")
    right_value = str(right or "precise")
    if _MATCH_TYPE_PRIORITY.get(right_value, 0) > _MATCH_TYPE_PRIORITY.get(left_value, 0):
        return right_value
    return left_value


def _snapshot(connection: sa.Connection, profile_ids: list[int]) -> tuple[dict[str, Any], dict[str, Any]]:
    params = {"ids": profile_ids}
    profiles = [
        dict(row)
        for row in connection.execute(
            sa.text("SELECT * FROM member_profiles WHERE id = ANY(:ids)"),
            {"ids": profile_ids},
        ).mappings()
    ]
    downstream: dict[str, Any] = {}
    direct_tables = {
        "paper_matches": "member_profile_id",
        "member_digest_runs": "member_profile_id",
        "member_recommendations": "member_profile_id",
        "member_feedback": "member_profile_id",
        "paper_comments": "member_profile_id",
        "profile_events": "member_profile_id",
        "news_matches": "member_profile_id",
        "member_chat_subscriptions": "member_profile_id",
    }
    for table, column in direct_tables.items():
        downstream[table] = [
            dict(row)
            for row in connection.execute(
                sa.text(f"SELECT * FROM {table} WHERE {column} = ANY(:ids)"), params
            ).mappings()
        ]
    match_ids = [int(row["id"]) for row in downstream["paper_matches"]]
    if match_ids:
        downstream["paper_match_directions"] = [
            dict(row)
            for row in connection.execute(
                sa.text("SELECT * FROM paper_match_directions WHERE match_id = ANY(:ids)"),
                {"ids": match_ids},
            ).mappings()
        ]
    else:
        downstream["paper_match_directions"] = []
    return profiles, downstream


def _merge_subscriptions(
    connection: sa.Connection, donor_id: int, keeper_id: int, counts: Counter[str]
) -> None:
    donor_rows = list(
        connection.execute(
            sa.text(
                "SELECT * FROM member_chat_subscriptions WHERE member_profile_id = :id"
            ),
            {"id": donor_id},
        ).mappings()
    )
    for donor in donor_rows:
        keeper = connection.execute(
            sa.text(
                "SELECT * FROM member_chat_subscriptions "
                "WHERE member_profile_id = :kid AND chat_id = :chat"
            ),
            {"kid": keeper_id, "chat": donor["chat_id"]},
        ).mappings().first()
        if keeper is None:
            connection.execute(
                sa.text(
                    "UPDATE member_chat_subscriptions SET member_profile_id = :kid "
                    "WHERE id = :id"
                ),
                {"kid": keeper_id, "id": donor["id"]},
            )
            counts["member_chat_subscriptions_moved"] += 1
        else:
            connection.execute(
                sa.text(
                    """
                    UPDATE member_chat_subscriptions
                    SET enabled = :enabled,
                        last_synced_at = COALESCE(:last_synced_at, last_synced_at)
                    WHERE id = :id
                    """
                ),
                {
                    "enabled": bool(keeper["enabled"] or donor["enabled"]),
                    "last_synced_at": _max_dt(
                        keeper["last_synced_at"], donor["last_synced_at"]
                    ),
                    "id": keeper["id"],
                },
            )
            connection.execute(
                sa.text("DELETE FROM member_chat_subscriptions WHERE id = :id"),
                {"id": donor["id"]},
            )
            counts["member_chat_subscriptions_merged"] += 1


def _merge_paper_matches(
    connection: sa.Connection, donor_id: int, keeper_id: int, counts: Counter[str]
) -> None:
    donor_rows = list(
        connection.execute(
            sa.text("SELECT * FROM paper_matches WHERE member_profile_id = :id"),
            {"id": donor_id},
        ).mappings()
    )
    for donor in donor_rows:
        keeper = connection.execute(
            sa.text(
                "SELECT * FROM paper_matches WHERE member_profile_id = :kid AND paper_id = :pid"
            ),
            {"kid": keeper_id, "pid": donor["paper_id"]},
        ).mappings().first()
        if keeper is None:
            connection.execute(
                sa.text("UPDATE paper_matches SET member_profile_id = :kid WHERE id = :id"),
                {"kid": keeper_id, "id": donor["id"]},
            )
            counts["paper_matches_moved"] += 1
            continue
        keeper_score = int(keeper["score"] or 0)
        donor_score = int(donor["score"] or 0)
        use_donor = donor_score > keeper_score
        evidence = _merge_evidence(
            keeper["combined_evidence"], donor["combined_evidence"]
        )
        evidence["merged_from"] = list(
            dict.fromkeys(
                [
                    *(evidence.get("merged_from") or []),
                    int(donor["id"]),
                ]
            )
        )
        connection.execute(
            sa.text(
                """
                UPDATE paper_matches
                SET score = :score,
                    reason = :reason,
                    matched_keywords = :keywords,
                    match_type = :match_type,
                    combined_evidence = CAST(:evidence AS jsonb),
                    evidence_chat_id = :evidence_chat_id,
                    created_at = :created_at
                WHERE id = :id
                """
            ),
            {
                "score": max(keeper_score, donor_score),
                "reason": donor["reason"] if use_donor else keeper["reason"],
                "keywords": _dedupe(
                    _list(keeper["matched_keywords"]) + _list(donor["matched_keywords"])
                ),
                "match_type": _better_match_type(
                    keeper["match_type"], donor["match_type"]
                ),
                "evidence": json.dumps(evidence, ensure_ascii=False, default=str),
                "evidence_chat_id": keeper["evidence_chat_id"] or donor["evidence_chat_id"],
                "created_at": _max_dt(keeper["created_at"], donor["created_at"]),
                "id": keeper["id"],
            },
        )
        donor_directions = list(
            connection.execute(
                sa.text("SELECT * FROM paper_match_directions WHERE match_id = :id"),
                {"id": donor["id"]},
            ).mappings()
        )
        for direction in donor_directions:
            keeper_direction = connection.execute(
                sa.text(
                    "SELECT * FROM paper_match_directions "
                    "WHERE match_id = :mid AND direction_id = :did"
                ),
                {"mid": keeper["id"], "did": direction["direction_id"]},
            ).mappings().first()
            if keeper_direction is None:
                connection.execute(
                    sa.text(
                        "UPDATE paper_match_directions SET match_id = :mid WHERE id = :id"
                    ),
                    {"mid": keeper["id"], "id": direction["id"]},
                )
            else:
                if int(direction["score"] or 0) > int(keeper_direction["score"] or 0):
                    connection.execute(
                        sa.text(
                            """
                            UPDATE paper_match_directions
                            SET score = :score,
                                reason = :reason,
                                hit_concepts = CAST(:concepts AS jsonb)
                            WHERE id = :id
                            """
                        ),
                        {
                            "score": int(direction["score"] or 0),
                            "reason": direction["reason"],
                            "concepts": json.dumps(
                                direction["hit_concepts"] or [],
                                ensure_ascii=False,
                                default=str,
                            ),
                            "id": keeper_direction["id"],
                        },
                    )
                connection.execute(
                    sa.text("DELETE FROM paper_match_directions WHERE id = :id"),
                    {"id": direction["id"]},
                )
        connection.execute(
            sa.text("DELETE FROM paper_matches WHERE id = :id"), {"id": donor["id"]}
        )
        counts["paper_matches_merged"] += 1


def _merge_recommendations(
    connection: sa.Connection, donor_id: int, keeper_id: int, counts: Counter[str]
) -> None:
    donor_rows = list(
        connection.execute(
            sa.text("SELECT * FROM member_recommendations WHERE member_profile_id = :id"),
            {"id": donor_id},
        ).mappings()
    )
    for donor in donor_rows:
        keeper = connection.execute(
            sa.text(
                "SELECT * FROM member_recommendations "
                "WHERE member_profile_id = :kid AND chat_id = :chat AND paper_id = :pid"
            ),
            {"kid": keeper_id, "chat": donor["chat_id"], "pid": donor["paper_id"]},
        ).mappings().first()
        if keeper is None:
            connection.execute(
                sa.text(
                    "UPDATE member_recommendations SET member_profile_id = :kid WHERE id = :id"
                ),
                {"kid": keeper_id, "id": donor["id"]},
            )
            counts["member_recommendations_moved"] += 1
            continue
        use_donor = int(donor["score"] or 0) > int(keeper["score"] or 0)
        if use_donor:
            connection.execute(
                sa.text(
                    """
                    UPDATE member_recommendations
                    SET digest_run_id = :digest_run_id,
                        job_id = :job_id,
                        score = :score,
                        reason = :reason,
                        direction_evidence = CAST(:direction_evidence AS jsonb),
                        combined_evidence = CAST(:combined_evidence AS jsonb),
                        rank = :rank,
                        channel = :channel,
                        status = :status,
                        recommended_at = :recommended_at,
                        pushed_at = :pushed_at,
                        feedback = :feedback
                    WHERE id = :id
                    """
                ),
                {
                    "digest_run_id": donor["digest_run_id"],
                    "job_id": donor["job_id"],
                    "score": donor["score"],
                    "reason": donor["reason"],
                    "direction_evidence": json.dumps(
                        donor["direction_evidence"] or [], ensure_ascii=False, default=str
                    ),
                    "combined_evidence": json.dumps(
                        donor["combined_evidence"] or {}, ensure_ascii=False, default=str
                    ),
                    "rank": donor["rank"],
                    "channel": donor["channel"],
                    "status": donor["status"],
                    "recommended_at": donor["recommended_at"],
                    "pushed_at": donor["pushed_at"],
                    "feedback": donor["feedback"],
                    "id": keeper["id"],
                },
            )
        connection.execute(
            sa.text("DELETE FROM member_recommendations WHERE id = :id"),
            {"id": donor["id"]},
        )
        counts["member_recommendations_merged"] += 1


def _merge_digest_runs(
    connection: sa.Connection, donor_id: int, keeper_id: int, counts: Counter[str]
) -> None:
    donor_rows = list(
        connection.execute(
            sa.text("SELECT * FROM member_digest_runs WHERE member_profile_id = :id"),
            {"id": donor_id},
        ).mappings()
    )
    for donor in donor_rows:
        keeper = connection.execute(
            sa.text(
                "SELECT * FROM member_digest_runs "
                "WHERE member_profile_id = :kid AND job_id = :job"
            ),
            {"kid": keeper_id, "job": donor["job_id"]},
        ).mappings().first()
        if keeper is None:
            connection.execute(
                sa.text(
                    "UPDATE member_digest_runs SET member_profile_id = :kid WHERE id = :id"
                ),
                {"kid": keeper_id, "id": donor["id"]},
            )
            counts["member_digest_runs_moved"] += 1
            continue
        connection.execute(
            sa.text(
                "UPDATE member_recommendations SET digest_run_id = :kid_run "
                "WHERE digest_run_id = :donor_run"
            ),
            {"kid_run": keeper["id"], "donor_run": donor["id"]},
        )
        connection.execute(
            sa.text("DELETE FROM member_digest_runs WHERE id = :id"), {"id": donor["id"]}
        )
        counts["member_digest_runs_merged"] += 1


def _merge_feedback(
    connection: sa.Connection, donor_id: int, keeper_id: int, counts: Counter[str]
) -> None:
    donor_rows = list(
        connection.execute(
            sa.text("SELECT * FROM member_feedback WHERE member_profile_id = :id"),
            {"id": donor_id},
        ).mappings()
    )
    for donor in donor_rows:
        keeper = connection.execute(
            sa.text(
                "SELECT * FROM member_feedback WHERE member_profile_id = :kid "
                "AND paper_id = :pid AND action = :action"
            ),
            {"kid": keeper_id, "pid": donor["paper_id"], "action": donor["action"]},
        ).mappings().first()
        if keeper is None:
            connection.execute(
                sa.text("UPDATE member_feedback SET member_profile_id = :kid WHERE id = :id"),
                {"kid": keeper_id, "id": donor["id"]},
            )
            counts["member_feedback_moved"] += 1
            continue
        if _ts(donor["created_at"]) < _ts(keeper["created_at"]):
            connection.execute(
                sa.text(
                    """
                    UPDATE member_feedback
                    SET chat_id = :chat_id,
                        source_job_id = :source_job_id,
                        card_message_id = :card_message_id,
                        payload = :payload,
                        created_at = :created_at
                    WHERE id = :id
                    """
                ),
                {
                    "chat_id": donor["chat_id"],
                    "source_job_id": donor["source_job_id"],
                    "card_message_id": donor["card_message_id"],
                    "payload": donor["payload"],
                    "created_at": donor["created_at"],
                    "id": keeper["id"],
                },
            )
        connection.execute(
            sa.text("DELETE FROM member_feedback WHERE id = :id"), {"id": donor["id"]}
        )
        counts["member_feedback_merged"] += 1


def _merge_comments(
    connection: sa.Connection, donor_id: int, keeper_id: int, counts: Counter[str]
) -> None:
    result = connection.execute(
        sa.text("UPDATE paper_comments SET member_profile_id = :kid WHERE member_profile_id = :id"),
        {"kid": keeper_id, "id": donor_id},
    )
    counts["paper_comments_moved"] += int(result.rowcount or 0)


def _merge_events(
    connection: sa.Connection, donor_id: int, keeper_id: int, counts: Counter[str]
) -> None:
    result = connection.execute(
        sa.text("UPDATE profile_events SET member_profile_id = :kid WHERE member_profile_id = :id"),
        {"kid": keeper_id, "id": donor_id},
    )
    counts["profile_events_moved"] += int(result.rowcount or 0)


def _merge_news_matches(
    connection: sa.Connection, donor_id: int, keeper_id: int, counts: Counter[str]
) -> None:
    donor_rows = list(
        connection.execute(
            sa.text("SELECT * FROM news_matches WHERE member_profile_id = :id"),
            {"id": donor_id},
        ).mappings()
    )
    for donor in donor_rows:
        keeper = connection.execute(
            sa.text(
                "SELECT * FROM news_matches WHERE member_profile_id = :kid "
                "AND news_item_id = :nid"
            ),
            {"kid": keeper_id, "nid": donor["news_item_id"]},
        ).mappings().first()
        if keeper is None:
            connection.execute(
                sa.text("UPDATE news_matches SET member_profile_id = :kid WHERE id = :id"),
                {"kid": keeper_id, "id": donor["id"]},
            )
            counts["news_matches_moved"] += 1
            continue
        if int(donor["score"] or 0) > int(keeper["score"] or 0):
            connection.execute(
                sa.text(
                    """
                    UPDATE news_matches
                    SET score = :score,
                        reason = :reason,
                        matched_keywords = :keywords,
                        combined_evidence = CAST(:evidence AS jsonb)
                    WHERE id = :id
                    """
                ),
                {
                    "score": donor["score"],
                    "reason": donor["reason"],
                    "keywords": _list(donor["matched_keywords"]),
                    "evidence": json.dumps(
                        donor["combined_evidence"] or {}, ensure_ascii=False, default=str
                    ),
                    "id": keeper["id"],
                },
            )
        connection.execute(
            sa.text("DELETE FROM news_matches WHERE id = :id"), {"id": donor["id"]}
        )
        counts["news_matches_merged"] += 1


def _merge_one(connection: sa.Connection, open_id: str, rows: list[dict[str, Any]]) -> None:
    keeper = max(
        rows,
        key=lambda row: (
            1 if (row.get("research_direction") or "").strip() else 0,
            len(row.get("keywords") or []),
            _ts(row.get("updated_at")),
            1 if row.get("enabled") else 0,
            -int(row["id"]),
        ),
    )
    donors = [row for row in rows if int(row["id"]) != int(keeper["id"])]
    if not donors:
        return
    now = datetime.now(UTC)
    profile_ids = [int(row["id"]) for row in rows]
    profiles_snapshot, downstream_snapshot = _snapshot(connection, profile_ids)
    confirmed = _confirmed_keywords(connection, open_id)
    research_direction = (keeper.get("research_direction") or "").strip()
    if not research_direction:
        for donor in donors:
            value = (donor.get("research_direction") or "").strip()
            if value:
                research_direction = value
                break
    keywords = _dedupe(
        _list(keeper.get("keywords")) + [item for donor in donors for item in _list(donor.get("keywords"))]
    )
    negatives = _dedupe(
        _list(keeper.get("negative_keywords"))
        + [item for donor in donors for item in _list(donor.get("negative_keywords"))]
    )
    negatives = [item for item in negatives if item.casefold() not in confirmed]
    profile_data = _merge_profile_data(
        rows, research_direction, keywords, negatives, now
    )
    explore_config = keeper.get("explore_config")
    if explore_config is None:
        for donor in donors:
            if donor.get("explore_config") is not None:
                explore_config = donor["explore_config"]
                break
    enabled = any(bool(row.get("enabled")) for row in rows)
    name = keeper.get("name")
    user_id = keeper.get("user_id")
    for row in sorted(rows, key=lambda item: _ts(item.get("updated_at")), reverse=True):
        if not name and row.get("name"):
            name = row["name"]
        if not user_id and row.get("user_id"):
            user_id = row["user_id"]
    primary_chat_id = keeper.get("primary_chat_id") or keeper.get("chat_id")
    for donor in donors:
        primary_chat_id = primary_chat_id or donor.get("primary_chat_id") or donor.get("chat_id")
    updated_at = max((row.get("updated_at") for row in rows if row.get("updated_at")), default=now)
    connection.execute(
        sa.text(
            """
            UPDATE member_profiles
            SET research_direction = :research_direction,
                keywords = :keywords,
                negative_keywords = :negatives,
                profile_data = CAST(:profile_data AS jsonb),
                explore_config = CAST(:explore_config AS jsonb),
                enabled = :enabled,
                name = :name,
                user_id = :user_id,
                primary_chat_id = :primary_chat_id,
                updated_at = :updated_at
            WHERE id = :id
            """
        ),
        {
            "research_direction": research_direction,
            "keywords": keywords,
            "negatives": negatives,
            "profile_data": json.dumps(profile_data, ensure_ascii=False, default=str),
            "explore_config": json.dumps(explore_config, ensure_ascii=False, default=str)
            if explore_config is not None
            else None,
            "enabled": enabled,
            "name": name,
            "user_id": user_id,
            "primary_chat_id": primary_chat_id,
            "updated_at": updated_at,
            "id": keeper["id"],
        },
    )
    counts: Counter[str] = Counter()
    for donor in donors:
        donor_id = int(donor["id"])
        keeper_id = int(keeper["id"])
        _merge_subscriptions(connection, donor_id, keeper_id, counts)
        _merge_paper_matches(connection, donor_id, keeper_id, counts)
        _merge_recommendations(connection, donor_id, keeper_id, counts)
        _merge_digest_runs(connection, donor_id, keeper_id, counts)
        _merge_feedback(connection, donor_id, keeper_id, counts)
        _merge_comments(connection, donor_id, keeper_id, counts)
        _merge_events(connection, donor_id, keeper_id, counts)
        _merge_news_matches(connection, donor_id, keeper_id, counts)
        connection.execute(
            sa.text(
                "INSERT INTO member_profile_merge_map (old_profile_id, new_profile_id) "
                "VALUES (:old_id, :new_id) ON CONFLICT (old_profile_id) DO NOTHING"
            ),
            {"old_id": donor_id, "new_id": keeper_id},
        )
        connection.execute(
            sa.text("DELETE FROM member_profiles WHERE id = :id"), {"id": donor_id}
        )
    connection.execute(
        sa.text(
            """
            INSERT INTO member_profile_merge_archive (
                open_id, kept_profile_id, profiles_snapshot, downstream_snapshot, moved_counts
            )
            VALUES (
                :open_id, :kept_profile_id, CAST(:profiles AS jsonb),
                CAST(:downstream AS jsonb), CAST(:counts AS jsonb)
            )
            """
        ),
        {
            "open_id": open_id,
            "kept_profile_id": keeper["id"],
            "profiles": json.dumps(profiles_snapshot, ensure_ascii=False, default=str),
            "downstream": json.dumps(downstream_snapshot, ensure_ascii=False, default=str),
            "counts": json.dumps(counts, ensure_ascii=False, default=str),
        },
    )
    connection.execute(
        sa.text(
            """
            INSERT INTO profile_events (member_profile_id, event_type, payload, created_at)
            VALUES (:member_profile_id, 'profile_merged', CAST(:payload AS jsonb), now())
            """
        ),
        {
            "member_profile_id": keeper["id"],
            "payload": json.dumps(
                {
                    "open_id": open_id,
                    "donor_profile_ids": [int(donor["id"]) for donor in donors],
                    "moved_counts": counts,
                },
                ensure_ascii=False,
                default=str,
            ),
        },
    )


def upgrade() -> None:
    op.create_table(
        "member_profile_merge_archive",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("open_id", sa.String(length=128), nullable=False),
        sa.Column("kept_profile_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "profiles_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "downstream_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "moved_counts",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_member_profile_merge_archive_open_id",
        "member_profile_merge_archive",
        ["open_id"],
        unique=False,
    )
    op.create_table(
        "member_profile_merge_map",
        sa.Column("old_profile_id", sa.BigInteger(), nullable=False),
        sa.Column("new_profile_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("old_profile_id"),
    )

    connection = op.get_bind()
    duplicate_open_ids = list(
        connection.execute(
            sa.text(
                "SELECT open_id FROM member_profiles GROUP BY open_id HAVING count(*) > 1"
            )
        ).scalars()
    )
    for open_id in duplicate_open_ids:
        rows = [
            dict(row)
            for row in connection.execute(
                sa.text("SELECT * FROM member_profiles WHERE open_id = :open_id"),
                {"open_id": open_id},
            ).mappings()
        ]
        _merge_one(connection, str(open_id), rows)

    op.drop_constraint("uq_member_chat_open_id", "member_profiles", type_="unique")
    op.drop_index("ix_member_profiles_open_id", table_name="member_profiles")
    op.create_index(
        "uq_member_profiles_open_id",
        "member_profiles",
        ["open_id"],
        unique=True,
    )
    op.alter_column(
        "paper_comments",
        "chat_id",
        existing_type=sa.String(length=128),
        nullable=False,
    )


def downgrade() -> None:
    connection = op.get_bind()
    merged = connection.execute(
        sa.text("SELECT count(*) FROM member_profile_merge_archive")
    ).scalar_one()
    if merged:
        raise RuntimeError(
            "M3 merged profiles; restore the pre-migration database backup instead "
            "of running an automatic downgrade"
        )
    op.alter_column(
        "paper_comments",
        "chat_id",
        existing_type=sa.String(length=128),
        nullable=True,
    )
    op.drop_index("uq_member_profiles_open_id", table_name="member_profiles")
    op.create_index(
        "ix_member_profiles_open_id",
        "member_profiles",
        ["open_id"],
        unique=False,
    )
    op.create_unique_constraint(
        "uq_member_chat_open_id", "member_profiles", ["chat_id", "open_id"]
    )
    op.drop_table("member_profile_merge_map")
    op.drop_index(
        "ix_member_profile_merge_archive_open_id",
        table_name="member_profile_merge_archive",
    )
    op.drop_table("member_profile_merge_archive")
