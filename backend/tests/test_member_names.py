"""Unit tests for the shared member display-name resolution used across surfaces."""

from __future__ import annotations

from typing import Any

from app.db.models import MemberAccount
from app.services.member_names import resolve_account_names, resolve_display_names


class _Result:
    def __init__(self, rows: list[tuple[str, str | None]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[str, str | None]]:
        return self._rows


class RecordingSession:
    """Serves canned profile rows and counts the SELECTs the code issues."""

    def __init__(self, rows: list[tuple[str, str | None]] | None = None) -> None:
        self._rows = rows or []
        self.executed = 0

    def execute(self, _statement: Any) -> _Result:
        self.executed += 1
        return _Result(self._rows)


def test_admin_display_name_wins_without_any_query() -> None:
    session = RecordingSession([("ou_a", "飞书名")])
    assert resolve_display_names(session, [("ou_a", "管理员名")]) == {"ou_a": "管理员名"}
    assert session.executed == 0


def test_blank_display_name_falls_back_to_feishu_name() -> None:
    session = RecordingSession([("ou_a", "张三")])
    assert resolve_display_names(session, [("ou_a", None)]) == {"ou_a": "张三"}
    assert session.executed == 1


def test_whitespace_only_display_name_counts_as_blank() -> None:
    session = RecordingSession([("ou_a", "张三")])
    assert resolve_display_names(session, [("ou_a", "   ")]) == {"ou_a": "张三"}


def test_earliest_profile_row_wins_per_open_id() -> None:
    session = RecordingSession([("ou_a", "最早同步"), ("ou_a", "后来改名")])
    assert resolve_display_names(session, [("ou_a", None)]) == {"ou_a": "最早同步"}


def test_blank_profile_name_does_not_block_later_chat() -> None:
    session = RecordingSession([("ou_a", None), ("ou_a", "  "), ("ou_a", "李四")])
    assert resolve_display_names(session, [("ou_a", None)]) == {"ou_a": "李四"}


def test_one_query_covers_the_whole_batch_and_keeps_admin_names() -> None:
    session = RecordingSession([("ou_b", "组员乙"), ("ou_c", "组员丙"), ("ou_a", "飞书名")])
    names = resolve_display_names(
        session,
        [("ou_a", "管理员甲"), ("ou_b", None), ("ou_c", ""), ("ou_b", None)],
    )
    assert names == {"ou_a": "管理员甲", "ou_b": "组员乙", "ou_c": "组员丙"}
    assert session.executed == 1


def test_ids_without_any_known_name_are_absent() -> None:
    session = RecordingSession()
    assert resolve_display_names(session, [("ou_a", None)]) == {}
    assert session.executed == 1


def test_missing_open_id_is_skipped() -> None:
    session = RecordingSession()
    assert resolve_display_names(session, [(None, None), ("", "ignored")]) == {}
    assert session.executed == 0


def test_resolve_account_names_reads_account_columns() -> None:
    accounts = [
        MemberAccount(username="20230001", open_id="ou_a", display_name=None),
        MemberAccount(username="20230002", open_id="ou_b", display_name="管理员乙"),
    ]
    session = RecordingSession([("ou_a", "组员甲"), ("ou_b", "飞书名")])
    assert resolve_account_names(session, accounts) == {
        "ou_a": "组员甲",
        "ou_b": "管理员乙",
    }
