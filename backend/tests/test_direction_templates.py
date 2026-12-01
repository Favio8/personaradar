from app.schemas.llm import ARXIV_CATEGORY_WHITELIST
from app.services.direction_templates import (
    apply_template,
    categories_from_config,
    get_template,
    keywords_from_config,
    list_templates,
    normalize_direction_config,
    source_flag,
)


def test_list_templates_has_three_builtin() -> None:
    items = list_templates()
    ids = {item["template_id"] for item in items}
    assert ids == {"event-imaging", "multimodal-llm", "general-ai"}
    for item in items:
        for category in item["arxiv_categories"]:
            assert category in ARXIV_CATEGORY_WHITELIST


def test_apply_template_sets_template_id() -> None:
    config = apply_template("event-imaging")
    assert config["template_id"] == "event-imaging"
    assert "event camera" in config["keywords"]
    assert source_flag(config, "pubmed") is False


def test_normalize_drops_invalid_categories() -> None:
    config = normalize_direction_config(
        {
            "keywords": ["a", "a", "  b  "],
            "arxiv_categories": ["cs.CV", "not.a.cat", "cs.AI"],
            "sources": {"pubmed": True},
        }
    )
    assert config["keywords"] == ["a", "b"]
    assert config["arxiv_categories"] == ["cs.CV", "cs.AI"]
    assert config["sources"]["pubmed"] is True


def test_helpers_and_unknown_template() -> None:
    assert get_template("nope") is None
    assert categories_from_config({"arxiv_categories": ["cs.CV"]}) == ["cs.CV"]
    assert keywords_from_config({"keywords": ["x"]}) == ["x"]
    assert source_flag({}, "pubmed") is None
