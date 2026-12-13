from datetime import datetime
from zoneinfo import ZoneInfo

from app.db.models import FeishuChat
from app.services.night_queue import is_night, min_interval_seconds, next_silence_end


def _chat(**kwargs) -> FeishuChat:
    data = {
        "chat_id": "oc_test",
        "timezone": "Asia/Shanghai",
        "push_config": {
            "night_silence": {"enabled": True, "start": "22:00", "end": "08:00"},
            "min_interval_minutes": 5,
        },
    }
    data.update(kwargs)
    return FeishuChat(**data)


def test_is_night_cross_midnight() -> None:
    chat = _chat()
    night = datetime(2026, 7, 17, 23, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    day = datetime(2026, 7, 17, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert is_night(chat, now=night) is True
    assert is_night(chat, now=day) is False


def test_is_night_disabled() -> None:
    chat = _chat(
        push_config={"night_silence": {"enabled": False, "start": "22:00", "end": "08:00"}}
    )
    night = datetime(2026, 7, 17, 23, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    assert is_night(chat, now=night) is False


def test_next_silence_end_after_window() -> None:
    chat = _chat()
    now = datetime(2026, 7, 17, 23, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    end = next_silence_end(chat, now=now)
    local = end.astimezone(ZoneInfo("Asia/Shanghai"))
    assert local.hour == 8
    assert local.minute == 0
    assert local.date() == datetime(2026, 7, 18).date()


def test_min_interval_from_config() -> None:
    chat = _chat(push_config={"min_interval_minutes": 10})
    assert min_interval_seconds(chat) == 600
    assert min_interval_seconds(None) == 300


def test_dequeue_due_uses_for_update_skip_locked() -> None:
    from sqlalchemy.dialects import postgresql

    from app.services.night_queue import NightQueueService

    captured: list[object] = []

    class _Recorder:
        def scalars(self, stmt: object) -> list[object]:
            captured.append(stmt)
            return []

    NightQueueService(_Recorder()).dequeue_due(limit=10)  # type: ignore[arg-type]
    sql = str(captured[0].compile(dialect=postgresql.dialect())).upper()  # type: ignore[union-attr]
    assert "FOR UPDATE SKIP LOCKED" in sql


def test_process_night_queue_skips_when_redis_lock_is_held(monkeypatch) -> None:
    from app.workers import tasks

    class _BusyLock:
        def acquire(self, blocking: bool = False) -> bool:
            assert blocking is False
            return False

    class _BusyRedis:
        def lock(self, *_args: object, **_kwargs: object) -> _BusyLock:
            return _BusyLock()

    monkeypatch.setattr(tasks, "_redis", lambda decode_responses=False: _BusyRedis())
    monkeypatch.setattr(
        tasks,
        "SessionLocal",
        lambda: (_ for _ in ()).throw(AssertionError("should not open DB when lock is held")),
    )
    result = tasks.process_night_queue()
    assert result == {"sent": 0, "failed": 0, "checked": 0, "skipped": True}
