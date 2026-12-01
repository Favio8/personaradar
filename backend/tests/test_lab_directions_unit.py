"""Unit tests for lab-direction normalization, dedupe and ingestion helpers."""

from __future__ import annotations

import io

import pytest
from pydantic import ValidationError
from pypdf import PdfWriter

from app.db.models import MemberAccount
from app.db.models_lab_directions import LabDirection, LabDirectionMaterial
from app.schemas.lab_directions import LabMaterialAiResult, LabMaterialCreate
from app.services.lab_directions import normalize_name, serialize_direction
from app.services.lab_ingestion import parse_html, parse_pdf, pick_pdf_title
from app.services.lab_materials import (
    arxiv_id_from_url,
    best_dedupe_key,
    clean_filename,
    doi_from_url,
    doi_key,
    infer_kind_from_filename,
    infer_kind_from_html,
    infer_kind_from_pdf_text,
    infer_kind_from_url,
    infer_kind_from_values,
    manual_key,
    normalize_arxiv,
    normalize_doi,
    normalize_url,
    serialize_material,
    url_key,
)


def test_normalize_name_collapses_punctuation_and_width() -> None:
    assert normalize_name(" 具身 智能！！ ") == "具身智能"
    assert normalize_name("AI　for   Science") == "aiforscience"
    assert normalize_name("A.I. / Robotics") == "airobotics"


def test_normalize_doi_strips_common_prefixes() -> None:
    expected = "10.1000/xyz"
    for value in (
        "10.1000/XYZ",
        "https://doi.org/10.1000/xyz",
        "http://dx.doi.org/10.1000/XYZ",
        "doi:10.1000/xyz",
    ):
        assert normalize_doi(value) == expected


def test_normalize_arxiv_removes_version() -> None:
    assert normalize_arxiv("arXiv:2401.12345v3") == "2401.12345"
    assert normalize_arxiv(" 2401.12345V2 ") == "2401.12345"


def test_normalize_url_drops_tracking_and_sorts_query() -> None:
    assert (
        normalize_url("https://Example.com/a/?utm_source=x&b=2&a=1#frag")
        == "https://example.com/a?a=1&b=2"
    )


def test_dedupe_key_priority() -> None:
    key = best_dedupe_key(
        doi="10.1000/XYZ",
        arxiv_id="2401.00001v2",
        paper_id=9,
        url="https://example.com/a",
        title="Title",
        authors=["Alice"],
    )
    assert key == "doi:10.1000/xyz"
    assert best_dedupe_key(arxiv_id="2401.00001v1") == "arxiv:2401.00001"
    assert best_dedupe_key(paper_id=9) == "paper:9"
    assert best_dedupe_key(url="https://example.com/a?utm_source=x") == "url:https://example.com/a"


def test_manual_key_is_stable_and_author_sensitive() -> None:
    first = manual_key("Some  Title", 2024, "Alice")
    assert first == manual_key("some title", 2024, "alice")
    assert first != manual_key("some title", 2024, "Bob")


def test_url_key_hashes_overlong_urls() -> None:
    key = url_key("https://example.com/" + "a" * 400)
    assert key is not None
    assert key.startswith("url:sha1:")


def test_material_create_requires_source_specific_fields() -> None:
    with pytest.raises(ValidationError):
        LabMaterialCreate(source_kind="manual")
    with pytest.raises(ValidationError):
        LabMaterialCreate(source_kind="url")
    with pytest.raises(ValidationError):
        LabMaterialCreate(source_kind="library", paper_ids=[])


def test_material_tags_are_trimmed_and_deduplicated() -> None:
    payload = LabMaterialCreate(
        source_kind="manual",
        title="T",
        tags=[" a ", "a", "b", "c", "d", "e", "f"],
    )
    assert payload.tags == ["a", "b", "c", "d", "e"]


def test_ai_result_requires_three_tags_and_short_summary() -> None:
    result = LabMaterialAiResult(summary_zh="一句话摘要", tags=["a", "b", "c"])
    assert result.tags == ["a", "b", "c"]
    with pytest.raises(ValidationError):
        LabMaterialAiResult(summary_zh="摘要", tags=["a", "b"])
    with pytest.raises(ValidationError):
        LabMaterialAiResult(summary_zh="长" * 121, tags=["a", "b", "c"])


def test_ai_result_normalizes_kind() -> None:
    assert (
        LabMaterialAiResult(summary_zh="摘要", tags=["a", "b", "c"], kind="news").kind
        == "news"
    )
    assert (
        LabMaterialAiResult(summary_zh="摘要", tags=["a", "b", "c"], kind="unknown").kind
        is None
    )


def test_infer_kind_from_url_rules() -> None:
    assert infer_kind_from_url("https://arxiv.org/abs/2401.00001") == "paper"
    assert infer_kind_from_url("https://openai.com/news/research") == "news"
    assert infer_kind_from_url("https://medium.com/@alice/post") == "blog"
    assert infer_kind_from_url("https://www.mckinsey.com/reports/ai") == "report"
    assert infer_kind_from_url("https://example.com/about") == "other"
    assert infer_kind_from_url("https://alice.github.io/post") == "blog"


def test_infer_kind_from_html_meta() -> None:
    assert infer_kind_from_html({"og:type": "NewsArticle"}, "", "") == "news"
    assert infer_kind_from_html({"og:type": "BlogPosting"}, "", "") == "blog"
    assert infer_kind_from_html({"og:type": "Report"}, "", "") == "report"
    assert infer_kind_from_html({"citation_doi": "10.1000/x"}, "", "") == "paper"
    assert infer_kind_from_html({}, "https://medium.com/@alice/post", "") == "blog"
    assert infer_kind_from_html({}, "https://example.com", "行业报告：具身智能") == "report"
    parsed = parse_html(
        '<script type="application/ld+json">{"@type":"BlogPosting"}</script>'
    )
    assert parsed["meta"]["schema:type"] == "BlogPosting"
    assert infer_kind_from_html(parsed["meta"], "", "") == "blog"


def test_infer_kind_from_pdf_and_filename() -> None:
    assert (
        infer_kind_from_pdf_text("White paper on embodied AI", doi=None, arxiv_id=None)
        == "report"
    )
    assert infer_kind_from_pdf_text("A paper", doi="10.1000/x", arxiv_id=None) == "paper"
    assert infer_kind_from_pdf_text("ordinary content", doi=None, arxiv_id=None) == "paper"
    assert infer_kind_from_filename("industry-report.pdf") == "report"
    assert infer_kind_from_filename("paper.pdf") == "paper"


def test_infer_kind_from_values() -> None:
    assert infer_kind_from_values("", "https://medium.com/@a/post", None, None, None) == "blog"
    assert infer_kind_from_values("行业报告", None, None, None, None) == "report"
    assert infer_kind_from_values("Any title", None, "10.1000/x", None, None) == "paper"
    assert infer_kind_from_values("Any title", None, None, None, "Journal of AI") == "paper"
    assert infer_kind_from_values("Any title", None, None, None, None) == "other"


def test_parse_html_extracts_og_metadata() -> None:
    html = """
    <html><head>
      <meta property="og:title" content="Embodied AI Review">
      <meta property="og:description" content="A survey of embodied agents.">
      <meta name="author" content="Alice">
      <meta property="article:published_time" content="2024-05-01T10:00:00Z">
      <title>fallback</title>
    </head></html>
    """
    parsed = parse_html(html)
    assert parsed["title"] == "Embodied AI Review"
    assert parsed["description"] == "A survey of embodied agents."
    assert parsed["author"] == "Alice"
    assert parsed["year"] == 2024
    assert parsed["doi"] is None


def test_parse_html_prefers_citation_metadata() -> None:
    html = """
    <html><head>
      <meta name="citation_title" content="A Cited Paper">
      <meta name="citation_author" content="Bob">
      <meta name="citation_publication_date" content="2023/06/01">
      <meta name="citation_doi" content="https://doi.org/10.1000/CITED">
      <meta property="og:title" content="Fallback OG title">
    </head></html>
    """
    parsed = parse_html(html)
    assert parsed["title"] == "Fallback OG title"
    assert parsed["author"] == "Bob"
    assert parsed["year"] == 2023
    assert parsed["doi"] == "10.1000/cited"


def test_parse_pdf_rejects_non_pdf_and_blank_pages() -> None:
    with pytest.raises(ValueError):
        parse_pdf(b"not a pdf")
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    with pytest.raises(ValueError, match="扫描件"):
        parse_pdf(buffer.getvalue())


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://arxiv.org/abs/1706.03762", "1706.03762"),
        ("https://arxiv.org/abs/1706.03762v7", "1706.03762"),
        ("https://arxiv.org/pdf/1706.03762.pdf", "1706.03762"),
        ("https://arxiv.org/pdf/cs/0112017", "cs/0112017"),
        ("https://www.arxiv.org/abs/2005.14165?context=cs", "2005.14165"),
        ("https://example.com/blog/1706.03762", None),
        ("", None),
        (None, None),
    ],
)
def test_arxiv_id_from_url(url: str | None, expected: str | None) -> None:
    assert arxiv_id_from_url(url) == expected


def test_doi_from_url_reads_only_real_doi_links() -> None:
    assert doi_from_url("https://doi.org/10.1000/XYZ") == "10.1000/xyz"
    assert doi_from_url("https://dx.doi.org/10.1000/abc?x=1") == "10.1000/abc"
    assert doi_from_url("https://example.com/posts/1") is None


def test_pick_pdf_title_skips_arxiv_attribution_banner() -> None:
    text = (
        "Provided proper attribution is provided, Google hereby grants permission.\n"
        "arXiv:1706.03762v7 [cs.CL] 24 Jul 2023\n"
        "Attention Is All You Need\n"
        "Ashish Vaswani"
    )
    assert pick_pdf_title(text) == "Attention Is All You Need"


def test_pick_pdf_title_falls_back_when_nothing_looks_like_a_title() -> None:
    assert pick_pdf_title("Short") == "Short"
    assert pick_pdf_title("") == ""


def test_clean_filename_removes_paths_and_control_characters() -> None:
    assert clean_filename("../../etc/passwd") == "passwd"
    assert clean_filename("论文\x00.pdf") == "论文.pdf"
    assert clean_filename("") is None


def test_doi_key_bounds_length() -> None:
    key = doi_key("10.1000/" + "x" * 400)
    assert key is not None
    assert key.startswith("doi:sha1:")


def test_serialize_direction_owner_uses_resolved_feishu_name() -> None:
    direction = LabDirection(id=1, name="具身智能", status="active", owner_account_id=7)
    owner = MemberAccount(id=7, username="20230001", open_id="ou_a", display_name=None)
    payload = serialize_direction(direction, names={"ou_a": "组员甲"}, owner=owner)
    assert payload["owner"] == {
        "account_id": 7,
        "username": "20230001",
        "display_name": "组员甲",
    }


def test_serialize_direction_owner_without_any_name_falls_back_to_student_id() -> None:
    direction = LabDirection(id=1, name="具身智能", status="active", owner_account_id=7)
    owner = MemberAccount(id=7, username="20230001", open_id="ou_a", display_name=None)
    payload = serialize_direction(direction, names={}, owner=owner)
    assert payload["owner"] == {
        "account_id": 7,
        "username": "20230001",
        "display_name": "20230001",
    }


def test_serialize_direction_keeps_admin_display_name_as_owner_label() -> None:
    direction = LabDirection(id=1, name="具身智能", status="active", owner_account_id=7)
    owner = MemberAccount(id=7, username="20230001", open_id="ou_a", display_name="管理员命名")
    payload = serialize_direction(direction, names={"ou_a": "管理员命名"}, owner=owner)
    assert payload["owner"] is not None
    assert payload["owner"]["display_name"] == "管理员命名"


def test_serialize_material_contributor_uses_resolved_name() -> None:
    material = LabDirectionMaterial(
        id=11, direction_id=1, kind="paper", source_kind="pdf_upload"
    )
    contributor = MemberAccount(id=8, username="20230002", open_id="ou_b", display_name=None)
    payload = serialize_material(material, contributor=contributor, names={"ou_b": "组员乙"})
    assert payload["contributor"] is not None
    assert payload["contributor"]["display_name"] == "组员乙"


def test_serialize_material_without_names_keeps_student_id_fallback() -> None:
    material = LabDirectionMaterial(
        id=11, direction_id=1, kind="paper", source_kind="pdf_upload"
    )
    contributor = MemberAccount(id=8, username="20230002", open_id="ou_b", display_name=None)
    payload = serialize_material(material, contributor=contributor)
    assert payload["contributor"] is not None
    assert payload["contributor"]["display_name"] == "20230002"
