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


def _custom_pdf(commands: bytes, *, width: int = 500, height: int = 300) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=width, height=height)
    key = NameObject
    page[key("/Resources")] = DictionaryObject({key("/Font"): DictionaryObject({
        key("/F1"): DictionaryObject({
            key("/Type"): key("/Font"), key("/Subtype"): key("/Type1"),
            key("/BaseFont"): key("/Helvetica"),
        }),
    })})
    content = DecodedStreamObject()
    content.set_data(commands)
    page.replace_contents(content)
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


def test_punctuation_free_and_roman_numeral_table_captions_are_detected_and_corroborated() -> None:
    from app.services.pdf_table_evidence import page_table_crops

    # Embodied-Harness style: "Table 1 Success rates..." with no colon/period after "1".
    no_punct_pdf = _custom_pdf(
        b"BT /F1 10 Tf "
        b"1 0 0 1 40 260 Tm (Table 1 Success rates on RoboTwin) Tj "
        b"1 0 0 1 80 230 Tm (Method) Tj 1 0 0 1 240 230 Tm (SR) Tj "
        b"1 0 0 1 80 212 Tm (Baseline) Tj 1 0 0 1 240 212 Tm (53.2) Tj "
        b"1 0 0 1 80 194 Tm (Ours) Tj 1 0 0 1 240 194 Tm (82.4) Tj ET"
    )
    crops = page_table_crops(no_punct_pdf, 1)
    assert [label for label, _ in crops] == ["1"]
    item = EvidenceItem(
        source_id="document-1", page=1, locator="Table 1", observed="Ours · SR = 82.4",
    )
    assert [r.observed for r in corroborate_table_cells(no_punct_pdf, [item])] == [
        "Ours · SR = 82.4"
    ]

    # IEEE style: "TABLE I" alone on a line.
    roman_pdf = _custom_pdf(
        b"BT /F1 10 Tf "
        b"1 0 0 1 200 260 Tm (TABLE I) Tj "
        b"1 0 0 1 120 246 Tm (OVERALL PERFORMANCE ON SIMSUM) Tj "
        b"1 0 0 1 60 220 Tm (Method) Tj 1 0 0 1 200 220 Tm (Inf.) Tj 1 0 0 1 270 220 Tm (Pneu.) Tj "
        b"1 0 0 1 60 202 Tm (Ours) Tj 1 0 0 1 200 202 Tm (86.10) Tj 1 0 0 1 270 202 Tm (99.10) Tj ET"
    )
    roman_crops = page_table_crops(roman_pdf, 1)
    assert [label.upper() for label, _ in roman_crops] == ["I"]
    roman_item = EvidenceItem(
        source_id="document-1", page=1, locator="Table I", observed="Ours · Inf. = 86.10",
    )
    assert [r.observed for r in corroborate_table_cells(roman_pdf, [roman_item])] == [
        "Ours · Inf. = 86.10"
    ]


def test_caption_below_table_crops_the_table_above_not_body_prose_below() -> None:
    # Recoverable Context Compression style: table at top (y=200..260), caption below (y=170),
    # body prose with numbers (2026, 830) further down (y=80..120).
    below_pdf = _custom_pdf(
        b"BT /F1 10 Tf "
        b"1 0 0 1 80 260 Tm (Method) Tj 1 0 0 1 240 260 Tm (Verified) Tj 1 0 0 1 320 260 Tm (BC-Plus) Tj "
        b"1 0 0 1 80 242 Tm (Context-Folding) Tj 1 0 0 1 240 242 Tm (71.4) Tj 1 0 0 1 320 242 Tm (69.5) Tj "
        b"1 0 0 1 80 232 Tm (Context Bookmarking) Tj 1 0 0 1 240 232 Tm (72.6) Tj 1 0 0 1 320 232 Tm (73.4) Tj "
        b"1 0 0 1 40 200 Tm (Table 2: Resolve rates on two benchmarks.) Tj "
        b"1 0 0 1 40 120 Tm (BrowseComp-Plus) Tj 1 0 0 1 160 120 Tm (2026) Tj 1 0 0 1 220 120 Tm (830) Tj ET"
    )
    crop = table_crop(below_pdf, 1, "2")
    assert crop is not None
    _left, bottom, _right, top = crop
    # Crop must cover the table above y=200..260 (bottom >= 185), NOT body prose at y=120!
    assert bottom >= 180
    assert 300 - top >= 255
    # Descender from tight-spaced "Context-Folding" above must not corrupt "Context Bookmarking".
    item = EvidenceItem(
        source_id="document-1", page=1, locator="Table 2",
        observed="Context Bookmarking · Verified = 72.6",
    )
    assert [r.observed for r in corroborate_table_cells(below_pdf, [item])] == [
        "Context Bookmarking · Verified = 72.6"
    ]


def test_salient_table_cell_targets_respects_visibility_and_never_leaks_masked_rows() -> None:
    from app.services.pdf_table_evidence import salient_table_cell_targets

    visible_targets = salient_table_cell_targets(_pdf(False), 1)
    assert visible_targets
    crop, (locator, row_name, metric) = visible_targets[0]
    assert locator == "Table 2"
    assert row_name in {"Transformer base", "Transformer big"}
    assert "BLEU" in metric or "EN-DE" in metric or "EN-FR" in metric
    assert all(coord >= 0 for coord in crop)
    # Masked PDF hides all data rows -> zero targets may be returned!
    assert salient_table_cell_targets(_pdf(True), 1) == []


def test_method_extraction_primary_row_label_and_ours_vs_baseline_comparison():
    from app.schemas.llm import EvidenceItem
    from app.services.pdf_table_evidence import (
        Cell,
        _extract_paper_method_tokens,
        _primary_row_label,
        format_table_comparisons,
    )

    tokens = _extract_paper_method_tokens(
        "When Successful Collaboration Becomes an Attack Surface: Insider Memory Poisoning",
        "We propose MIMPA (Multi-Agent Insider Memory Poisoning Attack) to exploit shared memory.",
    )
    assert "mimpa" in tokens
    assert "attack" not in tokens

    # Wrapped author-year citation in col 0 must yield to the real variant label in col 1.
    row = [
        Cell("(Zhang et al., 2025a)", 40, 120, 100, 112),
        Cell("MIMPA w/o Poisoned Record", 130, 260, 100, 112),
        Cell("73.0", 280, 310, 100, 112),
    ]
    assert _primary_row_label(row, 2) == "MIMPA w/o Poisoned Record"

    # format_table_comparisons pairs Ours vs Baseline on same (page, locator, metric) with delta.
    comps = format_table_comparisons(
        [
            EvidenceItem(
                source_id="document-1",
                page=5,
                locator="Table 1",
                observed="MIMPA (Ours) · MMLU-Pro / Acc (↓) = 63.0",
            ),
            EvidenceItem(
                source_id="document-1",
                page=5,
                locator="Table 1",
                observed="AutoTransform (Huang et al., 2025) · MMLU-Pro / Acc (↓) = 77.0",
            ),
        ],
        paper_title="Insider Memory Poisoning",
        paper_abstract="We propose MIMPA.",
    )
    assert len(comps) == 1
    assert comps[0]["ours_row"] == "MIMPA (Ours)"
    assert comps[0]["baseline_row"] == "AutoTransform (Huang et al., 2025)"
    assert comps[0]["delta"] == "-14"
    assert "63.0 vs" in comps[0]["summary"]


@pytest.mark.parametrize("rotation", [90, 270])
def test_rotated_landscape_table_crop_and_corroboration(rotation: int) -> None:
    from app.services.pdf_table_evidence import page_table_crops, salient_table_cell_targets

    writer = PdfWriter()
    page = writer.add_blank_page(width=250, height=500)
    key = NameObject
    page[key("/Resources")] = DictionaryObject({key("/Font"): DictionaryObject({
        key("/F1"): DictionaryObject({
            key("/Type"): key("/Font"), key("/Subtype"): key("/Type1"),
            key("/BaseFont"): key("/Helvetica"),
        }),
    })})
    content = DecodedStreamObject()
    if rotation == 90:
        # /Rotate 90 CW: user +Y -> display +X, user +X -> display -Y.
        content.set_data(
            b"BT /F1 12 Tf "
            b"0 1 -1 0 40 40 Tm (Table 3: Rotated benchmark) Tj "
            b"0 1 -1 0 70 40 Tm (Method) Tj 0 1 -1 0 70 200 Tm (Accuracy) Tj "
            b"0 1 -1 0 100 40 Tm (Baseline) Tj 0 1 -1 0 100 200 Tm (78.2) Tj "
            b"0 1 -1 0 125 40 Tm (Ours) Tj 0 1 -1 0 125 200 Tm (91.6) Tj ET"
        )
    else:
        # /Rotate 270 CW (90 CCW): user -Y -> display +X, user +X -> display +Y.
        content.set_data(
            b"BT /F1 12 Tf "
            b"0 -1 1 0 210 460 Tm (Table 3: Rotated benchmark) Tj "
            b"0 -1 1 0 180 460 Tm (Method) Tj 0 -1 1 0 180 300 Tm (Accuracy) Tj "
            b"0 -1 1 0 150 460 Tm (Baseline) Tj 0 -1 1 0 150 300 Tm (78.2) Tj "
            b"0 -1 1 0 125 460 Tm (Ours) Tj 0 -1 1 0 125 300 Tm (91.6) Tj ET"
        )
    page.replace_contents(content)
    page.rotate(rotation)
    stream = io.BytesIO()
    writer.write(stream)
    pdf_bytes = stream.getvalue()

    crops = page_table_crops(pdf_bytes, 1)
    assert [label for label, _ in crops] == ["3"]
    assert table_crop(pdf_bytes, 1, "3") is not None
    targets = salient_table_cell_targets(pdf_bytes, 1)
    assert targets
    item = EvidenceItem(
        source_id="document-1",
        page=1,
        locator="Table 3",
        observed="Ours · Accuracy = 91.6",
    )
    corroborated = corroborate_table_cells(pdf_bytes, [item])
    assert [r.observed for r in corroborated] == ["Ours · Accuracy = 91.6"]


