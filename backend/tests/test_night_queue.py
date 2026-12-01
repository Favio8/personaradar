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
