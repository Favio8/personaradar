"""Push mode (group card vs direct message) behavior."""

from unittest.mock import MagicMock, patch

from app.core.config import Settings
from app.db.models import FeishuChat
from app.services.cards import (
    DigestItem,
    RecommendedMember,
    build_digest_card,
    build_realtime_card,
)
from app.services.night_queue import PUSH_MODE_DIRECT, PUSH_MODE_GROUP, news_push_mode, push_mode
from app.services.pipeline import PipelineService


def _chat(push_config: dict[str, object] | None) -> FeishuChat:
    return FeishuChat(chat_id="oc_mode", timezone="Asia/Shanghai", push_config=push_config)


def _item(members: list[RecommendedMember]) -> DigestItem:
    return DigestItem(
        paper_id=7,
        title="Event Camera 4D Reconstruction",
        url="https://arxiv.org/abs/2601.00001",
        summary_zh="事件相机四维重建方法。",
        members=members,
    )


def test_push_mode_defaults_to_group() -> None:
    assert push_mode(None) == PUSH_MODE_GROUP
    assert push_mode(_chat(None)) == PUSH_MODE_GROUP
    assert push_mode(_chat({})) == PUSH_MODE_GROUP
    assert push_mode(_chat({"push_mode": "broadcast"})) == PUSH_MODE_GROUP


def test_push_mode_direct() -> None:
    assert push_mode(_chat({"push_mode": "direct"})) == PUSH_MODE_DIRECT
    assert push_mode(_chat({"push_mode": " Direct "})) == PUSH_MODE_DIRECT


def test_news_push_mode_is_independent_of_paper_mode() -> None:
    assert news_push_mode(None) == PUSH_MODE_GROUP
    assert news_push_mode(_chat({"push_mode": "direct"})) == PUSH_MODE_GROUP
    assert news_push_mode(_chat({"news_push_mode": "direct"})) == PUSH_MODE_DIRECT
    assert news_push_mode(_chat({"push_mode": "group", "news_push_mode": "direct"})) == PUSH_MODE_DIRECT


def test_personal_realtime_card_has_no_mentions() -> None:
    member = RecommendedMember(open_id="ou_a", score=90, reason="高度相关")
    card = str(build_realtime_card(_item([member]), personal=True))
    assert "<at" not in card
    assert "推荐给" not in card
    assert "90%" in card
    # Group variant keeps the @mention.
    assert '<at id="ou_a"></at>' in str(build_realtime_card(_item([member])))


def test_personal_digest_card_has_no_mentions() -> None:
    member = RecommendedMember(open_id="ou_a", score=88, reason="画像相关")
    card = str(build_digest_card([_item([member])], personal=True))
    assert "<at" not in card
    assert "推荐给" not in card
    assert "今日为你推荐" in card
    assert '<at id="ou_a"></at>' in str(build_digest_card([_item([member])]))


def _pipeline(feishu: MagicMock) -> PipelineService:
    settings = Settings(_env_file=None)
    with patch("app.core.redis.get_redis", side_effect=RuntimeError("no redis")):
        service = PipelineService(
            MagicMock(),
            settings=settings,
            arxiv_service=MagicMock(),
            arxiv_rss_service=MagicMock(),
            llm_service=MagicMock(),
            feishu_service=feishu,
        )
    service._refresh_delivery_items = MagicMock(side_effect=lambda chat_id, items, **kwargs: items)
    return service


def test_send_realtime_direct_dms_each_member() -> None:
    feishu = MagicMock()
    feishu.send_card_to_user.side_effect = ["om_1", "om_2"]
    service = _pipeline(feishu)
    chat = _chat({"push_mode": "direct"})
    item = _item(
        [
            RecommendedMember(open_id="ou_a", score=90, reason="r1"),
            RecommendedMember(open_id="ou_b", score=85, reason="r2"),
        ]
    )
    message_id, delivered, fallback = service._send_realtime_direct(chat, item)
    assert message_id == "om_1"
    assert delivered == ["ou_a", "ou_b"]
    assert fallback == []
    assert feishu.send_card_to_user.call_count == 2
    feishu.send_card.assert_not_called()


def test_send_realtime_direct_falls_back_to_group() -> None:
    feishu = MagicMock()
    feishu.send_card_to_user.side_effect = ["om_1", RuntimeError("bot not visible")]
    feishu.send_card.return_value = "om_group"
    service = _pipeline(feishu)
    chat = _chat({"push_mode": "direct"})
    item = _item(
        [
            RecommendedMember(open_id="ou_a", score=90, reason="r1"),
            RecommendedMember(open_id="ou_b", score=85, reason="r2"),
        ]
    )
    message_id, delivered, fallback = service._send_realtime_direct(chat, item)
    assert message_id == "om_1"
    assert delivered == ["ou_a", "ou_b"]
    assert fallback == ["ou_b"]
    feishu.send_card.assert_called_once()
    group_card = str(feishu.send_card.call_args.args[1])
    assert '<at id="ou_b"></at>' in group_card
    assert "ou_a" not in group_card
