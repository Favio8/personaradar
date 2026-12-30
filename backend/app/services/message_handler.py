import json
import logging
from dataclasses import dataclass
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import object_session

from app.core.config import get_settings
from app.db.models import CommandLog, JobRun, MemberProfile
from app.db.session import SessionLocal
from app.services.commands import CommandType, clean_message_text, parse_command
from app.services.feishu_service import FeishuService
from app.services.member_chats import (
    chats_for_profile,
    profile_for_open_id,
    subscriptions_for_profile,
)
from app.services.profile_learning import record_admin_update
from app.services.profiles import (
    add_keywords,
    add_negative_keywords,
    ensure_chat,
    ensure_profile,
    render_profile,
    set_direction,
)
from app.workers.tasks import enqueue_digest, enqueue_member_digest, enqueue_record_search

logger = logging.getLogger(__name__)

HELP_TEXT = """科研雷达支持以下命令：
测试
我的方向是 多模态大模型、医学影像
订阅 图神经网络、推荐系统
不看 区块链
查看我的方向
搜索 multimodal medical imaging
今日推荐
立即测试
定时任务

除「立即测试」外，以上命令也可以私聊我直接使用。"""

LEGACY_DIRECTION_BLOCKED_TEXT = (
    "你已有本人确认的研究方向，飞书命令不会覆盖已确认版本。"
    "请到组员门户“我的研究方向”修改并重新确认。"
)

DM_NO_PROFILE_TEXT = (
    "还没有找到你的画像。请先在所在的群里 @科研雷达 发言，或联系管理员在后台同步群成员后再试。"
)

DM_DISABLED_PROFILE_TEXT = (
    "你的画像已被管理员停用，暂时无法使用私聊命令。请联系导师/管理员在后台启用后再试。"
)

DM_NON_TEXT_TEXT = "目前私聊仅支持文字命令，请用文字发送，例如：查看我的方向、今日推荐。"

DM_NO_ENABLED_CHAT_TEXT = (
    "你所在的科研群当前均已停用（或尚未加入已启用的群），暂时无法生成推荐。"
    "\n请联系导师/管理员启用群后再试；历史推荐可登录组员门户查看。"
)


@dataclass(frozen=True, slots=True)
class IncomingMessage:
    message_id: str
    chat_id: str
    open_id: str
    user_id: str | None
    tenant_key: str | None
    text: str
    mention_keys: list[str]
    chat_type: str = "group"
    message_type: str = "text"


def extract_text_content(content: str) -> str:
    parsed = json.loads(content)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("text"), str):
        raise ValueError("Feishu message content does not contain text")
    return cast(str, parsed["text"])


def _schedule_status_text() -> str:
    with SessionLocal() as session:
        latest = session.scalar(
            select(JobRun).where(JobRun.kind == "daily_digest").order_by(JobRun.created_at.desc())
        )
    latest_text = (
        f"最近自动任务：{latest.kind} / {latest.status} / {latest.created_at:%Y-%m-%d %H:%M} UTC"
        if latest
        else "最近自动任务：暂无"
    )
    timezone = get_settings().schedule_timezone
    return (
        f"定时任务已启用，时区：{timezone}\n"
        "每天提前 30 分钟：读取 arXiv、初筛、摘要和匹配\n"
        f"每天 14:00：按成员推送最多 3 篇\n{latest_text}\n"
        "需要立即验证完整链路时请发送：立即测试"
    )


class MessageHandler:
    def __init__(self, feishu: FeishuService | None = None) -> None:
        self._feishu = feishu or FeishuService()

    def handle(self, incoming: IncomingMessage) -> None:
        cleaned = clean_message_text(incoming.text, incoming.mention_keys)
        parsed = parse_command(cleaned)

        if incoming.chat_type == "p2p":
            if incoming.message_type != "text":
                # Deduplicate non-text DMs via CommandLog so Feishu redeliveries do not spam.
                with SessionLocal() as session:
                    if session.scalar(
                        select(CommandLog.id).where(CommandLog.message_id == incoming.message_id)
                    ):
                        logger.info("Ignoring duplicate non-text Feishu DM %s", incoming.message_id)
                        return
                    session.add(
                        CommandLog(
                            message_id=incoming.message_id,
                            chat_id=incoming.chat_id,
                            open_id=incoming.open_id,
                            command=f"non_text:{incoming.message_type}"[:64],
                            raw_message="",
                            response=DM_NON_TEXT_TEXT,
                            status="completed",
                        )
                    )
                    try:
                        session.commit()
                    except IntegrityError:
                        session.rollback()
                        logger.info(
                            "Ignoring concurrently duplicated non-text DM %s", incoming.message_id
                        )
                        return
                self._feishu.reply_text(incoming.message_id, DM_NON_TEXT_TEXT)
                return
            self._handle_direct_chat(incoming, parsed.type, parsed.argument, cleaned)
            return

        with SessionLocal() as session:
            if session.scalar(
                select(CommandLog.id).where(CommandLog.message_id == incoming.message_id)
            ):
                logger.info("Ignoring duplicate Feishu message %s", incoming.message_id)
                return
            ensure_chat(session, incoming.chat_id, incoming.tenant_key)
            profile = ensure_profile(
                session,
                incoming.chat_id,
                incoming.open_id,
                incoming.user_id,
            )
            log = CommandLog(
                message_id=incoming.message_id,
                chat_id=incoming.chat_id,
                open_id=incoming.open_id,
                command=parsed.type.value,
                raw_message=cleaned,
            )
            session.add(log)

            try:
                if parsed.type in {
                    CommandType.SEARCH,
                    CommandType.DAILY_DIGEST,
                    CommandType.TEST_DIGEST,
                }:
                    session.commit()
                    response = self._execute(incoming, parsed.type, parsed.argument, profile)
                    with SessionLocal() as update_session:
                        persisted_log = update_session.scalar(
                            select(CommandLog).where(CommandLog.message_id == incoming.message_id)
                        )
                        if persisted_log is not None:
                            persisted_log.response = response
                            persisted_log.status = "completed"
                            update_session.commit()
                else:
                    response = self._execute(incoming, parsed.type, parsed.argument, profile)
                    log.response = response
                    log.status = "completed"
                    session.commit()
            except IntegrityError:
                session.rollback()
                logger.info("Ignoring concurrently duplicated message %s", incoming.message_id)
                return
            except Exception:
                session.rollback()
                logger.exception("Failed to handle Feishu message %s", incoming.message_id)
                self._feishu.reply_text(incoming.message_id, "命令处理失败，请稍后重试。")
                return

        self._feishu.reply_text(incoming.message_id, response)

    @staticmethod
    def _legacy_direction_blocked(profile: MemberProfile) -> bool:
        session = object_session(profile)
        if session is None:
            return False
        from app.services.research_directions import legacy_write_blocked

        return legacy_write_blocked(session, profile.open_id)

    def _execute(
        self,
        incoming: IncomingMessage,
        command_type: CommandType,
        argument: str,
        profile: MemberProfile,
    ) -> str:
        if command_type is CommandType.TEST:
            return "科研雷达已上线，可以开始记录研究方向。"
        if command_type is CommandType.HELP:
            return HELP_TEXT
        if command_type is CommandType.SHOW_PROFILE:
            return render_profile(profile)
        if command_type is CommandType.SET_DIRECTION:
            if not argument:
                return "请使用：我的方向是 多模态大模型、医学影像"
            if self._legacy_direction_blocked(profile):
                return LEGACY_DIRECTION_BLOCKED_TEXT
            set_direction(profile, argument)
            record_admin_update(profile, source="feishu_command")
            return f"研究方向已更新。\n{render_profile(profile)}"
        if command_type is CommandType.SUBSCRIBE:
            if not argument:
                return "请在“订阅”后填写关键词。"
            add_keywords(profile, argument)
            record_admin_update(profile, source="feishu_command")
            return f"订阅关键词已更新。\n{render_profile(profile)}"
        if command_type is CommandType.EXCLUDE:
            if not argument:
                return "请在“不看”后填写关键词。"
            add_negative_keywords(profile, argument)
            record_admin_update(profile, source="feishu_command")
            return f"不看关键词已更新。\n{render_profile(profile)}"
        if command_type is CommandType.SEARCH:
            if not argument:
                return "请使用：搜索 multimodal medical imaging"
            job_id, _ = enqueue_digest(
                "feishu_search",
                incoming.chat_id,
                query=argument,
                max_results=10,
                requester_open_id=incoming.open_id,
                source_message_id=incoming.message_id,
            )
            if profile.id is not None:
                enqueue_record_search(profile.id, argument)
            return f"论文搜索任务已创建：{job_id}。完成后会在群里发送结果。"
        if command_type is CommandType.DAILY_DIGEST:
            job_id, _ = enqueue_digest(
                "feishu_digest",
                incoming.chat_id,
                requester_open_id=incoming.open_id,
                source_message_id=incoming.message_id,
            )
            return f"今日推荐任务已创建：{job_id}。完成后会在群里发送结果。"
        if command_type is CommandType.TEST_DIGEST:
            job_id, _ = enqueue_digest(
                "feishu_test_digest",
                incoming.chat_id,
                requester_open_id=incoming.open_id,
                source_message_id=incoming.message_id,
            )
            return (
                f"完整链路测试任务已创建：{job_id}。"
                "系统将立即抓取、摘要、匹配并尝试向本群推送，通常需要数分钟。"
            )
        if command_type is CommandType.SCHEDULE_STATUS:
            return _schedule_status_text()
        return f"暂不支持这条命令。\n\n{HELP_TEXT}"

    def _handle_direct_chat(
        self,
        incoming: IncomingMessage,
        command_type: CommandType,
        argument: str,
        cleaned: str,
    ) -> None:
        """Handle a private (p2p) chat command.

        Profiles are looked up by ``open_id`` across all groups; the private
        chat itself is never registered as a ``FeishuChat`` and no profile is
        created here.
        """
        with SessionLocal() as session:
            if session.scalar(
                select(CommandLog.id).where(CommandLog.message_id == incoming.message_id)
            ):
                logger.info("Ignoring duplicate Feishu message %s", incoming.message_id)
                return
            profile = profile_for_open_id(session, incoming.open_id)
            subscriptions = (
                {
                    subscription.chat_id: subscription
                    for subscription in subscriptions_for_profile(session, profile.id)
                }
                if profile is not None
                else {}
            )
            profiles = (
                [
                    (
                        profile,
                        chat.chat_id,
                        chat.chat_name,
                        profile.enabled
                        and chat.enabled
                        and subscriptions.get(chat.chat_id) is not None
                        and subscriptions[chat.chat_id].enabled,
                    )
                    for chat in chats_for_profile(session, profile.id)
                ]
                if profile is not None
                else []
            )
            active_profiles = [row for row in profiles if row[3]]
            has_profile = profile is not None
            log = CommandLog(
                message_id=incoming.message_id,
                chat_id=incoming.chat_id,
                open_id=incoming.open_id,
                command=command_type.value,
                raw_message=cleaned,
            )
            session.add(log)

            try:
                if active_profiles and command_type in {
                    CommandType.SEARCH,
                    CommandType.DAILY_DIGEST,
                }:
                    # Persist the log before slow enqueue calls (they use their
                    # own sessions), mirroring the group branch.
                    session.commit()
                    response = self._execute_direct(
                        incoming, command_type, argument, active_profiles
                    )
                    with SessionLocal() as update_session:
                        persisted_log = update_session.scalar(
                            select(CommandLog).where(CommandLog.message_id == incoming.message_id)
                        )
                        if persisted_log is not None:
                            persisted_log.response = response
                            persisted_log.status = "completed"
                            update_session.commit()
                else:
                    if active_profiles:
                        response = self._execute_direct(
                            incoming, command_type, argument, active_profiles
                        )
                    elif has_profile and profile is not None and not profile.enabled:
                        response = DM_DISABLED_PROFILE_TEXT
                    elif has_profile:
                        response = DM_NO_ENABLED_CHAT_TEXT
                    else:
                        response = DM_NO_PROFILE_TEXT
                    log.response = response
                    log.status = "completed"
                    session.commit()
            except IntegrityError:
                session.rollback()
                logger.info("Ignoring concurrently duplicated message %s", incoming.message_id)
                return
            except Exception:
                session.rollback()
                logger.exception("Failed to handle Feishu DM %s", incoming.message_id)
                self._feishu.reply_text(incoming.message_id, "命令处理失败，请稍后重试。")
                return

        self._feishu.reply_text(incoming.message_id, response)

    def _execute_direct(
        self,
        incoming: IncomingMessage,
        command_type: CommandType,
        argument: str,
        profiles: list[Any],
    ) -> str:
        """Execute a DM command against ``(profile, chat_id, chat_name, enabled)`` rows."""
        recent_profile: MemberProfile = profiles[0][0]
        active_profile, active_chat_id, active_chat_name = next(
            (
                (profile, chat_id, chat_name or chat_id)
                for profile, chat_id, chat_name, chat_enabled in profiles
                if chat_enabled
            ),
            (None, None, ""),
        )
        if command_type is CommandType.TEST:
            return "科研雷达在线，私聊命令可用。发送“帮助”查看全部命令。"
        if command_type is CommandType.HELP:
            return HELP_TEXT
        if command_type is CommandType.SCHEDULE_STATUS:
            return _schedule_status_text()
        if command_type is CommandType.SHOW_PROFILE:
            chat_labels = "、".join(
                chat_name or chat_id_value
                for _profile, chat_id_value, chat_name, _enabled in profiles
            )
            return f"【账号画像】\n{render_profile(recent_profile)}\n所在群：{chat_labels}"
        if command_type is CommandType.SET_DIRECTION:
            if not argument:
                return "请使用：我的方向是 多模态大模型、医学影像"
            if self._legacy_direction_blocked(recent_profile):
                return LEGACY_DIRECTION_BLOCKED_TEXT
            set_direction(recent_profile, argument)
            record_admin_update(recent_profile, source="feishu_dm_command")
            return f"研究方向已更新到你的账号画像。\n{render_profile(recent_profile)}"
        if command_type is CommandType.SUBSCRIBE:
            if not argument:
                return "请在“订阅”后填写关键词。"
            add_keywords(recent_profile, argument)
            record_admin_update(recent_profile, source="feishu_dm_command")
            return f"订阅关键词已更新到你的账号画像。\n{render_profile(recent_profile)}"
        if command_type is CommandType.EXCLUDE:
            if not argument:
                return "请在“不看”后填写关键词。"
            add_negative_keywords(recent_profile, argument)
            record_admin_update(recent_profile, source="feishu_dm_command")
            return f"不看关键词已更新到你的账号画像。\n{render_profile(recent_profile)}"
        if command_type is CommandType.DAILY_DIGEST:
            if active_profile is None or active_chat_id is None:
                return DM_NO_ENABLED_CHAT_TEXT
            job_id, _ = enqueue_member_digest(active_profile.id, active_chat_id)
            return (
                f"个人推荐任务已创建：{job_id}。\n"
                f"结果将按「{active_chat_name}」的推送模式发送（私信模式下会直接私信给你）。"
            )
        if command_type is CommandType.SEARCH:
            if not argument:
                return "请使用：搜索 multimodal medical imaging"
            if active_profile is None or active_chat_id is None:
                return DM_NO_ENABLED_CHAT_TEXT
            job_id, _ = enqueue_digest(
                "feishu_search",
                active_chat_id,
                query=argument,
                max_results=10,
                requester_open_id=incoming.open_id,
                source_message_id=incoming.message_id,
            )
            if active_profile.id is not None:
                enqueue_record_search(active_profile.id, argument)
            return f"论文搜索任务已创建：{job_id}。结果将发送到「{active_chat_name}」。"
        if command_type is CommandType.TEST_DIGEST:
            return "「立即测试」会向全群推送，请在群里 @科研雷达 使用。"
        return f"暂不支持这条命令。\n\n{HELP_TEXT}"
