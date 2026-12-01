from datetime import UTC, date, datetime, timedelta

from app.db.models import Paper
from app.services.supervisor import SupervisorService


class FakeScalarResult:
    def __init__(self, value):
        self._value = value

    def all(self):
        return self._value

    def __iter__(self):
        return iter(self._value)


class FakeSession:
    """Minimal session stub for pure unit-style supervisor tests."""

    def __init__(self) -> None:
        self._overview = (0, 0, 0)
        self._match_rows: list = []
        self._cross_counts: list = []
        self._papers: dict[int, Paper] = {}
        self._name_rows: list = []
        self._covered_categories: list = []
        self._recent_papers: list[Paper] = []
        self.added: list = []
        self._call = 0

    def scalar(self, _stmt):
        # Used by overview counts in sequence when execute not used;
        # tests call methods that use execute for complex queries.
        return 0

    def scalars(self, _stmt):
        vals = list(self._papers.values()) if self._papers else self._recent_papers
        return FakeScalarResult(vals)

    def execute(self, stmt):
        # Heuristic: return different fixtures based on call order / SQL text
        text_stmt = str(stmt)
        if "member_recommendations" in text_stmt or "member_feedback" in text_stmt:
            return FakeExecute(None)
        if "count" in text_stmt.lower() and "papers" in text_stmt.lower():
            return FakeExecute(None)
        if "group_by" in text_stmt.lower() and "paper_id" in text_stmt.lower():
            return FakeExecute(self._cross_counts)
        if "matched_keywords" in text_stmt or "open_id" in text_stmt:
            cond = self._name_rows and "paper_id" in text_stmt and "open_id" in text_stmt
            if cond and self._call > 0:
                self._call += 1
                return FakeExecute(self._name_rows)
            self._call += 1
            return FakeExecute(self._match_rows)
        if "categories" in text_stmt:
            return FakeExecute(self._covered_categories)
        return FakeExecute([])

    def flush(self) -> None:
        return None

    def add(self, obj) -> None:
        self.added.append(obj)


class FakeExecute:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows or []

    def one(self):
        return self._rows


def test_coverage_matrix_aggregates_keywords() -> None:
    session = FakeSession()
    # id, chat_id, name, open_id, keywords, score
    session._match_rows = [
        (1, "chat", "Alice", "ou_a", ["MRI", "segmentation"], 90),
        (1, "chat", "Alice", "ou_a", ["MRI"], 80),
        (2, "chat", "Bob", "ou_b", ["MRI"], 70),
    ]
    service = SupervisorService(session)  # type: ignore[arg-type]

    def execute(_stmt):
        return FakeExecute(session._match_rows)

    session.execute = execute  # type: ignore[method-assign]
    matrix = service.get_coverage_matrix("chat")
    assert "Alice" in matrix["members"]
    assert "Bob" in matrix["members"]
    assert "MRI" in matrix["topics"]
    assert len(matrix["matrix"]) == 2


def test_coverage_matrix_prefixes_members_when_multi_chat() -> None:
    session = FakeSession()
    session._match_rows = [
        (1, "oc_a", "Alice", "ou_a", ["MRI"], 90),
        (2, "oc_b", "Alice", "ou_b", ["VLM"], 85),
    ]

    def execute(stmt):
        text_stmt = str(stmt)
        if "feishu_chats" in text_stmt.lower() or "chat_name" in text_stmt.lower():
            return FakeExecute([("oc_a", "成像群"), ("oc_b", "大模型群")])
        return FakeExecute(session._match_rows)

    session.execute = execute  # type: ignore[method-assign]
    service = SupervisorService(session)  # type: ignore[arg-type]
    matrix = service.get_coverage_matrix(["oc_a", "oc_b"])
    assert any("成像群" in m for m in matrix["members"])
    assert any("大模型群" in m for m in matrix["members"])


def test_overview_sums_recommendations_across_chats() -> None:
    session = FakeSession()
    counts = {"papers": 3, "rec": 0}

    def scalar(stmt):
        text_stmt = str(stmt).lower()
        if "papers" in text_stmt and "count" in text_stmt:
            return counts["papers"]
        if "member_recommendations" in text_stmt:
            counts["rec"] += 1
            return 4
        if "member_feedback" in text_stmt:
            return 2
        return 0

    session.scalar = scalar  # type: ignore[method-assign]
    service = SupervisorService(session)  # type: ignore[arg-type]
    overview = service.get_overview(["oc_a", "oc_b"])
    assert overview["new_papers"] == 3
    assert overview["recommended"] == 4
    assert overview["interactions"] == 2
    assert overview["chat_count"] == 2


def test_seminar_picks_subset_of_cross() -> None:
    """seminar_picks is top 5 of cross_topics."""
    session = FakeSession()
    service = SupervisorService(session)  # type: ignore[arg-type]
    fake_cross = [
        {"paper_id": i, "title": f"t{i}", "members": ["a", "b"], "member_count": 2}
        for i in range(7)
    ]
    service.get_cross_topics = lambda chat_id, window=None: fake_cross  # type: ignore[method-assign]
    picks = service.get_seminar_picks("chat")
    assert len(picks) == 5
    assert picks[0]["paper_id"] == 0


def test_direction_gaps_excludes_covered() -> None:
    session = FakeSession()
    now = datetime.now(UTC)
    covered_paper = Paper(
        id=1,
        source="arxiv",
        external_id="1",
        title="c",
        abstract="",
        authors=[],
        url="u",
        pdf_url=None,
        categories=["cs.CV"],
        published_at=now,
        raw={},
    )
    hot_paper = Paper(
        id=2,
        source="arxiv",
        external_id="2",
        title="h",
        abstract="",
        authors=[],
        url="u",
        pdf_url=None,
        categories=["cs.CV", "cs.LG"],
        published_at=now,
        raw={},
    )
    # make hot_paper appear many times via list
    session._covered_categories = [(["cs.CV"],)]
    session._recent_papers = [hot_paper] * 5 + [covered_paper]
    session._papers = {}

    def execute(stmt):
        text_stmt = str(stmt)
        t = text_stmt.lower()
        if "join" in t or "paper_match" in t or "PaperMatch" in text_stmt:
            return FakeExecute([(["cs.CV"],)])
        return FakeExecute([])

    def scalars(stmt):
        return FakeScalarResult(session._recent_papers)

    session.execute = execute  # type: ignore[method-assign]
    session.scalars = scalars  # type: ignore[method-assign]
    service = SupervisorService(session)  # type: ignore[arg-type]
    gaps = service.get_direction_gaps("chat")
    directions = {g["direction"] for g in gaps}
    assert "cs.CV" not in directions
    assert "cs.LG" in directions


def test_generate_weekly_report_adds_row() -> None:
    session = FakeSession()
    service = SupervisorService(session)  # type: ignore[arg-type]
    ov = {"new_papers": 1, "recommended": 2, "interactions": 0, "interaction_rate": 0.0}
    service.get_overview = lambda chat_id, window=None: ov  # type: ignore[method-assign]
    service.get_cross_topics = lambda chat_id, window=None: []  # type: ignore[method-assign]
    service.get_direction_gaps = lambda chat_id, window=None: []  # type: ignore[method-assign]

    def scalar(_stmt):
        return None

    session.scalar = scalar  # type: ignore[method-assign]
    report = service.generate_weekly_report("oc_test")
    assert report["chat_id"] == "oc_test"
    assert "week_start" in report
    assert len(session.added) == 1


def test_generate_weekly_report_includes_member_comments() -> None:
    session = FakeSession()
    service = SupervisorService(session)  # type: ignore[arg-type]
    ov = {"new_papers": 1, "recommended": 2, "interactions": 0, "interaction_rate": 0.0}
    service.get_overview = lambda chat_id, window=None: ov  # type: ignore[method-assign]
    service.get_cross_topics = lambda chat_id, window=None: []  # type: ignore[method-assign]
    service.get_direction_gaps = lambda chat_id, window=None: []  # type: ignore[method-assign]
    comments = [
        {
            "paper_id": 101,
            "title": "Paper A",
            "url": "http://a",
            "comments": [{"member_name": "Alice", "content": "很棒", "sentiment": "positive"}],
        }
    ]
    service.get_comments = lambda chat_id, window=None: comments  # type: ignore[method-assign]
    session.scalar = lambda _stmt: None  # type: ignore[method-assign]

    report = service.generate_weekly_report("oc_test")

    data = report["report_data"]
    assert data["comments"] == comments
    assert data["summary"]["comment_count"] == 1


def test_get_comments_groups_by_paper_and_truncates() -> None:
    session = FakeSession()
    created = datetime(2026, 7, 15, 10, tzinfo=UTC)
    rows = [
        (101, "观点 " * 60, "positive", created, "Alice", "Paper A", "http://a", "ou_a"),
        (101, "短评", "negative", created, None, "Paper A", "http://a", "ou_a"),
        (102, "另一篇的点评", "neutral", created, "Bob", "Paper B", "http://b", "ou_b"),
    ]
    def execute(stmt):
        return FakeExecute(rows) if "paper_comments" in str(stmt) else FakeExecute([])

    session.execute = execute  # type: ignore[method-assign]
    service = SupervisorService(session)  # type: ignore[arg-type]

    groups = service.get_comments("oc_a")

    assert [group["paper_id"] for group in groups] == [101, 102]
    first = groups[0]["comments"]
    assert len(first) == 2
    # Long content is truncated to the weekly display limit.
    assert first[0]["content"].endswith("…")
    assert len(first[0]["content"]) == 80
    # Missing member names fall back to a generic label.
    assert first[1]["member_name"] == "组员"


def test_get_comments_capped_at_fifteen() -> None:
    session = FakeSession()
    created = datetime(2026, 7, 15, 10, tzinfo=UTC)
    rows = [
        (i, f"点评{i}", "positive", created, "Alice", f"Paper {i}", f"http://{i}", f"ou_{i}")
        for i in range(20)
    ]
    session.execute = lambda _stmt: FakeExecute(rows)  # type: ignore[method-assign]
    service = SupervisorService(session)  # type: ignore[arg-type]

    groups = service.get_comments("oc_a")

    total = sum(len(group["comments"]) for group in groups)
    assert total == 15


def test_get_comments_empty_without_chat_ids() -> None:
    session = FakeSession()
    service = SupervisorService(session)  # type: ignore[arg-type]
    assert service.get_comments([]) == []


def test_get_comments_falls_back_to_sibling_profile_name() -> None:
    """Empty Feishu-synced name resolves via the person's other profile."""
    session = FakeSession()
    created = datetime(2026, 7, 15, 10, tzinfo=UTC)
    rows = [(101, "不错", "positive", created, "", "Paper A", "http://a", "ou_x")]

    def execute(stmt):
        text_stmt = str(stmt)
        if "paper_comments" in text_stmt:
            return FakeExecute(rows)
        if "member_accounts" in text_stmt:
            return FakeExecute([("ou_x", "账号名")])
        if "member_profiles" in text_stmt:
            return FakeExecute([("ou_x", "张铭扬")])
        return FakeExecute([])

    session.execute = execute  # type: ignore[method-assign]
    service = SupervisorService(session)  # type: ignore[arg-type]

    groups = service.get_comments("oc_a")

    assert groups[0]["comments"][0]["member_name"] == "张铭扬"


def test_generate_weekly_report_covers_last_completed_week() -> None:
    """Header range must be the previous calendar week, never the current one."""
    session = FakeSession()
    service = SupervisorService(session)  # type: ignore[arg-type]
    ov = {"new_papers": 0, "recommended": 0, "interactions": 0, "interaction_rate": 0.0}
    service.get_overview = lambda chat_id, window=None: ov  # type: ignore[method-assign]
    service.get_cross_topics = lambda chat_id, window=None: []  # type: ignore[method-assign]
    service.get_direction_gaps = lambda chat_id, window=None: []  # type: ignore[method-assign]
    session.scalar = lambda _stmt: None  # type: ignore[method-assign]

    report = service.generate_weekly_report("oc_test")

    today = date.today()
    expected_start = today - timedelta(days=today.weekday() + 7)
    expected_end = expected_start + timedelta(days=6)
    assert report["week_start"] == expected_start.isoformat()
    assert report["week_end"] == expected_end.isoformat()
    assert expected_end < today


def _paper(paper_id: int, categories: list[str]) -> Paper:
    return Paper(
        id=paper_id,
        source="arxiv",
        external_id=str(paper_id),
        title=f"t{paper_id}",
        abstract="",
        authors=[],
        url="u",
        pdf_url=None,
        categories=categories,
        published_at=datetime.now(UTC),
        raw={},
    )


def _stub_direction_gaps(session: FakeSession, recent: list[Paper], covered: list) -> None:
    def execute(stmt):
        text_stmt = str(stmt)
        t = text_stmt.lower()
        if "join" in t or "paper_match" in t or "PaperMatch" in text_stmt:
            return FakeExecute(covered)
        return FakeExecute([])

    def scalars(_stmt):
        return FakeScalarResult(recent)

    session.execute = execute  # type: ignore[method-assign]
    session.scalars = scalars  # type: ignore[method-assign]


def test_direction_gaps_severity_high_when_count_at_least_20() -> None:
    session = FakeSession()
    # 25 papers all carrying cs.AI -> cnt=25 >= 20 -> high
    recent = [_paper(i, ["cs.AI"]) for i in range(25)]
    _stub_direction_gaps(session, recent, covered=[(["cs.CV"],)])

    service = SupervisorService(session)  # type: ignore[arg-type]
    gaps = service.get_direction_gaps("chat")
    assert len(gaps) == 1
    assert gaps[0]["direction"] == "cs.AI"
    assert gaps[0]["paper_count_7d"] == 25
    assert gaps[0]["severity"] == "high"


def test_direction_gaps_severity_medium_when_count_below_20() -> None:
    session = FakeSession()
    # 12 papers carrying cs.LG -> cnt=12 < 20 -> medium
    recent = [_paper(i, ["cs.LG"]) for i in range(12)]
    _stub_direction_gaps(session, recent, covered=[])

    service = SupervisorService(session)  # type: ignore[arg-type]
    gaps = service.get_direction_gaps("chat")
    assert len(gaps) == 1
    assert gaps[0]["direction"] == "cs.LG"
    assert gaps[0]["paper_count_7d"] == 12
    assert gaps[0]["severity"] == "medium"


class _FakeReportRow:
    def __init__(self, pushed: bool) -> None:
        self.id = 1
        self.chat_id = "oc_test"
        self.week_start = date(2026, 7, 13)
        self.week_end = date(2026, 7, 19)
        self.pushed_at = datetime(2026, 7, 20, 9, 0, tzinfo=UTC) if pushed else None
        self.created_at = datetime(2026, 7, 20, 9, 0, tzinfo=UTC)
        self.report_data = {"summary": {"new_papers": 3}}


def test_list_reports_returns_structured_items() -> None:
    session = FakeSession()
    fake_row = _FakeReportRow(pushed=True)

    def scalars(_stmt):
        return FakeScalarResult([fake_row])

    session.scalars = scalars  # type: ignore[method-assign]
    service = SupervisorService(session)  # type: ignore[arg-type]
    items = service.list_reports("oc_test")
    assert len(items) == 1
    item = items[0]
    assert item["id"] == 1
    assert item["chat_id"] == "oc_test"
    assert item["week_start"] == "2026-07-13"
    assert item["week_end"] == "2026-07-19"
    assert item["pushed_at"] is not None
    assert item["report_data"] == {"summary": {"new_papers": 3}}


def test_list_reports_handles_unpushed_report() -> None:
    session = FakeSession()
    fake_row = _FakeReportRow(pushed=False)

    def scalars(_stmt):
        return FakeScalarResult([fake_row])

    session.scalars = scalars  # type: ignore[method-assign]
    service = SupervisorService(session)  # type: ignore[arg-type]
    items = service.list_reports("oc_test")
    assert items[0]["pushed_at"] is None
