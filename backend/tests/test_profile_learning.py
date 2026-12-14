from datetime import UTC, datetime, timedelta

from sqlalchemy import JSON, BigInteger, Integer, MetaData, create_engine, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Session

from app.db.models import FeishuChat, MemberProfile, ProfileEvent
from app.services.pipeline import is_excluded, to_member_context
from app.services.profile_learning import (
    W,
    build_context_keywords,
    build_inferred_negative_topics,
    daily_decay_all,
    record_feedback_event,
    record_search_event,
    sync_explicit_layer,
    update_inferred_profile,
)
from app.services.sources.base import PaperCandidate


def test_sync_explicit_layer_from_keywords() -> None:
    profile = MemberProfile(
        primary_chat_id="chat",
        open_id="ou",
        research_direction="医学影像",
        keywords=["分割", "检测"],
        negative_keywords=["区块链"],
        profile_data={},
    )
    sync_explicit_layer(profile)
    directions = profile.profile_data["explicit"]["directions"]  # type: ignore[index]
    negatives = profile.profile_data["explicit"]["negative_topics"]  # type: ignore[index]
    names = {item["name"] for item in directions}
    assert "医学影像" in names
    assert "分割" in names
    assert all(item["weight"] == 1.0 for item in directions)
    assert negatives[0]["name"] == "区块链"


def test_update_inferred_from_feedback_and_search() -> None:
    now = datetime.now(UTC)

    class FakeScalars:
        def __init__(self, rows: list[ProfileEvent]) -> None:
            self.rows = rows

        def __iter__(self):  # type: ignore[no-untyped-def]
            return iter(self.rows)

    class FakeSession:
        def __init__(self, profile: MemberProfile, events: list[ProfileEvent]) -> None:
            self.profile = profile
            self.events = events

        def get(self, model, pk):  # type: ignore[no-untyped-def]
            if model is MemberProfile and pk == 1:
                return self.profile
            return None

        def scalars(self, statement):  # type: ignore[no-untyped-def]
            return FakeScalars(self.events)

    profile = MemberProfile(
        id=1,
        primary_chat_id="chat",
        open_id="ou",
        research_direction="",
        keywords=[],
        negative_keywords=[],
        profile_data={},
    )
    events = [
        ProfileEvent(
            member_profile_id=1,
            event_type="feedback_interested",
            payload={"topics": ["半监督学习"], "weight_delta": 0.3},
            created_at=now - timedelta(days=1),
        ),
        ProfileEvent(
            member_profile_id=1,
            event_type="search",
            payload={"topics": ["半监督学习", "扩散模型"], "weight_delta": 0.1},
            created_at=now,
        ),
        ProfileEvent(
            member_profile_id=1,
            event_type="feedback_not_relevant",
            payload={"topics": ["区块链"], "weight_delta": 0.2},
            created_at=now,
        ),
    ]
    data = update_inferred_profile(FakeSession(profile, events), 1)  # type: ignore[arg-type]
    inferred_names = [item["name"] for item in data["inferred"]["directions"]]
    assert "半监督学习" in inferred_names
    assert data["inferred"]["directions"][0]["weight"] <= W["inferred_cap"]
    neg_names = [item["name"] for item in data["inferred"]["negative_topics"]]
    assert "区块链" in neg_names


def test_build_context_merges_layers() -> None:
    profile = MemberProfile(
        id=1,
        primary_chat_id="chat",
        open_id="ou",
        research_direction="A",
        keywords=["A"],
        negative_keywords=[],
        profile_data={
            "inferred": {"directions": [{"name": "huge", "weight": 0.7}], "negative_topics": []},
            "explicit": {"directions": [{"name": "A", "weight": 1.0}], "negative_topics": []},
            "temporary": {"directions": [{"name": "temp", "weight": 0.6}]},
        },
    )
    _, keywords, _ = build_context_keywords(profile)
    assert "A" in keywords
    assert "huge" in keywords
    assert "temp" in keywords


def test_daily_decay_reduces_weight() -> None:
    class FakeSession:
        def __init__(self, profiles: list[MemberProfile]) -> None:
            self.profiles = profiles
            self.calls = 0

        def scalars(self, statement):  # type: ignore[no-untyped-def]
            class Result:
                def __init__(self, rows: list[MemberProfile]) -> None:
                    self.rows = rows

                def __iter__(self):  # type: ignore[no-untyped-def]
                    return iter(self.rows)

            self.calls += 1
            if self.calls == 1:
                return Result(self.profiles)
            return Result([])

        def flush(self) -> None:
            return None

        def execute(self, statement):  # type: ignore[no-untyped-def]
            class R:
                rowcount = 2

            return R()

    profile = MemberProfile(
        id=1,
        primary_chat_id="chat",
        open_id="ou",
        enabled=True,
        research_direction="",
        keywords=[],
        negative_keywords=[],
        profile_data={
            "inferred": {
                "directions": [{"name": "topic", "weight": 0.2}],
                "negative_topics": [{"name": "noise", "weight": 0.11}],
            },
            "explicit": {"directions": [], "negative_topics": []},
            "temporary": {"directions": []},
        },
    )
    result = daily_decay_all(FakeSession([profile]))  # type: ignore[arg-type]
    assert result["profiles"] == 1
    assert result["purged_events"] == 2
    weight = profile.profile_data["inferred"]["directions"][0]["weight"]  # type: ignore[index]
    assert weight == round(0.2 * W["daily_decay"], 4)
    assert weight < 0.2


def test_build_context_does_not_hard_exclude_inferred_negatives() -> None:
    profile = MemberProfile(
        id=1,
        primary_chat_id="chat",
        open_id="ou",
        research_direction="计算机视觉",
        keywords=["检测"],
        negative_keywords=[],
        profile_data={
            "explicit": {
                "directions": [{"name": "计算机视觉", "weight": 1.0}],
                "negative_topics": [],
            },
            "inferred": {
                "directions": [{"name": "半监督", "weight": 0.4}],
                "negative_topics": [
                    {"name": "blockchain", "weight": 0.5},
                    {"name": "目标检测", "weight": 0.6},
                ],
            },
            "temporary": {"directions": []},
        },
    )
    context = to_member_context(profile)
    assert "半监督" in context.keywords or "检测" in context.keywords
    paper = PaperCandidate(
        source="arxiv",
        external_id="1",
        title="Blockchain ledger",
        authors=[],
        abstract="A blockchain system",
        url="https://example.com",
    )
    # Inferred negative topics must NEVER trigger hard exclusion.
    assert not is_excluded(paper, profile)
    assert build_context_keywords(profile)[2] == []
    # Soft guidance keeps non-overlapping inferred negatives and strips overlaps with positives.
    soft_negatives = build_inferred_negative_topics(profile, positive_terms=["计算机视觉"])
    assert "blockchain" in soft_negatives
    assert "目标检测" not in soft_negatives


def test_explicit_negative_keywords_are_never_truncated_at_12() -> None:
    negatives = [f"banned_topic_{idx}" for idx in range(16)]
    profile = MemberProfile(
        id=2,
        primary_chat_id="chat",
        open_id="ou",
        research_direction="AI",
        keywords=["llm"],
        negative_keywords=negatives,
        profile_data={},
    )
    _, _, resolved_negatives = build_context_keywords(profile)
    assert len(resolved_negatives) == 16
    assert "banned_topic_15" in resolved_negatives
    paper = PaperCandidate(
        source="arxiv",
        external_id="16",
        title="Study on banned_topic_15",
        authors=[],
        abstract="Details",
        url="https://example.com",
    )
    assert is_excluded(paper, profile)


def test_build_context_keywords_has_no_dirty_orm_side_effect() -> None:
    engine = create_engine("sqlite://")
    engine.dialect.colspecs = {**engine.dialect.colspecs, ARRAY: JSON, JSONB: JSON}
    meta = MetaData()
    for model in (FeishuChat, MemberProfile):
        table = model.__table__.to_metadata(meta)
        for col in table.columns:
            if isinstance(col.type, (ARRAY, JSONB)):
                col.type = JSON()
            elif isinstance(col.type, BigInteger):
                col.type = Integer()
    try:
        meta.create_all(engine)
        with Session(engine) as session:
            profile = MemberProfile(
                primary_chat_id="chat",
                open_id="ou_clean",
                research_direction="LLM",
                keywords=["memory"],
                negative_keywords=["crypto"],
                profile_data={},
                enabled=True,
            )
            session.add(profile)
            session.commit()

            direction, positives, negatives = build_context_keywords(profile)
            soft_neg = build_inferred_negative_topics(profile)
            assert direction == "LLM"
            assert "memory" in positives
            assert negatives == ["crypto"]
            assert soft_neg == []
            assert not session.dirty
            assert profile.profile_data == {}
    finally:
        engine.dispose()


def test_daily_decay_converges_below_min_weight_and_uses_keyset_for_update() -> None:
    engine = create_engine("sqlite://")
    engine.dialect.colspecs = {**engine.dialect.colspecs, ARRAY: JSON, JSONB: JSON}
    meta = MetaData()
    for model in (FeishuChat, MemberProfile, ProfileEvent):
        table = model.__table__.to_metadata(meta)
        for col in table.columns:
            if isinstance(col.type, (ARRAY, JSONB)):
                col.type = JSON()
            elif isinstance(col.type, BigInteger):
                col.type = Integer()
    try:
        meta.create_all(engine)
        with Session(engine) as session:
            p1 = MemberProfile(
                primary_chat_id="chat",
                open_id="ou_1",
                enabled=True,
                profile_data={
                    "explicit": {"directions": [], "negative_topics": []},
                    "inferred": {
                        "directions": [{"name": "stuck_at_024", "weight": 0.24}],
                        "negative_topics": [{"name": "old_noise", "weight": 0.24}],
                    },
                    "temporary": {"directions": []},
                },
            )
            p2 = MemberProfile(
                primary_chat_id="chat",
                open_id="ou_2",
                enabled=True,
                profile_data={
                    "explicit": {"directions": [], "negative_topics": []},
                    "inferred": {
                        "directions": [{"name": "second_profile", "weight": 0.24}],
                        "negative_topics": [],
                    },
                    "temporary": {"directions": []},
                },
            )
            session.add_all([p1, p2])
            session.commit()

            prev = 0.24
            for _ in range(50):
                daily_decay_all(session)
                session.commit()
                dirs = p1.profile_data["inferred"]["directions"]
                if not dirs:
                    break
                assert dirs[0]["weight"] < prev
                prev = dirs[0]["weight"]

            assert p1.profile_data["inferred"]["directions"] == []
            assert p1.profile_data["inferred"]["negative_topics"] == []
            assert p2.profile_data["inferred"]["directions"] == []

        # Verify SQL shape uses keyset pagination + FOR UPDATE without OFFSET.
        captured_sql: list[str] = []

        class InspectSession:
            def scalars(self, stmt):  # type: ignore[no-untyped-def]
                captured_sql.append(
                    str(stmt.compile(dialect=postgresql.dialect()))
                )
                return []

            def execute(self, stmt):  # type: ignore[no-untyped-def]
                class R:
                    rowcount = 0

                return R()

        daily_decay_all(InspectSession())  # type: ignore[arg-type]
        assert captured_sql
        sql = captured_sql[0]
        assert "FOR UPDATE" in sql
        assert "OFFSET" not in sql
        assert "member_profiles.id >" in sql
        assert select(MemberProfile) is not None
    finally:
        engine.dispose()


def test_record_feedback_and_search_payload() -> None:
    class FakeSession:
        def __init__(self) -> None:
            self.added: list[object] = []
            self.profile = MemberProfile(
                id=7,
                primary_chat_id="c",
                open_id="o",
                research_direction="",
                keywords=[],
                negative_keywords=[],
                profile_data={},
            )

        def add(self, obj) -> None:  # type: ignore[no-untyped-def]
            self.added.append(obj)

        def get(self, model, pk):  # type: ignore[no-untyped-def]
            if model is MemberProfile and pk == 7:
                return self.profile
            return None

    session = FakeSession()
    event = record_feedback_event(session, 7, 99, "interested", topics=["cs.CV"])  # type: ignore[arg-type]
    assert event is not None
    assert event.event_type == "feedback_interested"
    assert event.payload is not None
    assert event.payload["topics"] == ["cs.CV"]

    search_event = record_search_event(session, 7, "图神经网络、推荐系统")  # type: ignore[arg-type]
    assert search_event.event_type == "search"
    assert session.profile.profile_data["temporary"]["directions"]  # type: ignore[index]

    record_search_event(session, 7, ", ".join(f"topic{i}" for i in range(20)))  # type: ignore[arg-type]
    record_search_event(session, 7, "Topic0, new")  # type: ignore[arg-type]
    names = [item["name"] for item in session.profile.profile_data["temporary"]["directions"]]
    assert len(names) == 20
    assert names[-2:] == ["topic0", "new"]
    assert "topic1" not in names


def test_record_feedback_event_deduplicates_topics_case_insensitively() -> None:
    class FakeSession:
        def __init__(self) -> None:
            self.added: list[object] = []

        def add(self, obj: object) -> None:
            self.added.append(obj)

    session = FakeSession()
    event = record_feedback_event(
        session,  # type: ignore[arg-type]
        member_profile_id=7,
        paper_id=42,
        action="interested",
        topics=["LLM", "llm", " LLM ", "RAG", "rag"],
    )
    assert event is not None
    assert event.payload is not None
    assert event.payload["topics"] == ["LLM", "RAG"]


def test_update_inferred_guards_nan_supersedes_deep_dive_and_dedups_redelivery() -> None:
    now = datetime.now(UTC)

    class FakeSession:
        def __init__(self, profile: MemberProfile, events: list[ProfileEvent]) -> None:
            self.profile = profile
            self.events = events

        def get(self, model, pk):  # type: ignore[no-untyped-def]
            return self.profile if model is MemberProfile and pk == self.profile.id else None

        def scalars(self, _stmt):  # type: ignore[no-untyped-def]
            return iter(self.events)

    profile = MemberProfile(
        id=9,
        primary_chat_id="chat",
        open_id="ou",
        research_direction="",
        keywords=[],
        negative_keywords=[],
        profile_data={},
    )
    events = [
        # NaN and Inf weight_delta must be skipped cleanly without poisoning topic weights.
        ProfileEvent(
            member_profile_id=9,
            event_type="feedback_interested",
            payload={"paper_id": 1, "topics": ["PoisonNaN"], "weight_delta": float("nan")},
            created_at=now,
        ),
        ProfileEvent(
            member_profile_id=9,
            event_type="feedback_interested",
            payload={"paper_id": 2, "topics": ["PoisonInf"], "weight_delta": float("inf")},
            created_at=now,
        ),
        # Earlier deep_dive on paper 10 is superseded by newer not_relevant on paper 10.
        ProfileEvent(
            member_profile_id=9,
            event_type="feedback_deep_dive",
            payload={"paper_id": 10, "topics": ["SupersededTopic"], "weight_delta": 0.5},
            created_at=now - timedelta(hours=2),
        ),
        ProfileEvent(
            member_profile_id=9,
            event_type="feedback_not_relevant",
            payload={"paper_id": 10, "topics": ["SupersededTopic"], "weight_delta": 0.2},
            created_at=now - timedelta(hours=1),
        ),
        # Duplicate deep_dive events for paper 20 (Celery redelivery) must only count once.
        ProfileEvent(
            member_profile_id=9,
            event_type="feedback_deep_dive",
            payload={
                "paper_id": 20,
                "topics": ["RedeliveredTopic", "redeliveredtopic"],
                "weight_delta": 0.5,
            },
            created_at=now - timedelta(minutes=5),
        ),
        ProfileEvent(
            member_profile_id=9,
            event_type="feedback_deep_dive",
            payload={"paper_id": 20, "topics": ["RedeliveredTopic"], "weight_delta": 0.5},
            created_at=now - timedelta(minutes=4),
        ),
    ]
    data = update_inferred_profile(FakeSession(profile, events), 9)  # type: ignore[arg-type]
    pos = {item["name"]: item["weight"] for item in data["inferred"]["directions"]}
    neg = {item["name"]: item["weight"] for item in data["inferred"]["negative_topics"]}
    assert "PoisonNaN" not in pos
    assert "PoisonInf" not in pos
    assert "SupersededTopic" not in pos
    assert "SupersededTopic" in neg
    assert pos["RedeliveredTopic"] == 0.5

