import os
from unittest.mock import patch

import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.services.topic_gptr import (
    TopicSearchConfigError,
    collect_with_gptr,
    make_capped_tavily,
    map_sources,
)


def test_map_sources_classifies_coverage_and_drops_unsafe_urls() -> None:
    sources, warnings = map_sources(
        [
            {"title": "Paper", "url": "https://doi.org/10.1000/abc", "raw_content": "abstract"},
            {
                "title": "News",
                "url": "https://www.reuters.com/world/story",
                "raw_content": "headline",
            },
            {"title": "Page", "url": "https://example.org/note", "content": "text"},
            {"title": "Empty", "url": "https://example.org/empty", "raw_content": "  "},
            "skip",
            {"url": "http://localhost/secret", "raw_content": "hidden"},
        ],
        ["paper", "news", "industry"],
    )
    assert [source["kind"] for source in sources] == ["paper", "news", "web", "web"]
    assert sources[0]["citable"] is True
    assert sources[0]["provider"] == "tavily"
    assert sources[3]["citable"] is False
    richer, _warnings = map_sources(
        [
            {"url": "https://example.org/note"},
            {"href": "https://example.org/note", "body": "A usable snippet.", "title": "Note"},
        ],
        ["web"],
    )
    assert richer[0]["citable"] is True
    assert richer[0]["title"] == "Note"
    assert any("行业报告" in warning for warning in warnings)
    assert all("论文" not in warning and "新闻" not in warning for warning in warnings)


def test_missing_tavily_key_fails_before_research() -> None:
    settings = Settings(
        topic_search_mode="gptr",
        topic_tavily_api_key=SecretStr(""),
        openai_model="qwen",
        openai_base_url="http://llm.local/v1",
        topic_embedding_base_url="http://embed.local/v1",
        topic_embedding_model="text-embedding-3-small",
    )
    with (
        patch("app.services.topic_gptr.get_settings", return_value=settings),
        pytest.raises(TopicSearchConfigError, match="未配置网页检索"),
    ):
        collect_with_gptr("感算一体", "材料角度", ["web"])


def test_researcher_uses_tavily_and_restores_env() -> None:
    os.environ["TAVILY_API_KEY"] = "original-key"
    seen: dict[str, object] = {}

    class FakeResearcher:
        def __init__(self, **kwargs: object) -> None:
            seen["retriever"] = os.environ.get("RETRIEVER")
            seen["tavily"] = os.environ.get("TAVILY_API_KEY")
            seen["fast"] = os.environ.get("FAST_LLM")
            seen["embedding"] = os.environ.get("EMBEDDING")
            seen["query"] = kwargs["query"]
            seen["max_subtopics"] = kwargs["max_subtopics"]

        async def conduct_research(self) -> None:
            return None

        def get_research_sources(self) -> list[dict[str, str]]:
            return [{"title": "A note", "url": "https://example.org/a", "raw_content": "body"}]

    settings = Settings(
        topic_search_mode="gptr",
        topic_tavily_api_key=SecretStr("test-tavily"),
        openai_model="qwen",
        openai_base_url="http://llm.local/v1",
        openai_api_key=SecretStr("chat-key"),
        topic_embedding_base_url="http://embed.local/v1",
        topic_embedding_model="text-embedding-3-small",
    )
    with (
        patch("app.services.topic_gptr.get_settings", return_value=settings),
        patch("gpt_researcher.GPTResearcher", FakeResearcher),
    ):
        sources, warnings = collect_with_gptr("感算一体", "材料角度", ["web"])
    assert os.environ["TAVILY_API_KEY"] == "original-key"
    assert seen["retriever"] == "tavily"
    assert seen["tavily"] == "test-tavily"
    assert seen["fast"] == "openai:qwen"
    assert seen["embedding"] == "openai:text-embedding-3-small"
    assert seen["max_subtopics"] == 2
    assert "感算一体" in str(seen["query"])
    assert sources[0]["kind"] == "web" and sources[0]["citable"] is True
    assert warnings == []


@pytest.mark.parametrize("base_url,model", [("", "embed"), ("http://embed.local/v1", "")])
def test_missing_embedding_skips_deep_web_retrieval(base_url: str, model: str) -> None:
    settings = Settings(
        topic_tavily_api_key=SecretStr("test-tavily"),
        topic_embedding_base_url=base_url,
        topic_embedding_model=model,
    )
    with (
        patch("app.services.topic_gptr.get_settings", return_value=settings),
        patch("app.services.topic_gptr._tavily_sources") as deep_search,
    ):
        sources, warnings = collect_with_gptr("主题", "提示", ["web"])
    deep_search.assert_not_called()
    assert not sources
    assert any("已跳过深度网页检索" in warning for warning in warnings)


def test_papers_do_not_call_tavily_and_missing_key_keeps_papers() -> None:
    settings = Settings(
        topic_tavily_api_key=SecretStr(""),
        openai_model="qwen",
        openai_base_url="http://llm.local/v1",
        topic_embedding_base_url="http://embed.local/v1",
        topic_embedding_model="text-embedding-3-small",
    )
    paper = {
        "title": "Sensor computing",
        "url": "https://doi.org/10.1000/abc",
        "content": "An abstract.",
        "kind": "paper",
        "evidence": "论文摘要",
    }
    with (
        patch("app.services.topic_gptr.get_settings", return_value=settings),
        patch("app.services.topic_sources._crossref_papers", return_value=[paper]),
        patch("app.services.topic_sources._arxiv_papers", return_value=[]),
        patch("gpt_researcher.GPTResearcher") as researcher,
    ):
        papers_only, paper_warnings = collect_with_gptr("sensor computing", "materials", ["paper"])
        mixed, mixed_warnings = collect_with_gptr(
            "sensor computing", "materials", ["paper", "web", "news"]
        )
    researcher.assert_not_called()
    assert papers_only[0]["provider"] == "crossref"
    assert paper_warnings == []
    assert mixed[0]["provider"] == "crossref"
    assert any("未配置网页检索" in warning for warning in mixed_warnings)
    paid = Settings(
        topic_tavily_api_key=SecretStr("test-tavily"),
        openai_model="qwen",
        openai_base_url="http://llm.local/v1",
        topic_embedding_base_url="http://embed.local/v1",
        topic_embedding_model="text-embedding-3-small",
    )
    with (
        patch("app.services.topic_gptr.get_settings", return_value=paid),
        patch("app.services.topic_sources._crossref_papers", return_value=[paper]),
        patch("app.services.topic_sources._arxiv_papers", return_value=[]),
        patch(
            "app.services.topic_gptr._tavily_sources",
            side_effect=RuntimeError("tavily down"),
        ),
    ):
        kept, kept_warnings = collect_with_gptr("sensor computing", "materials", ["paper", "web"])
    assert kept[0]["provider"] == "crossref"
    assert any("网页检索失败" in warning for warning in kept_warnings)


def test_tavily_search_stops_at_report_cap() -> None:
    calls = {"n": 0}

    def search(self: object, max_results: int = 10) -> list[dict[str, str]]:
        calls["n"] += 1
        return []

    from gpt_researcher.retrievers.tavily.tavily_search import TavilySearch

    settings = Settings(topic_tavily_daily_credits=2, topic_tavily_api_key=SecretStr("test-tavily"))
    with (
        patch("app.core.config.get_settings", return_value=settings),
        patch.object(TavilySearch, "search", search),
    ):
        retriever = make_capped_tavily(2)("query")
        assert retriever.search() == []
        assert retriever.search() == []
    assert calls["n"] == 0


def test_embedding_override_and_failure_message() -> None:
    class FakeResearcher:
        def __init__(self, **kwargs: object) -> None:
            self.memory = None

        async def conduct_research(self) -> None:
            return None

        def get_research_sources(self) -> list[object]:
            return []

    settings = Settings(
        topic_tavily_api_key=SecretStr("test-tavily"),
        openai_model="qwen",
        openai_base_url="http://llm.local/v1",
        topic_embedding_base_url="http://embed.local/v1",
        topic_embedding_api_key=SecretStr("embed-key"),
        topic_embedding_model="text-embedding-3-small",
    )
    with (
        patch("app.services.topic_gptr.get_settings", return_value=settings),
        patch("gpt_researcher.GPTResearcher", FakeResearcher),
        patch("gpt_researcher.memory.embeddings.Memory") as memory,
    ):
        sources, _warnings = collect_with_gptr("主题", "提示", ["web"])
    assert sources == []
    assert memory.call_args.args == ("openai", "text-embedding-3-small")
    assert memory.call_args.kwargs["openai_api_base"] == "http://embed.local/v1"
    assert memory.call_args.kwargs["openai_api_key"] == "embed-key"

    class FailingResearcher(FakeResearcher):
        async def conduct_research(self) -> None:
            raise RuntimeError("embedding model not found")

    with (
        patch("app.services.topic_gptr.get_settings", return_value=settings),
        patch("gpt_researcher.GPTResearcher", FailingResearcher),
        patch("gpt_researcher.memory.embeddings.Memory"),
        pytest.raises(TopicSearchConfigError, match="向量模型"),
    ):
        collect_with_gptr("主题", "提示", ["web"])
