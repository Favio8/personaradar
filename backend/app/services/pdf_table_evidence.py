"""Corroborate a visual table reading against cells in the visible PDF layout."""

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

import pypdfium2 as pdfium  # type: ignore[import-untyped]

from app.schemas.llm import EvidenceItem

_TABLE = re.compile(r"^\s*(?:table\s*|表\s*)([\d]+[a-z]?)(?=\W|$)", re.I)
_CAPTION = re.compile(r"^\s*(?:table\s*|表\s*)([\d]+[a-z]?)\s*[:.：]", re.I)
_VALUE = re.compile(r"[+\-−]?\d[\d.,]*(?:\s*(?:%|ms|s|×|x|±\s*\d[\d.]*))?", re.I)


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
                value = text.get_text_bounded(
                    max(left, lx - .4), by + .3, min(right, rx + .4), ty - .3,
                ).strip()
                if value:
                    row.append(Cell(value, lx, rx, by, ty))
            if row:
                rows.append(row)
        return rows
    finally:
        text.close()


def _aligned(cell: Cell, headings: list[Cell], *, max_distance: float | None) -> Cell | None:
    neighbors = sorted(headings, key=lambda item: abs(item.center - cell.center))
    if not neighbors:
        return None
    closest = neighbors[0]
    distance = abs(closest.center - cell.center)
    if max_distance is not None and distance > max_distance:
        return None
    if len(neighbors) > 1 and abs(neighbors[1].center - cell.center) - distance < 2:
        return None
    return closest


def _group_for(rows: list[list[Cell]], header_row: int, columns: list[Cell], col: Cell) -> str:
    for headings in reversed(rows[max(0, header_row - 3):header_row]):
        groups = [
            h for h in headings if not _VALUE.fullmatch(h.text) and h.center >= columns[0].left
        ]
        assignments = [_aligned(item, groups, max_distance=55) for item in columns]
        if all(assignments) and len(set(assignments)) == len(columns):
            group = _aligned(col, groups, max_distance=55)
            return group.text if group else ""
    return ""


def bind_cell(item: EvidenceItem, rows: list[list[Cell]]) -> str | None:
    locator = _TABLE.match(item.locator)
    row_name, separator, reading = item.observed.partition(" · ")
    metric, equals, value = reading.rpartition(" = ")
    if not locator or not separator or not equals or not _VALUE.fullmatch(value):
        return None
    captions = [(i, match[1].casefold()) for i, row in enumerate(rows)
                if (match := _CAPTION.match(row[0].text))]
    matching_captions = [i for i, name in captions if name == locator[1].casefold()]
    if len(matching_captions) != 1:
        return None
    start = matching_captions[0]
    end = next((index for index, _ in captions if index > start), len(rows))
    table = rows[start + 1:end]
    # A lone caption can also sit below the table. Other nearby captions make that ambiguous.
    if len(captions) == 1 and not any(_tokens(row[0].text) == _tokens(row_name) for row in table):
        table = rows[:start]
    expected = _tokens(metric)
    if not expected:
        return None
    matches: list[str] = []
    for index, row in enumerate(table):
        label = re.sub(r"\s*\[\d+(?:\s*,\s*\d+)*\]\s*$", "", row[0].text)
        if _tokens(label) != _tokens(row_name):
            continue
        numeric = re.sub(r"\s", "", value).casefold()
        readings = [
            cell for cell in row[1:] if re.sub(r"\s", "", cell.text).casefold() == numeric
        ]
        for cell in readings:
            for header_index in range(index - 1, -1, -1):
                headings = table[header_index]
                if any(_VALUE.fullmatch(h.text) for h in headings) or len(headings) < 2:
                    continue
                col = _aligned(cell, headings, max_distance=14)
                if col is None or not (column := _tokens(col.text)):
                    continue
                if expected[-len(column):] == column:
                    group_tokens = expected[:-len(column)]
                elif expected[:len(column)] == column:
                    group_tokens = expected[len(column):]
                else:
                    # Use the nearest header row aligned with this cell.
                    break
                repeated = [h for h in headings if _tokens(h.text) == column]
                if len(repeated) > 1 or group_tokens:
                    group = _group_for(table, header_index, repeated, col)
                    if not group or (group_tokens and _tokens(group) != group_tokens):
                        break
                    matches.append(f"{row_name} · {group} / {col.text} = {value}")
                else:
                    matches.append(f"{row_name} · {col.text} = {value}")
                break
    return matches[0] if len(matches) == 1 else None


def table_crop(body: bytes, number: int, table: str) -> tuple[float, float, float, float] | None:
    """Find a caption-above table region inside the current visible page box."""
    with pdfium.PdfDocument(body) as pdf:
        if not 1 <= number <= len(pdf):
            return None
        page = pdf[number - 1]
        try:
            if page.get_rotation():
                return None
            rows = _rows(page)
            left, bottom, right, top = page.get_bbox()
        finally:
            page.close()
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


def corroborate_table_cells(body: bytes, items: list[EvidenceItem]) -> list[EvidenceItem]:
    if not items:
        return []
    with pdfium.PdfDocument(body) as pdf:
        layouts = {}
        confirmed = []
        for item in items:
            if item.page is None or not 1 <= item.page <= len(pdf):
                continue
            if item.page not in layouts:
                page = pdf[item.page - 1]
                try:
                    layouts[item.page] = _rows(page)
                finally:
                    page.close()
            if observed := bind_cell(item, layouts[item.page]):
                confirmed.append(item.model_copy(update={"observed": observed}))
    return confirmed
