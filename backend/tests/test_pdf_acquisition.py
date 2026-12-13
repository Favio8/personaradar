from __future__ import annotations

import io
import time
from datetime import UTC, datetime

import httpx
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.core.config import Settings
from app.db.models import Paper
from app.services import paper_documents


def _make_pdf(title: str) -> bytes:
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
    escaped = title.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream.set_data(f"BT /F1 12 Tf 1 0 0 1 72 720 Tm ({escaped}) Tj ET".encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_fetch_fulltext_discovers_pdf_from_doi_landing_page_and_fallback_href(monkeypatch) -> None:
    title = "Comparative performance and safety of three large language models"
    pdf_bytes = _make_pdf(title)
    landing_html = (
        b"<html><head>"
        b'<meta name="citation_pdf_url" '
        b'content="https://link.springer.com/content/pdf/10.1186/s12887-026-07949-2.pdf"/>'
        b"</head><body>"
        b'<a href="/content/pdf/10.1186/s12887-026-07949-2_reference.pdf">Download PDF</a>'
        b"</body></html>"
    )

    calls: list[str] = []

    def fake_fetch(url: str, settings: Settings, deadline: float) -> tuple[bytes, str, str]:
        calls.append(url)
        if url == "https://doi.org/10.1186/s12887-026-07949-2":
            return (
                landing_html,
                "text/html; charset=utf-8",
                "https://link.springer.com/article/10.1186/s12887-026-07949-2",
            )
        if url == "https://link.springer.com/content/pdf/10.1186/s12887-026-07949-2.pdf":
            req = httpx.Request("GET", url)
            resp = httpx.Response(404, request=req)
            raise httpx.HTTPStatusError("404", request=req, response=resp)
        if url == "https://link.springer.com/content/pdf/10.1186/s12887-026-07949-2_reference.pdf":
            return pdf_bytes, "application/pdf", url
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(paper_documents, "fetch_bytes", fake_fetch)
    paper = Paper(
        source="crossref",
        external_id="10.1186/s12887-026-07949-2",
        doi="10.1186/s12887-026-07949-2",
        title=title,
        abstract="Abstract",
        url="https://doi.org/10.1186/s12887-026-07949-2",
        pdf_url="",
        published_at=datetime.now(UTC),
    )
    settings = Settings(_env_file=None, paper_review_vision_enabled=True)
    doc = paper_documents.fetch_fulltext(paper, settings, time.monotonic() + 20, pdf_only=True)
    assert doc.mime == "application/pdf"
    assert doc.url.endswith("_reference.pdf")
    assert len(calls) == 3


def test_fetch_fulltext_discovers_citation_pdf_url_from_researchsquare(monkeypatch) -> None:
    title = "Remember What Matters Utility Aware Adaptive Memory Management"
    pdf_bytes = _make_pdf(title)
    landing_html = (
        b'<html><head><meta name="citation_pdf_url" '
        b'content="https://www.researchsquare.com/article/rs-11870850/latest.pdf"/></head></html>'
    )

    def fake_fetch(url: str, settings: Settings, deadline: float) -> tuple[bytes, str, str]:
        if url == "https://doi.org/10.21203/rs.3.rs-11870850/v1":
            return (
                landing_html,
                "text/html; charset=utf-8",
                "https://www.researchsquare.com/article/rs-11870850/v1",
            )
        if url == "https://www.researchsquare.com/article/rs-11870850/latest.pdf":
            return pdf_bytes, "application/pdf", url
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(paper_documents, "fetch_bytes", fake_fetch)
    paper = Paper(
        source="crossref",
        external_id="10.21203/rs.3.rs-11870850/v1",
        doi="10.21203/rs.3.rs-11870850/v1",
        title=title,
        abstract="Abstract",
        url="https://doi.org/10.21203/rs.3.rs-11870850/v1",
        pdf_url="",
        published_at=datetime.now(UTC),
    )
    settings = Settings(_env_file=None, paper_review_vision_enabled=True)
    doc = paper_documents.fetch_fulltext(paper, settings, time.monotonic() + 20, pdf_only=True)
    assert doc.mime == "application/pdf"
    assert doc.url == "https://www.researchsquare.com/article/rs-11870850/latest.pdf"


def test_fetch_fulltext_falls_back_to_oa_resolver_when_landing_blocked(monkeypatch) -> None:
    title = "Open Access Fallback Paper on Memory Augmented Agents"
    pdf_bytes = _make_pdf(title)

    def fake_fetch(url: str, settings: Settings, deadline: float) -> tuple[bytes, str, str]:
        if url == "https://doi.org/10.1234/oa-test":
            raise paper_documents.FulltextUnavailable("access_restricted", "全文访问受限")
        if url.startswith("https://api.openalex.org/works/"):
            return (
                b'{"best_oa_location":{"pdf_url":"https://repo.example.org/oa-test.pdf"}}',
                "application/json",
                url,
            )
        if url == "https://repo.example.org/oa-test.pdf":
            return pdf_bytes, "application/pdf", url
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(paper_documents, "fetch_bytes", fake_fetch)
    paper = Paper(
        source="crossref",
        external_id="10.1234/oa-test",
        doi="10.1234/oa-test",
        title=title,
        abstract="Abstract",
        url="https://doi.org/10.1234/oa-test",
        pdf_url="",
        published_at=datetime.now(UTC),
    )
    settings = Settings(_env_file=None, paper_review_vision_enabled=True)
    doc = paper_documents.fetch_fulltext(paper, settings, time.monotonic() + 20, pdf_only=True)
    assert doc.mime == "application/pdf"
    assert doc.url == "https://repo.example.org/oa-test.pdf"


def test_fetch_fulltext_reports_closed_access_instead_of_stale_pubmed_203(monkeypatch) -> None:
    seen_urls: list[str] = []

    def fake_fetch(url: str, settings: Settings, deadline: float) -> tuple[bytes, str, str]:
        seen_urls.append(url)
        if url == "https://pubmed.ncbi.nlm.nih.gov/43126393/":
            raise paper_documents.FulltextUnavailable(
                "access_restricted", "来源页面触发人机校验或访问受限，无法自动获取公开 PDF"
            )
        if url == "https://doi.org/10.1016/j.jbi.2026.105132":
            return (
                b"<html><head><title>Redirecting</title></head><body>Elsevier</body></html>",
                "text/html; charset=utf-8",
                "https://linkinghub.elsevier.com/retrieve/pii/S1532046426001565",
            )
        if url.startswith("https://api.openalex.org/works/"):
            return (
                b'{"open_access":{"is_oa":false,"oa_status":"closed"},"best_oa_location":null}',
                "application/json",
                url,
            )
        if url.startswith("https://api.unpaywall.org/v2/"):
            assert "example.com" not in url
            return (
                b'{"is_oa":false,"best_oa_location":null,"oa_locations":[]}',
                "application/json",
                url,
            )
        if url.startswith("https://api.crossref.org/works/"):
            return (
                b'{"message":{"link":[{"URL":"https://api.elsevier.com/x","content-type":"text/xml"}]}}',
                "application/json",
                url,
            )
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr(paper_documents, "fetch_bytes", fake_fetch)
    paper = Paper(
        source="pubmed",
        external_id="43126393",
        doi="10.1016/j.jbi.2026.105132",
        title="The Personalized Patient Large Language Model (PLLM)",
        abstract="Abstract",
        url="https://pubmed.ncbi.nlm.nih.gov/43126393/",
        pdf_url="",
        published_at=datetime.now(UTC),
    )
    settings = Settings(_env_file=None, paper_review_vision_enabled=True)
    import pytest

    with pytest.raises(paper_documents.FulltextUnavailable) as exc_info:
        paper_documents.fetch_fulltext(paper, settings, time.monotonic() + 20, pdf_only=True)
    assert exc_info.value.code == "closed_access"
    assert "闭源" in str(exc_info.value) or "订阅" in str(exc_info.value)
    assert "全文响应尚未完整可用" not in str(exc_info.value)


def test_fetch_bytes_classifies_203_challenge_and_206_clearly(monkeypatch) -> None:
    import pytest

    monkeypatch.setattr(paper_documents, "assert_public_http_url", lambda url, **_kw: url)
    monkeypatch.setattr(paper_documents, "assert_public_peer", lambda resp, **_kw: None)

    def make_client(status: int, headers: dict[str, str], body: bytes):
        class FakeClient:
            def __init__(self, **kwargs: object) -> None:
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc: object) -> None:
                pass

            def stream(self, method: str, url: str, **_kwargs: object):
                req = httpx.Request(method, url)
                resp = httpx.Response(status, headers=headers, content=body, request=req)

                class _Ctx:
                    def __enter__(self_inner):
                        return resp

                    def __exit__(self_inner, *exc: object) -> None:
                        pass

                return _Ctx()

        return FakeClient

    settings = Settings(_env_file=None)
    monkeypatch.setattr(
        paper_documents.httpx,
        "Client",
        make_client(203, {"content-type": "text/html"}, b"<html><title>pubmed</title></html>"),
    )
    with pytest.raises(paper_documents.FulltextUnavailable) as exc_203:
        paper_documents.fetch_bytes("https://pubmed.ncbi.nlm.nih.gov/43126393/", settings, time.monotonic() + 10)
    assert exc_203.value.code == "access_restricted"
    assert "203" in str(exc_203.value) or "校验" in str(exc_203.value)

    monkeypatch.setattr(
        paper_documents.httpx,
        "Client",
        make_client(206, {"content-type": "application/pdf"}, b"%PDF-1.4"),
    )
    with pytest.raises(paper_documents.FulltextUnavailable) as exc_206:
        paper_documents.fetch_bytes("https://publisher.example.org/paper.pdf", settings, time.monotonic() + 10)
    assert exc_206.value.code == "unexpected_status"
    assert "206" in str(exc_206.value)


def test_fetch_bytes_attaches_openalex_auth_only_on_openalex_host_and_strips_on_redirect(
    monkeypatch,
) -> None:
    monkeypatch.setattr(paper_documents, "assert_public_http_url", lambda url, **_kw: url)
    monkeypatch.setattr(paper_documents, "assert_public_peer", lambda resp, **_kw: None)
    recorded: list[tuple[str, dict[str, str]]] = []

    class RedirectClient:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc: object) -> None:
            pass

        def stream(self, method: str, url: str, headers=None, **_kwargs: object):
            recorded.append((url, dict(headers or {})))
            req = httpx.Request(method, url)
            if url.startswith("https://api.openalex.org/"):
                resp = httpx.Response(
                    302,
                    headers={"location": "https://cdn.other-host.org/work.json"},
                    request=req,
                )
            else:
                resp = httpx.Response(
                    200,
                    headers={"content-type": "application/json"},
                    content=b'{"ok":true}',
                    request=req,
                )

            class _Ctx:
                def __enter__(self_inner):
                    return resp

                def __exit__(self_inner, *exc: object) -> None:
                    pass

            return _Ctx()

    monkeypatch.setattr(paper_documents.httpx, "Client", RedirectClient)
    settings = Settings(
        _env_file=None,
        openalex_api_key="oa-secret-token",
        crossref_mailto="scholar@uni.edu",
    )
    body, _, final_url = paper_documents.fetch_bytes(
        "https://api.openalex.org/works/https://doi.org/10.1000/test",
        settings,
        time.monotonic() + 10,
    )
    assert body == b'{"ok":true}'
    assert final_url == "https://cdn.other-host.org/work.json"
    assert len(recorded) == 2
    assert recorded[0][1]["Authorization"] == "Bearer oa-secret-token"
    assert "mailto:scholar@uni.edu" in recorded[0][1]["User-Agent"]
    # Cross-origin redirect MUST NOT carry Authorization header!
    assert "Authorization" not in recorded[1][1]


def test_render_page_png_rejects_degenerate_crop_and_scales_small_crop_natively() -> None:
    from PIL import Image

    pdf_bytes = _make_pdf("Table 1. Performance results 95.4")
    # Degenerate crop leaving width <= 1 must return None instead of silently rendering full page.
    assert paper_documents.render_page_png(pdf_bytes, 1, crop=(400, 0, 212, 0)) is None
    assert paper_documents.render_page_png(pdf_bytes, 1, crop=(0, 500, 0, 292)) is None

    # Small single-cell crop (40x20 pts) with min_side=96 renders crisply above 2.4x scale.
    crop_png = paper_documents.render_page_png(
        pdf_bytes, 1, max_side=480, crop=(70, 710, 502, 62), min_side=96
    )
    assert crop_png is not None
    with Image.open(io.BytesIO(crop_png)) as img:
        w, h = img.size
        assert min(w, h) >= 96
        assert max(w, h) <= 2400


def test_page_image_pairs_preserves_exact_page_numbers_on_render_failure() -> None:
    pdf_bytes = _make_pdf("Only page 1 exists")
    # Page 99 fails to render; pairs must keep exact page numbers without shifting.
    pairs = paper_documents.page_image_pairs(pdf_bytes, [99, 1, 100])
    assert len(pairs) == 1
    assert pairs[0][0] == 1
    assert pairs[0][1].startswith("data:image/png;base64,")


def test_visible_page_text_closes_handles_and_skips_corrupt_page(monkeypatch) -> None:
    import pypdfium2 as pdfium

    closed_pages: list[int] = []
    closed_texts: list[int] = []

    class FakeTextPage:
        def __init__(self, idx: int) -> None:
            self.idx = idx

        def get_text_bounded(self) -> str:
            return f"page-{self.idx + 1}"

        def close(self) -> None:
            closed_texts.append(self.idx)

    class FakePage:
        def __init__(self, idx: int) -> None:
            self.idx = idx

        def get_textpage(self) -> FakeTextPage:
            if self.idx == 0:
                raise pdfium.PdfiumError("corrupt text stream")
            return FakeTextPage(self.idx)

        def close(self) -> None:
            closed_pages.append(self.idx)

    class FakeDoc:
        def __init__(self, _body: bytes) -> None:
            pass

        def __enter__(self) -> FakeDoc:
            return self

        def __exit__(self, *_exc: object) -> None:
            pass

        def __len__(self) -> int:
            return 2

        def __getitem__(self, idx: int) -> FakePage:
            return FakePage(idx)

    monkeypatch.setattr(pdfium, "PdfDocument", FakeDoc)
    extracted = paper_documents.visible_page_text(b"%PDF-fake", [1, 2])
    assert extracted == {2: "page-2"}
    assert closed_pages == [0, 1]
    assert closed_texts == [1]


