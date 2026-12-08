from unittest.mock import Mock

from app.core.config import Settings
from app.schemas.llm import DirectionContext, MemberContext
from app.services.llm_service import LlmService
from app.services.pdf_text import extracted_text
from app.services.sources.base import PaperCandidate


def test_pdf_scalar_normalization_preserves_pairs_and_replaces_only_invalid_units():
    assert extracted_text("α\ud835\ud835A\ude00\0\ud835\udc00") == "α��A��𝐀"
    assert extracted_text("Transformer 𝛼") == "Transformer 𝛼"


def test_standalone_reader_scores_one_person_without_a_lab_or_confirmed_direction():
    client = object.__new__(LlmService)
    client._settings = Settings(
        _env_file=None, single_user_mode=True, desktop_managed=True, llm_provider="ollama"
    )
    candidate = PaperCandidate(
        "arxiv", "example", "Efficient inference", [], "Quantized models", ""
    )
    member = MemberContext(
        member_profile_id=17,
        open_id="local",
        research_direction="推理效率",
        keywords=["quantization"],
    )
    response = {
        "summary_zh": "模型量化实验",
        "score": 89,
        "reason": "研究量化",
        "matched_keywords": ["量化"],
        "method": "量化",
        "contributions": [],
        "limitations": "",
        "keywords": ["量化"],
    }
    client._json_completion = Mock(side_effect=lambda *args, **kwargs: dict(response))
    plain = client.analyze_paper(candidate, [member])
    assert plain.matches[0].member_profile_id == 17 and plain.matches[0].score == 89
    assert "lab_directions" not in client._json_completion.call_args.args[1]
    member.directions = [
        DirectionContext(direction_id=6, version_id=8, version_no=1, name="模型量化")
    ]
    response["directions"] = {"d1": {"score": 88, "reason": "方法相关", "hit_concepts": ["量化"]}}
    hit = client.analyze_paper(candidate, [member]).matches[0].direction_hits[0]
    assert (hit.direction_id, hit.direction_version_id, hit.score) == (6, 8, 88)


def test_mark_all_news_read_respects_search_and_view_filters(monkeypatch):
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from app.api.routes import desktop_delivery

    rows = [
        (
            SimpleNamespace(id=1, title="MiniCPM 5 release", summary="fast local model", url="https://a/1", original_url=None, raw={}),
            SimpleNamespace(name="AI Daily"),
            None,
        ),
        (
            SimpleNamespace(id=2, title="Quantum optics update", summary="photonics", url="https://a/2", original_url=None, raw={}),
            SimpleNamespace(name="Physics Feed"),
            SimpleNamespace(read_at=None, feedback="interested"),
        ),
        (
            SimpleNamespace(id=3, title="MiniCPM already read", summary="old", url="https://a/3", original_url=None, raw={}),
            SimpleNamespace(name="AI Daily"),
            SimpleNamespace(read_at=datetime.now(UTC), feedback=None),
        ),
    ]
    saved: list[str] = []
    monkeypatch.setattr(desktop_delivery, "get_news_topics", lambda _session: [])
    monkeypatch.setattr(desktop_delivery, "visible_news", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(desktop_delivery, "subscribed_news", lambda *_args, **_kwargs: (row for row in rows))
    monkeypatch.setattr(desktop_delivery, "news_identity", lambda item: f"news-{item.id}")
    monkeypatch.setattr(
        desktop_delivery,
        "save_reading_state",
        lambda _session, _kind, identity, **_kw: saved.append(identity),
    )

    session = Mock()
    result = desktop_delivery.mark_all_news_read(Mock(), session, view="unread", q="minicpm")
    assert result == {"marked": 1}
    assert saved == ["news-1"]

    saved.clear()
    interested = desktop_delivery.mark_all_news_read(Mock(), session, view="interested", q="")
    assert interested == {"marked": 1}
    assert saved == ["news-2"]
