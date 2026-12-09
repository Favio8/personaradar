"""Corroborate a visual table reading against cells in the visible PDF layout."""

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

import pypdfium2 as pdfium  # type: ignore[import-untyped]

from app.schemas.llm import EvidenceItem
from app.services.paper_documents import PDFIUM_LOCK

_TABLE = re.compile(r"^\s*(?:table\s*|表\s*)([\d]+[a-z]?)(?=\W|$)", re.I)
_CAPTION = re.compile(r"^\s*(?:table\s*|表\s*)([\d]+[a-z]?)\s*[:.：—–]", re.I)
_VALUE = re.compile(r"[+\-−–]?\d[\d.,]*(?:\s*(?:%|ms|s|×|x|±\s*\d[\d.]*))?", re.I)
_ROW_MARKER_RE = re.compile(r"(?:\s*\[\d+(?:\s*,\s*\d+)*\]|\s*[*†‡§★]+)+\s*$")


@dataclass(frozen=True)
class Cell:
    text: str
    left: float
    right: float
    bottom: float = 0
    top: float = 0

    @property
    def center(self) -> float:
        return (self.left + self.right) / 2


def _tokens(text: str) -> list[str]:
    return re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold())


def _rows(page: Any) -> list[list[Cell]]:
    left, bottom, right, top = page.get_bbox()
    text = page.get_textpage()
    try:
        chars = []
        for index in range(min(text.count_chars(), 25000)):
            code = pdfium.raw.FPDFText_GetUnicode(text.raw, index)
            if not code or chr(code).isspace():
                continue
            x1, y1, x2, y2 = text.get_charbox(index, loose=True)
            if left <= x1 < x2 <= right and bottom <= y1 < y2 <= top:
                chars.append((x1, y1, x2, y2))
        bands: list[list[tuple[float, float, float, float]]] = []
        for box in sorted(chars, key=lambda item: -item[1]):
            if bands and bands[-1][0][1] - box[1] < 4:
                bands[-1].append(box)
            else:
                bands.append([box])
        rows = []
        for band in bands:
            spans: list[tuple[float, float, float, float]] = []
            for x1, y1, x2, y2 in sorted(band):
                if spans and x1 - spans[-1][2] <= 5:
                    lx, by, rx, ty = spans[-1]
                    spans[-1] = (lx, min(by, y1), max(rx, x2), max(ty, y2))
                else:
                    spans.append((x1, y1, x2, y2))
            row = []
            for lx, by, rx, ty in spans:
                inset = min(0.3, max(0.0, (ty - by) * 0.2))
                value = text.get_text_bounded(
                    max(left, lx - 0.4), by + inset, min(right, rx + 0.4), ty - inset,
                ).strip()
                if value:
                    row.append(Cell(value, lx, rx, by, ty))
            if row:
                rows.append(row)
        return rows
    finally:
        text.close()


def _aligned(cell: Cell, headings: list[Cell], *, max_distance: float | None) -> Cell | None:
    def _dist(heading: Cell) -> float:
        return abs(heading.center - cell.center)

    neighbors = sorted(headings, key=_dist)
    if not neighbors:
        return None
    closest = neighbors[0]
    distance = _dist(closest)
    overlaps = max(cell.left, closest.left) <= min(cell.right, closest.right) + 4
    if max_distance is not None and distance > max_distance and not overlaps:
        return None
    if len(neighbors) > 1 and _dist(neighbors[1]) - distance < 2:
        return None
    return closest


def _group_for(rows: list[list[Cell]], header_row: int, columns: list[Cell], col: Cell) -> str:
    left = rows[header_row][0].left
    for headings in reversed(rows[max(0, header_row - 3):header_row]):
        groups = [
            h for h in headings if not _VALUE.fullmatch(h.text) and h.right >= left
        ]
        assignments = [_aligned(item, groups, max_distance=55) for item in columns]
        if all(assignments) and len(set(assignments)) == len(columns):
            group = _aligned(col, groups, max_distance=55)
            return group.text if group else ""
    return ""


def _table_rows(rows: list[list[Cell]], label: str, row_name: str = "") -> list[list[Cell]]:
    captions = [(i, match[1].casefold()) for i, row in enumerate(rows)
                if (match := _CAPTION.match(row[0].text))]
    matching_captions = [i for i, name in captions if name == label.casefold()]
    if len(matching_captions) != 1:
        return []
    start = matching_captions[0]
    end = next((index for index, _ in captions if index > start), len(rows))
    table = rows[start + 1:end]
    # A lone caption can also sit below the table. Other nearby captions make that ambiguous.
    if len(captions) == 1 and row_name and not any(
        _tokens(row[0].text) == _tokens(row_name) for row in table
    ):
        return rows[:start]
    return table


def _column_for(
    table: list[list[Cell]], row_index: int, cell: Cell,
) -> tuple[int, Cell] | None:
    for index in range(row_index - 1, -1, -1):
        headings = table[index]
        if len(headings) < 2 or any(_VALUE.fullmatch(h.text) for h in headings):
            continue
        col = _aligned(cell, headings, max_distance=22)
        if col is not None and _tokens(col.text):
            return index, col
    return None


def _metric_name(
    table: list[list[Cell]], index: int, col: Cell, *, group_tokens: list[str] | None = None,
) -> str:
    repeated = [h for h in table[index] if _tokens(h.text) == _tokens(col.text)]
    if len(repeated) == 1 and not group_tokens:
        return col.text
    group = _group_for(table, index, repeated, col)
    if not group or (group_tokens and _tokens(group) != group_tokens):
        return ""
    return f"{group} / {col.text}"


def _row_name(cell: Cell) -> str:
    return _ROW_MARKER_RE.sub("", cell.text).strip()


def _normalize_numeric(text: str) -> str:
    return re.sub(r"\s", "", text).replace("−", "-").replace("–", "-").casefold()


def bind_cell(item: EvidenceItem, rows: list[list[Cell]]) -> str | None:
    locator = _TABLE.match(item.locator)
    row_name, separator, reading = item.observed.partition(" · ")
    metric, equals, value = reading.rpartition(" = ")
    if not locator or not separator or not equals or not _VALUE.fullmatch(value):
        return None
    table = _table_rows(rows, locator[1], row_name)
    expected = _tokens(metric)
    if not expected:
        return None
    expected_row = _tokens(_ROW_MARKER_RE.sub("", row_name))
    if not expected_row:
        return None
    matches: list[str] = []
    numeric = _normalize_numeric(value)
    for index, row in enumerate(table):
        label = _row_name(row[0])
        if _tokens(label) != expected_row:
            continue
        readings = [
            cell for cell in row[1:] if _normalize_numeric(cell.text) == numeric
        ]
        for cell in readings:
            header = _column_for(table, index, cell)
            if header is None:
                continue
            header_index, col = header
            column = _tokens(col.text)
            if expected[-len(column):] == column:
                group_tokens = expected[:-len(column)]
            elif expected[:len(column)] == column:
                group_tokens = expected[len(column):]
            else:
                continue
            if metric_name := _metric_name(table, header_index, col, group_tokens=group_tokens):
                matches.append(f"{label} · {metric_name} = {value}")
    return matches[0] if len(matches) == 1 else None


def matches_table_target(item: EvidenceItem, table: str, focus: str) -> bool:
    """Check a grounded reading against explicitly requested row and column labels."""
    locator = _TABLE.match(item.locator)
    if not locator or locator[1].casefold() != table.casefold():
        return False
    if not focus:
        return True
    anchor = re.search(r"(?:\btable\s*|表\s*)" + re.escape(table) + r"(?![a-z0-9])", focus, re.I)
    if not anchor:
        return False
    suffix = focus[anchor.end():].strip(" ,，、:：.。")
    # Accept the labels before the table reference in requests such as
    # "Check the EN-DE BLEU for Transformer (base model) in Table 2".
    prefix = re.split(r"[。；;]|\.\s+", focus[:anchor.start()])[-1]
    before = re.fullmatch(r"(.*?)\s+(?:in|from|of)\s+", prefix, flags=re.I)
    target = " ".join([before[1] if before else "", suffix]).strip()
    if not target or re.fullmatch(
        r"(?:of\s+)?(?:arxiv\s*:\s*|https://arxiv\.org/(?:abs|pdf)/)\d{4}\.\d{4,5}(?:v\d+)?(?:\.pdf)?",
        target, re.I,
    ):
        return True
    target = re.sub(
        r"\b(?:row|column|metric)\s*(?=[:：])|(?:行|列|指标)\s*[:：]", " ", target, flags=re.I,
    )
    target = re.sub(
        r"^(?:please\s+)?(?:check|read|verify|report|find|give me)\s+", "", target, flags=re.I,
    )
    target = re.sub(
        r"\b(?:the|for|of)\b|(?:请核对|请核查|请读取|的读数|的数值|的)", " ", target, flags=re.I,
    )
    wanted = _tokens(target)
    row, _, reading = item.observed.partition(" · ")
    metric, _, _ = reading.rpartition(" = ")
    row_tokens = _tokens(row)
    parts = [_tokens(part) for part in metric.split(" / ")]
    metrics = parts if len(parts) == 1 else [*parts, parts[0] + parts[1], parts[1] + parts[0]]
    return wanted == row_tokens or any(
        wanted in (column, row_tokens + column, column + row_tokens) for column in metrics
    )


def focused_table_crop(
    body: bytes, number: int, label: str, focus: str,
) -> tuple[tuple[float, float, float, float], tuple[str, str, str]] | None:
    """Locate the unique requested cell so the visual model can transcribe its pixels."""
    with PDFIUM_LOCK:
        try:
            pdf = pdfium.PdfDocument(body)
        except pdfium.PdfiumError:
            return None
        with pdf:
            if not 1 <= number <= len(pdf):
                return None
            page = pdf[number - 1]
            try:
                if page.get_rotation():
                    return None
                rows = _table_rows(_rows(page), label)
                left, bottom, right, top = page.get_bbox()
            except pdfium.PdfiumError:
                return None
            finally:
                page.close()
    locator = f"Table {label}"
    matches: list[tuple[Cell, str, str]] = []
    for index, row in enumerate(rows):
        row_name = _row_name(row[0])
        for cell in row[1:]:
            if not _VALUE.fullmatch(cell.text) or not (header := _column_for(rows, index, cell)):
                continue
            metric = _metric_name(rows, *header)
            if not metric:
                continue
            item = EvidenceItem(
                source_id="document-1", page=number, locator=locator,
                observed=f"{row_name} · {metric} = {cell.text}",
            )
            if matches_table_target(item, label, focus):
                matches.append((cell, row_name, metric))
    if len(matches) != 1:
        return None
    cell, row_name, metric = matches[0]
    crop = (
        max(0, cell.left - left - 3),
        max(0, cell.bottom - bottom - 2),
        max(0, right - cell.right - 3),
        max(0, top - cell.top - 2),
    )
    return crop, (locator, row_name, metric)


def _crop_from_rows(
    rows: list[list[Cell]],
    bbox: tuple[float, float, float, float],
    table: str,
) -> tuple[float, float, float, float] | None:
    left, bottom, right, top = bbox
    captions = [
        index for index, row in enumerate(rows)
        if (label := _CAPTION.match(row[0].text)) and label[1].casefold() == table.casefold()
    ]
    if len(captions) != 1:
        return None
    start = captions[0]
    last_data = None
    for index, row in enumerate(rows[start + 1:], start + 1):
        if _CAPTION.match(row[0].text):
            break
        if len(row) >= 2 and any(_VALUE.fullmatch(cell.text) for cell in row[1:]):
            last_data = index
        elif last_data is not None and index - last_data > 2:
            break
    if last_data is None:
        return None
    cells = [cell for row in rows[start:last_data + 1] for cell in row]
    return (
        max(0, min(cell.left for cell in cells) - left - 5),
        max(0, min(cell.bottom for cell in cells) - bottom - 5),
        max(0, right - max(cell.right for cell in cells) - 5),
        max(0, top - max(cell.top for cell in cells) - 5),
    )


def _page_rows_and_bbox(
    body: bytes, number: int
) -> tuple[list[list[Cell]], tuple[float, float, float, float]] | None:
    with PDFIUM_LOCK:
        try:
            pdf = pdfium.PdfDocument(body)
        except pdfium.PdfiumError:
            return None
        with pdf:
            if not 1 <= number <= len(pdf):
                return None
            page = pdf[number - 1]
            try:
                if page.get_rotation():
                    return None
                return _rows(page), page.get_bbox()
            except pdfium.PdfiumError:
                return None
            finally:
                page.close()


def table_crop(body: bytes, number: int, table: str) -> tuple[float, float, float, float] | None:
    """Find a caption-above table region inside the current visible page box."""
    loaded = _page_rows_and_bbox(body, number)
    if loaded is None:
        return None
    rows, bbox = loaded
    return _crop_from_rows(rows, bbox, table)


def page_table_crops(
    body: bytes, number: int
) -> list[tuple[str, tuple[float, float, float, float]]]:
    """Detect all captioned data tables on a page and return (label, crop_box) pairs."""
    loaded = _page_rows_and_bbox(body, number)
    if loaded is None:
        return []
    rows, bbox = loaded
    labels = list(
        dict.fromkeys(
            match[1]
            for row in rows
            if (match := _CAPTION.match(row[0].text))
        )
    )
    results: list[tuple[str, tuple[float, float, float, float]]] = []
    for label in labels:
        crop = _crop_from_rows(rows, bbox, label)
        if crop is not None:
            results.append((label, crop))
    return results


def corroborate_table_cells(body: bytes, items: list[EvidenceItem]) -> list[EvidenceItem]:
    if not items:
        return []
    with PDFIUM_LOCK:
        try:
            pdf = pdfium.PdfDocument(body)
        except pdfium.PdfiumError:
            return []
        with pdf:
            layouts: dict[int, list[list[Cell]]] = {}
            confirmed = []
            for item in items:
                if item.page is None or not 1 <= item.page <= len(pdf):
                    continue
                if item.page not in layouts:
                    page = pdf[item.page - 1]
                    try:
                        layouts[item.page] = [] if page.get_rotation() else _rows(page)
                    except pdfium.PdfiumError:
                        layouts[item.page] = []
                    finally:
                        page.close()
                if layouts[item.page] and (observed := bind_cell(item, layouts[item.page])):
                    confirmed.append(item.model_copy(update={"observed": observed}))
    return confirmed
