from io import BytesIO

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.core.config import Settings
from app.services.direction_papers import parse_pdf_bytes


def test_pdf_metadata_uses_complete_title_lines_and_ignores_reference_doi():
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }),
        }),
    })
    stream = DecodedStreamObject()
    stream.set_data(
        b"BT /F1 9 Tf 60 760 Td (Published as a conference paper at ICLR 2026) Tj ET\n"
        b"BT /F1 18 Tf 60 715 Td (L) Tj /F1 16 Tf (IGHTMEM: Lightweight and Efficient) Tj ET\n"
        b"BT /F1 16 Tf 60 695 Td (Memory-Augmented Generation) Tj ET\n"
        b"BT /F1 11 Tf 60 660 Td (Jizhan Fang, Xinle Deng) Tj ET\n"
        b"BT /F1 10 Tf 60 640 Td (Zhejiang University) Tj ET\n"
        b"BT /F1 12 Tf 60 610 Td (Abstract) Tj ET\n"
        b"BT /F1 10 Tf 60 590 Td (We study efficient retrieval from agent memory.) Tj ET\n"
        b"BT /F1 12 Tf 60 550 Td (1. Introduction) Tj ET\n"
        b"BT /F1 10 Tf 60 250 Td (References: https://doi.org/10.5555/sample) Tj ET\n"
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    writer.add_metadata({"/Title": "camera-ready.tex"})
    output = BytesIO()
    writer.write(output)

    paper = parse_pdf_bytes(
        output.getvalue(), settings=Settings(_env_file=None), source="pdf_upload"
    )

    assert paper["title"] == "LIGHTMEM: Lightweight and Efficient Memory-Augmented Generation"
    assert paper["authors"] == ["Jizhan Fang", "Xinle Deng"]
    assert paper["year"] == 2026
    assert paper["abstract"] == "We study efficient retrieval from agent memory."
    assert paper["doi"] is None


def test_parse_pdf_bytes_acquires_pdfium_lock(monkeypatch):
    from contextlib import contextmanager

    from app.services import direction_papers

    events: list[str] = []

    class TrackingLock:
        def __enter__(self):
            events.append("enter")
            return self

        def __exit__(self, *args):
            events.append("exit")
            return False

    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }),
        }),
    })
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 16 Tf 60 715 Td (Thread Safe PDFium Test Paper) Tj ET\n")
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)

    orig_doc = direction_papers.pdfium.PdfDocument

    @contextmanager
    def tracked_doc(data):
        assert events == ["enter"], "PdfDocument opened outside PDFIUM_LOCK"
        with orig_doc(data) as doc:
            yield doc

    monkeypatch.setattr(direction_papers, "PDFIUM_LOCK", TrackingLock())
    monkeypatch.setattr(direction_papers.pdfium, "PdfDocument", tracked_doc)

    paper = parse_pdf_bytes(
        output.getvalue(), settings=Settings(_env_file=None), source="pdf_upload"
    )
    assert paper["title"] == "Thread Safe PDFium Test Paper"
    assert events == ["enter", "exit"]
