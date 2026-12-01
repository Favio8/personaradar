from app.services.commands import CommandType, clean_message_text, parse_command, split_topics


def test_clean_message_and_parse_direction() -> None:
    cleaned = clean_message_text("@_user_1 我的方向是 多模态大模型、医学影像", ["@_user_1"])
    command = parse_command(cleaned)

    assert command.type is CommandType.SET_DIRECTION
    assert command.argument == "多模态大模型、医学影像"


def test_parse_search_removes_suffix() -> None:
    command = parse_command("帮我找 diffusion model 最新论文")

    assert command.type is CommandType.SEARCH
    assert command.argument == "diffusion model"


def test_parse_direction_aliases() -> None:
    """Users phrase the direction command in several natural ways."""
    for text in (
        "我的研究方向是event-based track any point",
        "我的画像是事件相机目标检测",
        "我的方向是 多模态大模型",
    ):
        command = parse_command(text)
        assert command.type is CommandType.SET_DIRECTION
        assert command.argument


def test_split_topics_preserves_chinese_phrases() -> None:
    assert split_topics("多模态大模型、医学影像，多模态大模型") == [
        "多模态大模型",
        "医学影像",
    ]


def test_split_topics_keeps_english_multiword_phrase() -> None:
    assert split_topics("Event Camera 3D/4D Reconstruction") == [
        "Event Camera 3D/4D Reconstruction"
    ]


def test_split_topics_splits_english_on_commas() -> None:
    assert split_topics("event camera, neuromorphic vision") == [
        "event camera",
        "neuromorphic vision",
    ]


def test_parse_schedule_status() -> None:
    assert parse_command("定时任务").type is CommandType.SCHEDULE_STATUS


def test_parse_test_digest() -> None:
    assert parse_command("立即测试").type is CommandType.TEST_DIGEST
    assert parse_command("测试推荐").type is CommandType.TEST_DIGEST


