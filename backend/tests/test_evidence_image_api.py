import hashlib
import io
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import JSON, BigInteger, Column, Integer, MetaData, Table, create_engine
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.routes import radar as radar_route
from app.api.security import MemberPrincipal, require_member
from app.core.config import Settings
from app.db.models import MemberProfile, MemberRecommendation, Paper
from app.db.models_paper_insights import PaperDocument
from app.db.session import get_db
from app.services.paper_documents import save_document


def _make_table_pdf() -> bytes:
    """Create a 2-page PDF where page 1 has a captioned Table 2 in the upper half."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    stream = DecodedStreamObject()
    stream.set_data(
        (
            "BT /F1 11 Tf "
            "1 0 0 1 72 700 Tm (Table 2: Benchmark BLEU scores) Tj "
            "1 0 0 1 72 680 Tm (Model) Tj "
            "1 0 0 1 260 680 Tm (EN-DE) Tj "
            "1 0 0 1 350 680 Tm (EN-FR) Tj "
            "1 0 0 1 72 660 Tm (Transformer base) Tj "
            "1 0 0 1 260 660 Tm (27.3) Tj "
            "1 0 0 1 350 660 Tm (38.1) Tj "
            "ET"
        ).encode("ascii")
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    engine.dialect.colspecs = {**engine.dialect.colspecs, ARRAY: JSON, JSONB: JSON}
    meta = MetaData()
    for model in (MemberProfile, MemberRecommendation, Paper, PaperDocument):
        table = model.__table__.to_metadata(meta)
        for col in table.columns:
            if isinstance(col.type, (ARRAY, JSONB)):
                col.type = JSON()
            elif isinstance(col.type, BigInteger):
                col.type = Integer()
    for name in ("member_digest_runs", "job_runs", "paper_reviews"):
        Table(name, meta, Column("id", Integer, primary_key=True))
    Table("feishu_chats", meta, Column("chat_id", Integer, primary_key=True))
    meta.create_all(engine)

    settings = Settings(paper_review_dir=str(tmp_path), single_user_mode=True)
    monkeypatch.setattr(radar_route, "get_settings", lambda: settings)

    with Session(engine, autoflush=False) as session:
        session.add_all(
            [MemberProfile(id=1, open_id="reader"), MemberProfile(id=2, open_id="other")]
        )
        for paper_id in (1, 2, 3):
            session.add(
                Paper(
                    id=paper_id,
                    external_id=f"1706.0376{paper_id}",
                    title=f"Paper {paper_id}",
                    abstract="Abstract",
                    url=f"https://arxiv.org/abs/1706.0376{paper_id}",
                    published_at=datetime.now(UTC),
                )
            )
        pdf_bytes = _make_table_pdf()
        storage_key = save_document(pdf_bytes, 1, settings, "pdf")
        doc = PaperDocument(
            id="0095e32e-1005-4d6c-85eb-091fd54fc902",
            paper_id=1,
            content_hash=hashlib.sha256(pdf_bytes).hexdigest(),
            source_url="https://arxiv.org/pdf/1706.03761",
            mime="application/pdf",
            storage_key=storage_key,
            segments=[],
            links=[],
            coverage={"pages": 2, "personal_public_pdf": True},
        )
        session.add(doc)
        rec = MemberRecommendation(
            id=100,
            member_profile_id=1,
            paper_id=1,
            chat_id="personal:reader",
            channel="digest",
            status="pushed",
            score=92.0,
            reason="Match",
            rank=1,
            combined_evidence={
                "decision_snapshot": {
                    "document_id": "0095e32e-1005-4d6c-85eb-091fd54fc902",
                    "decision": {"tier": "must_read"},
                }
            },
        )
        other_rec = MemberRecommendation(
            id=101,
            member_profile_id=2,
            paper_id=1,
            chat_id="personal:other",
            channel="digest",
            status="pushed",
            score=92.0,
            reason="Match",
            rank=1,
            combined_evidence={
                "decision_snapshot": {"document_id": "0095e32e-1005-4d6c-85eb-091fd54fc902"}
            },
        )
        unpushed = MemberRecommendation(
            id=102,
            member_profile_id=1,
            paper_id=2,
            chat_id="personal:reader",
            channel="digest",
            status="selected",
            score=92.0,
            reason="Match",
            rank=1,
            combined_evidence={
                "decision_snapshot": {"document_id": "0095e32e-1005-4d6c-85eb-091fd54fc902"}
            },
        )
        bad_doc = MemberRecommendation(
            id=103,
            member_profile_id=1,
            paper_id=3,
            chat_id="personal:reader",
            channel="digest",
            status="pushed",
            score=92.0,
            reason="Match",
            rank=2,
            combined_evidence={"decision_snapshot": {"document_id": "not-a-valid-uuid"}},
        )
        session.add_all([rec, other_rec, unpushed, bad_doc])
        session.commit()

        app = FastAPI()
        app.include_router(radar_route.router)
        app.dependency_overrides[get_db] = lambda: session
        app.dependency_overrides[require_member] = lambda: MemberPrincipal(
            account_id=1, open_id="reader", username="reader"
        )
        yield TestClient(app)
    engine.dispose()


def test_evidence_image_crops_table_and_falls_back_to_page(env):
    cropped = env.get(
        "/api/member/radar/readings/100/evidence-image",
        params={"page": 1, "locator": "Table 2", "view": "crop"},
    )
    assert cropped.status_code == 200
    assert cropped.headers["content-type"] == "image/png"
    assert cropped.headers["x-evidence-view"] == "crop"
    crop_img = Image.open(io.BytesIO(cropped.content))

    full = env.get(
        "/api/member/radar/readings/100/evidence-image",
        params={"page": 1, "locator": "Table 2", "view": "page"},
    )
    assert full.status_code == 200
    assert full.headers["x-evidence-view"] == "page"
    full_img = Image.open(io.BytesIO(full.content))
    # Table crop is much shorter relative to width than the full portrait letter page.
    assert crop_img.height / crop_img.width < full_img.height / full_img.width

    fallback = env.get(
        "/api/member/radar/readings/100/evidence-image",
        params={"page": 2, "locator": "Table 99", "view": "crop"},
    )
    assert fallback.status_code == 200
    assert fallback.headers["x-evidence-view"] == "page"


def test_evidence_image_enforces_bounds_and_ownership(env):
    url = "/api/member/radar/readings"
    assert env.get(f"{url}/100/evidence-image", params={"page": 9}).status_code == 404
    assert env.get(f"{url}/101/evidence-image", params={"page": 1}).status_code == 404
    assert env.get(f"{url}/102/evidence-image", params={"page": 1}).status_code == 404
    assert env.get(f"{url}/103/evidence-image", params={"page": 1}).status_code == 404
    # PDF asset endpoint also resolves the UUID document_id cleanly.
    pdf_resp = env.get(f"{url}/100/pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"] == "application/pdf"
    assert env.get(f"{url}/103/pdf").status_code == 404
