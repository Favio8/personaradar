"""Targeted checks for discover_personalized chat resolution errors."""

from unittest.mock import MagicMock, Mock, patch

import pytest

from app.core.config import Settings
from app.db.models import FeishuChat, JobRun
from app.services.pipeline import PipelineService


def make_service(session: MagicMock) -> PipelineService:
    settings = Settings(_env_file=None, openai_model="fake")
    with patch("app.core.redis.get_redis", side_effect=RuntimeError("no redis")):
        return PipelineService(
            session,
            settings=settings,
            arxiv_service=MagicMock(),
            arxiv_rss_service=MagicMock(),
            llm_service=MagicMock(),
            feishu_service=MagicMock(),
            cancel_check=lambda: False,
        )


def make_job(chat_id: str | None) -> JobRun:
    return JobRun(kind="manual_member_digest", chat_id=chat_id, parameters={})


def test_disabled_target_chat_error_names_chat() -> None:
    session = MagicMock()
    session.scalar.return_value = FeishuChat(
        chat_id="oc_old", chat_name="科研Agent内测小组", enabled=False
    )
    service = make_service(session)

    with pytest.raises(ValueError, match=r"科研Agent内测小组.*is disabled"):
        service.discover_personalized(make_job("oc_old"))


def test_missing_target_chat_error_names_chat_id() -> None:
    session = MagicMock()
    session.scalar.return_value = None
    service = make_service(session)

    with pytest.raises(ValueError, match=r"oc_missing.*does not exist"):
        service.discover_personalized(make_job("oc_missing"))


def test_ambiguous_enabled_chats_error_reports_count() -> None:
    session = MagicMock()
    session.scalars.return_value = [Mock(), Mock()]
    service = make_service(session)

    with pytest.raises(ValueError, match=r"enabled Feishu chat \(found 2\)"):
        service.discover_personalized(make_job(None))
