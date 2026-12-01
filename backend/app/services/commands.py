import re
from dataclasses import dataclass
from enum import StrEnum

BOT_NAME = "科研雷达"
ALL_MENTION_KEY = "@_all"


class CommandType(StrEnum):
    TEST = "test"
    HELP = "help"
    SET_DIRECTION = "set_direction"
    SUBSCRIBE = "subscribe"
    EXCLUDE = "exclude"
    SHOW_PROFILE = "show_profile"
    SEARCH = "search"
    DAILY_DIGEST = "daily_digest"
    TEST_DIGEST = "test_digest"
    SCHEDULE_STATUS = "schedule_status"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ParsedCommand:
    type: CommandType
    argument: str = ""


def mentions_bot(mention_names: list[str | None] | None, text: str) -> bool:
    """Whether the bot is explicitly @-mentioned (by display name or literal text)."""
    if any((name or "") == BOT_NAME for name in mention_names or []):
        return True
    return f"@{BOT_NAME}" in text


def clean_message_text(text: str, mention_keys: list[str] | None = None) -> str:
    cleaned = text.strip()
    for key in mention_keys or []:
        cleaned = cleaned.replace(key, " ")
    cleaned = re.sub(rf"@{re.escape(BOT_NAME)}\s*", " ", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip()


def parse_command(text: str) -> ParsedCommand:
    normalized = text.strip()
    if normalized in {"测试", "test", "ping"}:
        return ParsedCommand(CommandType.TEST)
    if normalized in {"帮助", "help", "?", "？"}:
        return ParsedCommand(CommandType.HELP)
    if normalized == "查看我的方向":
        return ParsedCommand(CommandType.SHOW_PROFILE)
    if normalized in {"今日推荐", "今天推荐"}:
        return ParsedCommand(CommandType.DAILY_DIGEST)
    if normalized in {"立即测试", "测试推荐", "立即推荐"}:
        return ParsedCommand(CommandType.TEST_DIGEST)
    if normalized in {"定时任务", "任务状态", "定时任务状态"}:
        return ParsedCommand(CommandType.SCHEDULE_STATUS)

    prefixes = (
        ("我的方向是", CommandType.SET_DIRECTION),
        ("我的研究方向是", CommandType.SET_DIRECTION),
        ("我的画像是", CommandType.SET_DIRECTION),
        ("订阅", CommandType.SUBSCRIBE),
        ("不看", CommandType.EXCLUDE),
        ("搜索", CommandType.SEARCH),
        ("帮我找", CommandType.SEARCH),
    )
    for prefix, command_type in prefixes:
        if normalized.startswith(prefix):
            argument = normalized.removeprefix(prefix).strip(" ：:")
            if command_type is CommandType.SEARCH:
                argument = re.sub(r"\s*(最新)?论文$", "", argument).strip()
            return ParsedCommand(command_type, argument)
    return ParsedCommand(CommandType.UNKNOWN, normalized)


def split_topics(value: str) -> list[str]:
    """Split research topics on punctuation delimiters only.

    English multi-word phrases (e.g. "Event Camera 3D/4D Reconstruction") are kept
    intact so matching and explore signals do not collapse to generic tokens.
    """
    topics = [item.strip() for item in re.split(r"[,，、;；\n]+", value) if item.strip()]
    return list(dict.fromkeys(topics))
