import io

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, RectangleObject

from app.schemas.llm import EvidenceItem
from app.services.pdf_table_evidence import (
    corroborate_table_cells,
    focused_table_crop,
    matches_table_target,
    table_crop,
)


def _pdf(masked: bool) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=500, height=250)
    key = NameObject
    page[key("/Resources")] = DictionaryObject({key("/Font"): DictionaryObject({
        key("/F1"): DictionaryObject({
            key("/Type"): key("/Font"), key("/Subtype"): key("/Type1"),
            key("/BaseFont"): key("/Helvetica"),
        }),
    })})
    content = DecodedStreamObject()
    content.set_data(
        b"BT /F1 12 Tf "
        b"1 0 0 1 24 215 Tm (Table 2. Translation performance) Tj "
        b"1 0 0 1 192 190 Tm (BLEU) Tj "
        b"1 0 0 1 343 190 Tm (Training Cost) Tj "
        b"1 0 0 1 154 170 Tm (EN-DE) Tj 1 0 0 1 232 170 Tm (EN-FR) Tj "
        b"1 0 0 1 316 170 Tm (EN-DE) Tj 1 0 0 1 395 170 Tm (EN-FR) Tj "
        b"1 0 0 1 24 140 Tm (Transformer base) Tj "
        b"1 0 0 1 157 140 Tm (27.3) Tj 1 0 0 1 236 140 Tm (38.1) Tj "
        b"1 0 0 1 319 140 Tm (13.3) Tj "
        b"1 0 0 1 24 121 Tm (Transformer big) Tj "
        b"1 0 0 1 157 121 Tm (28.4) Tj 1 0 0 1 236 121 Tm (41.8) Tj "
        b"1 0 0 1 24 100 Tm (Table 2 compares both models.) Tj ET"
    )
    page.replace_contents(content)
    if masked:
        page.cropbox = RectangleObject((0, 152, 500, 250))
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


@pytest.mark.parametrize(("reading", "masked", "accepted"), [
    ("EN-DE = 27.3", False, True),
    ("BLEU / EN-DE = 27.3", False, True),
    ("EN-DE BLEU = 27.3", False, True),
    ("EN-FR = 27.3", False, False),
    ("Training Cost / EN-DE = 27.3", False, False),
    ("BLEU / EN-DE = 13.3", False, False),
    ("EN-DE = 99.99", False, False),
    ("EN-DE = 27.3", True, False),
])
def test_pdf_row_column_and_group_are_bound(reading: str, masked: bool, accepted: bool):
    item = EvidenceItem(
        source_id="document-1", page=1, locator="Table 2", observed=f"Transformer base · {reading}",
    )
    evidence = corroborate_table_cells(_pdf(masked), [item])
    assert bool(evidence) == accepted
    if evidence:
        assert evidence[0].observed == "Transformer base · BLEU / EN-DE = 27.3"


def test_requested_table_crop_cannot_restore_a_masked_row():
    assert table_crop(_pdf(False), 1, "2") is not None
    assert table_crop(_pdf(True), 1, "2") is None


@pytest.mark.parametrize(("focus", "accepted"), [
    ("Table 2, Transformer base, EN-FR BLEU.", True),
    ("Check BLEU / EN-FR for Transformer base in Table 2.", True),
    ("表 2，行：Transformer base，列：BLEU / EN-FR", True),
    ("Table 2, Transformer base, EN-DE BLEU.", False),
    ("Table 2, Transformer big, EN-FR BLEU.", False),
    ("Table 2, Transformer base, Training Cost / EN-FR.", False),
    ("Table 2, Transformer base, EN-FR and EN-DE.", False),
])
def test_requested_axis_requires_a_matching_grounded_reading(focus, accepted):
    item = EvidenceItem(
        source_id="document-1", page=1, locator="Table 2",
        observed="Transformer base · BLEU / EN-FR = 38.1",
    )
    [reading] = corroborate_table_cells(_pdf(False), [item])
    assert reading.observed == item.observed
    assert matches_table_target(reading, "2", focus) is accepted


def test_focused_crop_requires_a_unique_visible_target():
    focus = "Table 2, Transformer base, BLEU / EN-FR"
    result = focused_table_crop(_pdf(False), 1, "2", focus)
    assert result is not None
    crop, labels = result
    assert labels == ("Table 2", "Transformer base", "BLEU / EN-FR")
    left, bottom, right, top = crop
    assert 225 < left < 240 and 235 < 500 - right < 267
    assert 125 < bottom < 145 and 140 < 250 - top < 160
    assert focused_table_crop(_pdf(True), 1, "2", focus) is None
    assert focused_table_crop(_pdf(False), 1, "2", "Table 2, EN-DE") is None
