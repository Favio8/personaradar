"""Unit tests for the academic P0 pipeline (parsers, ranking, KB helpers)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.db.models import MemberAccount
from app.schemas.topics import (
    AcademicConfig,
    KbDraft,
    KbEntryDraft,
    TopicCreate,
    TopicReportBody,
    TopicSection,
)
from app.services.academic_import import AcademicImportError, parse_academic_file
from app.services.academic_pipeline import (
    AcademicPipelineError,
    coverage,
    merge_and_rank,
    retrieve_entries,
    sanitize_kb_entries,
    validate_survey_citations,
)
from tests.test_admin_member_accounts import run_request as run_admin_request
from tests.test_member_auth import FakeSession, make_account
from tests.test_member_auth import run_request as run_member_request
from tests.test_member_portal import CSRF, member_cookies

RIS = """TY  - JOUR
TI  - Event-based Motion Estimation for High-Speed Rotors
AU  - Zhang, San
AU  - Li, Si
PY  - 2025
JO  - IEEE Transactions on Robotics
DO  - 10.1234/ris-demo
AB  - We estimate rotor motion from event cameras.
KW  - event camera
KW  - motion estimation
ER  -
"""

BIB = """@article{demo2024,
  title = {Event Camera 3D Reconstruction: A Survey},
  author = {Wang, Wu and Zhao, Liu},
  year = {2024},
  journal = {Pattern Recognition},
  doi = {10.1234/bib-demo},
  abstract = {A survey of event-based 3D reconstruction.},
  keywords = {event camera, 3D reconstruction}
}
"""

CSV = """题名,作者,年份,期刊,DOI,摘要,关键词
事件相机运动估计,张三;李四,2025,机器人学报,10.1234/csv-demo,利用事件相机估计高速运动。,事件相机;运动估计
"""


def test_parse_ris() -> None:
    fmt, items, errors = parse_academic_file("cnki_export.ris", RIS.encode("utf-8"))
    assert fmt == "ris"
    assert not errors
    assert len(items) == 1
    item = items[0]
    assert item["title"].startswith("Event-based Motion")
    assert item["authors"] == ["Zhang, San", "Li, Si"]
    assert item["year"] == 2025
    assert item["doi"] == "10.1234/ris-demo"
    assert item["source"] == "manual"  # Filename is not verified provenance.


def test_parse_bibtex_and_dedupe() -> None:
    text = BIB + BIB
    fmt, items, _ = parse_academic_file("library.bib", text.encode("utf-8"))
    assert fmt == "bibtex"
    assert len(items) == 1
    assert items[0]["source"] == "manual"
    assert items[0]["venue"] == "Pattern Recognition"


def test_parse_csv_with_chinese_headers() -> None:
    fmt, items, _ = parse_academic_file("records.csv", CSV.encode("utf-8"))
    assert fmt == "csv"
    assert len(items) == 1
    assert items[0]["authors"] == ["张三", "李四"]
    assert items[0]["keywords"] == ["事件相机", "运动估计"]


def test_parse_rejects_empty_or_bad_content() -> None:
    with pytest.raises(AcademicImportError):
        parse_academic_file("empty.ris", b"")
    with pytest.raises(AcademicImportError):
        parse_academic_file("bad.csv", b"no title column\nvalue\n")


def test_merge_rank_and_coverage() -> None:
    imported = [
        {
            "title": "Event Camera Motion Estimation",
            "year": 2025,
            "doi": "10.1/a",
            "abstract": "event camera motion estimation " * 20,
            "authors": ["A"],
            "venue": "Journal",
            "source": "cnki_export",
        }
    ]
    crossref = [
        {
            "title": "Event Camera Motion Estimation",
            "year": 2025,
            "doi": "10.1/a",
            "abstract": "duplicate",
            "source": "crossref",
            "provider": "open_metadata",
        },
        {
            "title": "Unrelated Paper",
            "year": 2020,
            "doi": "10.1/b",
            "abstract": "other",
            "source": "crossref",
            "provider": "open_metadata",
        },
    ]
    config = AcademicConfig(keywords_en=["event camera"], max_documents=5)
    documents = merge_and_rank(imported, crossref, topic="event camera", config=config)
    assert len(documents) == 2
    assert documents[0]["title"] == "Event Camera Motion Estimation"
    result = coverage(documents, config)
    assert result["total"] == 2
    assert result["imported"] == 1


def test_validate_survey_and_kb_citations() -> None:
    sources = [{"id": 1}, {"id": 2}]
    body = TopicReportBody(
        summary="summary",
        sections=[TopicSection(title="Definition", content="content", source_ids=[1, 99])],
    )
    with pytest.raises(AcademicPipelineError):
        validate_survey_citations(body, sources)
    body.sections[0].source_ids = [1]
    validate_survey_citations(body, sources)

    invalid = TopicReportBody(
        summary="summary",
        sections=[TopicSection(title="Definition", content="content", source_ids=[99])],
    )
    with pytest.raises(AcademicPipelineError):
        validate_survey_citations(invalid, sources)

    draft = KbDraft(
        entries=[
            KbEntryDraft(
                category="concept",
                question="What is it?",
                short_answer="A concept.",
                answer="A longer answer.",
                source_ids=[1],
                confidence="high",
            ),
            KbEntryDraft(
                category="concept",
                question="Bad citation?",
                short_answer="No.",
                answer="No.",
                source_ids=[99],
                confidence="low",
            ),
        ]
    )
    entries = sanitize_kb_entries(draft, sources)
    assert len(entries) == 1
    assert entries[0]["citations"] == [1]


def test_retrieve_entries_prefers_matching_question() -> None:
    entries = [
        {
            "id": "a",
            "question": "常用数据集有哪些？",
            "short_answer": "数据集A",
            "answer_md": "",
            "category": "data",
            "confidence": "high",
        },
        {
            "id": "b",
            "question": "方法路线有哪些？",
            "short_answer": "方法B",
            "answer_md": "",
            "category": "method",
            "confidence": "medium",
        },
    ]
    result = retrieve_entries(entries, "有哪些数据集？", limit=2)
    assert result[0]["id"] == "a"


def test_topic_create_academic_validation() -> None:
    payload = TopicCreate(
        topic="事件相机",
        instructions="写综述",
        mode="academic",
        academic=AcademicConfig(keywords_zh=["事件相机"]),
    )
    assert payload.source_types == ["academic"]
    with pytest.raises(ValidationError):
        TopicCreate(topic="事件相机", instructions="写综述", mode="academic")
    with pytest.raises(ValidationError):
        TopicCreate(
            topic="事件相机",
            instructions="写综述",
            mode="academic",
            academic=AcademicConfig(),
        )


def test_academic_create_requires_admin() -> None:
    session = FakeSession(get_map={(MemberAccount, 1): make_account()})
    response = run_member_request(
        session,
        "POST",
        "/api/member/topics",
        json_body={
            "topic": "事件相机",
            "instructions": "写综述",
            "mode": "academic",
            "academic": {"keywords_zh": ["事件相机"]},
        },
        headers=CSRF,
        cookies=member_cookies(),
    )
    assert response.status_code == 403


def test_hybrid_mode_requires_enabled_feature() -> None:
    response = run_admin_request(
        FakeSession(),
        "POST",
        "/api/admin/topics",
        json_body={
            "topic": "事件相机",
            "instructions": "写综述",
            "mode": "hybrid",
            "academic": {"keywords_zh": ["事件相机"]},
        },
    )
    assert response.status_code == 403
