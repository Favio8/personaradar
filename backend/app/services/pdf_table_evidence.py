"""Corroborate a visual table reading against cells in the visible PDF layout."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import pypdfium2 as pdfium  # type: ignore[import-untyped]

from app.schemas.llm import EvidenceItem
from app.services.paper_documents import PDFIUM_LOCK
from app.services.pdf_text import extracted_text

_LABEL_PATTERN = (
    r"(?:\d+[a-z]?|(?=[IVX]+(?:\W|$))(?:X(?:IX|IV|VI{0,3}|I{0,3})|IX|IV|VI{0,3}|I{1,3}))"
)
TABLE_LABEL_RE = re.compile(
    rf"^\s*(?:[Tt][Aa][Bb][Ll][Ee]|TABLE|表)\s*({_LABEL_PATTERN})(?=\W|$)"
)
_TABLE = TABLE_LABEL_RE
_CAPTION_PUNCT_RE = re.compile(r"^\s*[:.：—–]")
_PROSE_REF_VERBS = frozenset(
    {
        "and",
        "are",
        "can",
        "compare",
        "compares",
        "contain",
        "contains",
        "continued",
        "decompose",
        "decomposes",
        "demonstrate",
        "demonstrates",
        "detail",
        "details",
        "display",
        "displays",
        "evaluate",
        "evaluates",
        "examine",
        "examines",
        "give",
        "gives",
        "illustrate",
        "illustrates",
        "in",
        "is",
        "isolate",
        "isolates",
        "list",
        "lists",
        "of",
        "present",
        "presents",
        "provide",
        "provides",
        "report",
        "reports",
        "show",
        "shows",
        "summarize",
        "summarizes",
        "to",
        "with",
    }
)
_VALUE = re.compile(
    r"[+\-−–]?\d(?:[\d,]*\d)?(?:\.\d+)?(?:\s*(?:%|ms|s|×|x|±\s*\d+(?:\.\d+)?(?:\s*%)?))?",
    re.I,
)
_ROW_MARKER_RE = re.compile(r"(?:\s*\[\d+(?:\s*,\s*\d+)*\]|\s*[*†‡§★]+)+\s*$")
_CITATION_ONLY_RE = re.compile(r"^\([^)]*(?:19|20)\d{2}[a-z]?\)$")
_ABLATION_ROW_RE = re.compile(r"\b(?:w/o|without|ablation|no\s+trigger|no\s+poison)\b", re.I)
_PROPOSED_METHOD_IN_ABS_RE = re.compile(
    r"\b(?:propose|introduce|present|develop|design)\s+(?:a\s+|an\s+|the\s+)?"
    r"(?:novel\s+|new\s+|unified\s+|lightweight\s+|hierarchical\s+)?"
    r"([A-Z][A-Za-z0-9_-]{2,20})\b"
)
_GENERIC_TITLE_TOKENS = frozenset(
    {
        "agent", "agents", "analysis", "and", "approach", "attack", "attacks", "based",
        "becomes", "benchmark", "benchmarks", "collaboration", "context", "deep", "evaluation",
        "for", "framework", "from", "generation", "insider", "into", "language", "large",
        "learning", "long", "memory", "method", "methods", "model", "models", "multi",
        "network", "networks", "neural", "over", "paper", "performance", "poisoning",
        "retrieval", "review", "safety", "shared", "short", "study", "successful", "surface",
        "survey", "system", "systems", "task", "tasks", "the", "towards", "under", "using",
        "via", "when", "with",
    }
)
_SETTING_METRIC_TOKENS = frozenset(
    {
        "shots",
        "shot",
        "context",
        "budget",
        "year",
        "rank",
        "depth",
        "params",
        "param",
        "layers",
        "layer",
        "size",
        "k",
    }
)
_PRIMARY_METRIC_TOKENS = frozenset(
    {
        "sr",
        "acc",
        "accuracy",
        "bleu",
        "f1",
        "avg",
        "average",
        "mean",
        "score",
        "verified",
        "recall",
        "precision",
        "success",
        "rate",
        "pass",
        "eor",
        "er",
        "aas",
        "inf",
        "pneu",
        "ps",
        "bc",
        "plus",
        "pro",
        "tb2",
    }
)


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


def caption_table_label(text: str) -> str | None:
    """Return the table label if ``text`` starts a table caption (not a prose mention)."""
    match = TABLE_LABEL_RE.match(text)
    if not match:
        return None
    label = match[1]
    rest = text[match.end() :]
    if not rest.strip():
        return label
    if _CAPTION_PUNCT_RE.match(rest):
        return label
    # Punctuation-free academic captions like "Table 1 Success rates..." or "Table 1Success...".
    stripped = rest.lstrip()
    if not stripped:
        return label
    first_word_match = re.match(r"([A-Za-z]+)", stripped)
    if first_word_match:
        word = first_word_match.group(1)
        if word.casefold() in _PROSE_REF_VERBS:
            return None
        # Require uppercase start (title/sentence case caption) when punctuation is omitted.
        return label if word[0].isupper() else None
    # CJK caption immediately after number (e.g. "表 1 性能对比").
    if "\u4e00" <= stripped[0] <= "\u9fff":
        return label
    return None


def page_has_table_caption(text: str) -> bool:
    """Return True if a page's extracted text contains at least one line-start table caption."""
    return any(caption_table_label(line) is not None for line in (text or "").splitlines())


def _display_bbox(
    bbox: tuple[float, float, float, float], rotation: int
) -> tuple[float, float, float, float]:
    rot = rotation % 360
    if rot == 0:
        return bbox
    bl, bb, br, bt = bbox
    uw, uh = br - bl, bt - bb
    if rot in (90, 270):
        return (0.0, 0.0, uh, uw)
    return (0.0, 0.0, uw, uh)


def _transform_box(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    bbox: tuple[float, float, float, float],
    rotation: int,
) -> tuple[float, float, float, float]:
    rot = rotation % 360
    if rot == 0:
        return (x1, y1, x2, y2)
    bl, bb, br, bt = bbox
    uw, uh = br - bl, bt - bb
    ux1, uy1, ux2, uy2 = x1 - bl, y1 - bb, x2 - bl, y2 - bb
    if rot == 90:
        return (uy1, uw - ux2, uy2, uw - ux1)
    if rot == 180:
        return (uw - ux2, uh - uy2, uw - ux1, uh - uy1)
    if rot == 270:
        return (uh - uy2, ux1, uh - uy1, ux2)
    return (x1, y1, x2, y2)


def _rows(page: Any, *, rotation: int = 0) -> list[list[Cell]]:
    bbox = page.get_bbox()
    left, bottom, right, top = bbox
    rot = rotation % 360
    text = page.get_textpage()
    try:
        # Store (x1, y1, x2, y2, ch, index, lx1, ly1, lx2, ly2):
        # - tight glyph bounds (x1..y2) give accurate ink bboxes for Cell
        # - loose em-box bounds (lx1..ly2) reflect font advance & line metrics so
        #   descenders stay on the same row and sidebearings don't split cells like "16 ms".
        _Glyph = tuple[float, float, float, float, str, int, float, float, float, float]
        chars: list[_Glyph] = []
        for index in range(min(text.count_chars(), 25000)):
            code = pdfium.raw.FPDFText_GetUnicode(text.raw, index)
            if not code:
                continue
            ch = chr(code)
            if ch.isspace() or ord(ch) < 0x20:
                continue
            lx1, ly1, lx2, ly2 = text.get_charbox(index, loose=True)
            x1, y1, x2, y2 = text.get_charbox(index, loose=False)
            if x1 >= x2 or y1 >= y2:
                x1, y1, x2, y2 = lx1, ly1, lx2, ly2
            if left <= lx1 < lx2 <= right and bottom <= ly1 < ly2 <= top:
                if rot:
                    x1, y1, x2, y2 = _transform_box(x1, y1, x2, y2, bbox, rot)
                    lx1, ly1, lx2, ly2 = _transform_box(lx1, ly1, lx2, ly2, bbox, rot)
                chars.append((x1, y1, x2, y2, ch, index, lx1, ly1, lx2, ly2))
        bands: list[list[_Glyph]] = []
        for item in sorted(chars, key=lambda c: (-c[7], c[6])):
            if bands and abs(bands[-1][0][7] - item[7]) < 3.6:
                bands[-1].append(item)
            else:
                bands.append([item])
        rows: list[list[Cell]] = []
        for band in bands:
            sorted_band = sorted(band, key=lambda c: (c[6], c[5]))
            spans: list[list[_Glyph]] = []
            for item in sorted_band:
                if spans:
                    prev = spans[-1][-1]
                    em_height = max(8.0, prev[9] - prev[7], item[9] - item[7])
                    merge_limit = max(5.0, 0.42 * em_height)
                    if item[6] - prev[8] <= merge_limit:
                        spans[-1].append(item)
                        continue
                spans.append([item])
            row: list[Cell] = []
            for span in spans:
                parts: list[str] = []
                prev_char: _Glyph | None = None
                for cur in span:
                    if prev_char is not None:
                        loose_gap = cur[6] - prev_char[8]
                        em_height = max(6.0, prev_char[9] - prev_char[7], cur[9] - cur[7])
                        if (cur[5] - prev_char[5] > 1 and loose_gap > 0.3) or loose_gap > max(
                            2.2, 0.22 * em_height
                        ):
                            parts.append(" ")
                    parts.append(cur[4])
                    prev_char = cur
                raw_text = extracted_text("".join(parts)).replace("\ufffd", "")
                value = " ".join(raw_text.split()).strip()
                if value:
                    lx = min(c[0] for c in span)
                    by = min(c[1] for c in span)
                    rx = max(c[2] for c in span)
                    ty = max(c[3] for c in span)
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
    for headings in reversed(rows[max(0, header_row - 3) : header_row]):
        groups = [h for h in headings if not _VALUE.fullmatch(h.text) and h.right >= left]
        assignments = [_aligned(item, groups, max_distance=55) for item in columns]
        if all(assignments) and len(set(assignments)) == len(columns):
            group = _aligned(col, groups, max_distance=55)
            return group.text if group else ""
    return ""


def _is_numeric_table_row(row: list[Cell]) -> bool:
    if len(row) < 2:
        return False
    # Reject prose lines that happen to contain a standalone year or count.
    if any(len(cell.text) > 78 for cell in row):
        return False
    numeric_cells = [cell for cell in row[1:] if _VALUE.fullmatch(cell.text)]
    if not numeric_cells:
        return False
    # Two-cell prose rows where the first cell is a full sentence are not data rows.
    return not (len(row) == 2 and len(row[0].text) > 55 and ". " in row[0].text)


def _is_prose_row(row: list[Cell]) -> bool:
    if len(row) == 1 and len(row[0].text) > 65:
        return True
    return any(len(cell.text) > 85 for cell in row)


def _find_caption_occurrences(rows: list[list[Cell]]) -> list[tuple[int, Cell, str]]:
    found: list[tuple[int, Cell, str]] = []
    for index, row in enumerate(rows):
        for cell in row:
            if (label := caption_table_label(cell.text)) is not None:
                found.append((index, cell, label))
    return found


def _filter_column_rows(
    rows: list[list[Cell]],
    raw_start: int,
    cap_cell: Cell,
    bbox: tuple[float, float, float, float] | None,
) -> tuple[list[list[Cell]], list[int]]:
    """Isolate rows in two-column layouts when the caption shares its band with another column."""
    if bbox is None:
        return rows, list(range(len(rows)))
    left, _, right, _ = bbox
    width = right - left
    if width <= 0:
        return rows, list(range(len(rows)))
    mid = left + width * 0.5
    on_left = cap_cell.right <= mid + width * 0.02
    on_right = cap_cell.left >= mid - width * 0.02
    if not (on_left ^ on_right):
        return rows, list(range(len(rows)))
    # Require concrete evidence of an adjacent opposite column on the caption row itself
    # (never look at the table header row below, which naturally spans both halves).
    caption_row = rows[raw_start]
    has_opposite = any(
        (cell.left >= mid - width * 0.02 if on_left else cell.right <= mid + width * 0.02)
        for cell in caption_row
        if cell is not cap_cell
    )
    has_crossing = any(
        cell.left < mid - width * 0.04 and cell.right > mid + width * 0.04
        for cell in caption_row
    )
    if not has_opposite or has_crossing:
        return rows, list(range(len(rows)))
    col_min, col_max = (
        (left - 5.0, mid + width * 0.02) if on_left else (mid - width * 0.02, right + 5.0)
    )
    filtered: list[list[Cell]] = []
    orig_indices: list[int] = []
    for idx, row in enumerate(rows):
        kept = [cell for cell in row if cell.center >= col_min and cell.center <= col_max]
        if kept:
            filtered.append(kept)
            orig_indices.append(idx)
    return filtered, orig_indices


def _row_gap(upper: list[Cell], lower: list[Cell]) -> float:
    upper_bottom = min(cell.bottom for cell in upper)
    lower_top = max(cell.top for cell in lower)
    return upper_bottom - lower_top


def _collect_below(
    rows: list[list[Cell]], start: int, caption_indices: set[int]
) -> tuple[list[list[Cell]], int]:
    """Scan table rows below a caption at ``start``."""
    data_indices: list[int] = []
    first_table_row: int | None = None
    last_data: int | None = None
    non_data_streak = 0
    for idx in range(start + 1, len(rows)):
        if idx in caption_indices:
            break
        row = rows[idx]
        if last_data is not None and _row_gap(rows[last_data], row) > 26.0:
            break
        if _is_numeric_table_row(row):
            if last_data is None and _row_gap(rows[idx - 1], row) > 38.0:
                break
            if first_table_row is None:
                # Include up to 4 header rows directly above the first numeric row.
                header_start = idx
                for back in range(idx - 1, max(start, idx - 5), -1):
                    if back in caption_indices or _is_prose_row(rows[back]):
                        break
                    if _row_gap(rows[back], rows[header_start]) > 24.0:
                        break
                    header_start = back
                first_table_row = header_start
            data_indices.append(idx)
            last_data = idx
            non_data_streak = 0
        elif last_data is not None:
            if _is_prose_row(row):
                break
            non_data_streak += 1
            if non_data_streak > 2:
                break
        else:
            # Before first data row: stop if we drift far into body text.
            if idx - start > 8 or _row_gap(rows[idx - 1], row) > 38.0:
                break
    if first_table_row is None or last_data is None:
        return [], 0
    return rows[first_table_row : last_data + 1], len(data_indices)


def _collect_above(
    rows: list[list[Cell]], start: int, caption_indices: set[int]
) -> tuple[list[list[Cell]], int]:
    """Scan table rows sitting above a caption at ``start``."""
    data_indices: list[int] = []
    first_data: int | None = None
    last_data: int | None = None
    non_data_streak = 0
    for idx in range(start - 1, -1, -1):
        if idx in caption_indices:
            break
        row = rows[idx]
        if last_data is None:
            if _row_gap(row, rows[start]) > 38.0:
                break
            if _is_numeric_table_row(row):
                last_data = idx
                first_data = idx
                data_indices.append(idx)
                non_data_streak = 0
            elif start - idx > 3 or _is_prose_row(row):
                break
        else:
            if _row_gap(row, rows[first_data if first_data is not None else last_data]) > 26.0:
                break
            if _is_numeric_table_row(row):
                first_data = idx
                data_indices.append(idx)
                non_data_streak = 0
            else:
                if _is_prose_row(row):
                    break
                non_data_streak += 1
                if non_data_streak > 3:
                    break
    if first_data is None or last_data is None:
        return [], 0
    # Include up to 4 header rows directly above the topmost numeric row.
    header_start = first_data
    for back in range(first_data - 1, max(-1, first_data - 5), -1):
        if back in caption_indices or _is_prose_row(rows[back]):
            break
        if _row_gap(rows[back], rows[header_start]) > 24.0:
            break
        header_start = back
    return rows[header_start : last_data + 1], len(data_indices)


def _table_block(
    rows: list[list[Cell]],
    label: str,
    *,
    bbox: tuple[float, float, float, float] | None = None,
    row_name: str = "",
) -> tuple[list[list[Cell]], list[Cell]] | None:
    """Locate a unique captioned table's rows (above or below the caption) and its caption row."""
    captions = _find_caption_occurrences(rows)
    matching = [(idx, cell) for idx, cell, name in captions if name.casefold() == label.casefold()]
    if len(matching) != 1:
        return None
    raw_start, cap_cell = matching[0]
    scoped_rows, orig_indices = _filter_column_rows(rows, raw_start, cap_cell, bbox)
    if raw_start not in orig_indices:
        return None
    start = orig_indices.index(raw_start)
    scoped_captions = {
        idx for idx, row in enumerate(scoped_rows) if any(caption_table_label(c.text) for c in row)
    }
    below_rows, below_count = _collect_below(scoped_rows, start, scoped_captions)
    above_rows, above_count = _collect_above(scoped_rows, start, scoped_captions)
    if below_count == 0 and above_count == 0:
        return None
    if row_name:
        wanted = _tokens(_ROW_MARKER_RE.sub("", row_name))
        in_below = any(
            wanted in (_tokens(lbl) for lbl in _row_label_candidates(row, len(row) - 1))
            for row in below_rows
            if row
        )
        in_above = any(
            wanted in (_tokens(lbl) for lbl in _row_label_candidates(row, len(row) - 1))
            for row in above_rows
            if row
        )
        if in_above and not in_below and above_count > 0:
            return above_rows, scoped_rows[start]
        if in_below and not in_above and below_count > 0:
            return below_rows, scoped_rows[start]
    if below_count > 0 and above_count == 0:
        return below_rows, scoped_rows[start]
    if above_count > 0 and below_count == 0:
        return above_rows, scoped_rows[start]
    # Both sides have numeric rows: pick the side physically closer to the caption row.
    above_gap = _row_gap(above_rows[-1], scoped_rows[start])
    below_gap = _row_gap(scoped_rows[start], below_rows[0])
    if above_count >= 2 and above_gap < below_gap - 8.0:
        return above_rows, scoped_rows[start]
    return below_rows, scoped_rows[start]


def _table_rows(rows: list[list[Cell]], label: str, row_name: str = "") -> list[list[Cell]]:
    block = _table_block(rows, label, row_name=row_name)
    if block is not None:
        return block[0]
    # Fallback for synthetic unit-test rows without y-coordinates (bottom=0, top=0).
    captions = _find_caption_occurrences(rows)
    matching = [idx for idx, _, name in captions if name.casefold() == label.casefold()]
    if len(matching) != 1:
        return []
    start = matching[0]
    end = next((idx for idx, _, _ in captions if idx > start), len(rows))
    table = rows[start + 1 : end]
    if len(captions) == 1 and row_name and not any(
        _tokens(_row_name(c)) == _tokens(row_name) for row in table for c in row[:2]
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


def _row_label_candidates(row: list[Cell], cell_index: int) -> list[str]:
    """Return candidate row labels for a data cell (handling grouped/rotated first columns)."""
    first = _row_name(row[0])
    labels: list[str] = [first] if first else []
    if cell_index >= 2 and not _VALUE.fullmatch(row[1].text):
        second = _row_name(row[1])
        if second and second not in labels:
            labels.append(second)
        if first and second and len(first) >= 2:
            combined = f"{first} {second}"
            if combined not in labels:
                labels.append(combined)
    return labels


def _primary_row_label(row: list[Cell], cell_index: int) -> str:
    first = _row_name(row[0])
    if cell_index >= 2 and not _VALUE.fullmatch(row[1].text):
        second = _row_name(row[1])
        # Prefer the inner method column when col 0 is a rotated glyph, a wrapped author-year
        # citation fragment like "(Zhang et al., 2025a)", or a merged group label.
        if second and (len(first) <= 2 or _CITATION_ONLY_RE.fullmatch(first)):
            return second
        if first and second and len(first) >= 2 and _tokens(second) == ["ours"]:
            return f"{first} {second}"
        # Multi-column tables with a leading grouping column (e.g. "Basic" / "G-Memory" in col 0
        # and the actual method name in col 1): use the specific method name in col 1.
        if (
            second
            and len(first) <= 18
            and not _CITATION_ONLY_RE.fullmatch(second)
            and ("(" in second or len(second) > len(first))
        ):
            return second
    return first


def _normalize_numeric(text: str) -> str:
    norm = unicodedata.normalize("NFKC", text)
    return re.sub(r"\s", "", norm).replace("−", "-").replace("–", "-").replace("×", "x").casefold()


def bind_cell(
    item: EvidenceItem,
    rows: list[list[Cell]],
    *,
    bbox: tuple[float, float, float, float] | None = None,
) -> str | None:
    locator = _TABLE.match(item.locator)
    row_name, separator, reading = item.observed.partition(" · ")
    metric, equals, value = reading.rpartition(" = ")
    row_name = row_name.strip()
    metric = metric.strip()
    value = unicodedata.normalize("NFKC", value.strip())
    if not locator or not separator or not equals or not _VALUE.fullmatch(value):
        return None
    block = _table_block(rows, locator[1], bbox=bbox, row_name=row_name)
    table = block[0] if block is not None else _table_rows(rows, locator[1], row_name)
    expected = _tokens(metric)
    if not expected:
        return None
    expected_row = _tokens(_ROW_MARKER_RE.sub("", row_name))
    if not expected_row:
        return None
    matches: list[str] = []
    numeric = _normalize_numeric(value)
    for index, row in enumerate(table):
        for cell_idx, cell in enumerate(row[1:], 1):
            if _normalize_numeric(cell.text) != numeric:
                continue
            row_labels = _row_label_candidates(row, cell_idx)
            matched_label = next(
                (label for label in row_labels if _tokens(label) == expected_row),
                None,
            )
            if matched_label is None:
                continue
            header = _column_for(table, index, cell)
            if header is None:
                continue
            header_index, col = header
            column = _tokens(col.text)
            if expected[-len(column) :] == column:
                group_tokens = expected[: -len(column)]
            elif expected[: len(column)] == column:
                group_tokens = expected[len(column) :]
            else:
                continue
            if metric_name := _metric_name(table, header_index, col, group_tokens=group_tokens):
                matches.append(f"{matched_label} · {metric_name} = {value}")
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
    suffix = focus[anchor.end() :].strip(" ,，、:：.。")
    # Accept the labels before the table reference in requests such as
    # "Check the EN-DE BLEU for Transformer (base model) in Table 2".
    prefix = re.split(r"[。；;]|\.\s+", focus[: anchor.start()])[-1]
    before = re.fullmatch(r"(.*?)\s+(?:in|from|of)\s+", prefix, flags=re.I)
    target = " ".join([before[1] if before else "", suffix]).strip()
    if not target or re.fullmatch(
        r"(?:of\s+)?(?:arxiv\s*:\s*|https://arxiv\.org/(?:abs|pdf)/)\d{4}\.\d{4,5}(?:v\d+)?(?:\.pdf)?",
        target,
        re.I,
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
    if len(parts) == 1:
        metrics = parts
    else:
        group_part = parts[0]
        sub_part = [tok for part in parts[1:] for tok in part]
        metrics = [*parts, sub_part, group_part + sub_part, sub_part + group_part]
    return wanted == row_tokens or any(
        wanted in (column, row_tokens + column, column + row_tokens) for column in metrics
    )


def _cell_crop_box(
    cell: Cell, bbox: tuple[float, float, float, float], *, pad_x: float = 4.0, pad_y: float = 3.0
) -> tuple[float, float, float, float]:
    left, bottom, right, top = bbox
    return (
        max(0.0, cell.left - left - pad_x),
        max(0.0, cell.bottom - bottom - pad_y),
        max(0.0, right - cell.right - pad_x),
        max(0.0, top - cell.top - pad_y),
    )


def focused_table_crop(
    body: bytes, number: int, label: str, focus: str,
) -> tuple[tuple[float, float, float, float], tuple[str, str, str]] | None:
    """Locate the unique requested cell so the visual model can transcribe its pixels."""
    loaded = _page_rows_and_bbox(body, number)
    if loaded is None:
        return None
    page_rows, bbox = loaded
    block = _table_block(page_rows, label, bbox=bbox)
    rows = block[0] if block is not None else _table_rows(page_rows, label)
    locator = f"Table {label}"
    matches: list[tuple[Cell, str, str]] = []
    for index, row in enumerate(rows):
        for cell_idx, cell in enumerate(row[1:], 1):
            if not _VALUE.fullmatch(cell.text) or not (header := _column_for(rows, index, cell)):
                continue
            metric = _metric_name(rows, *header)
            if not metric:
                continue
            for row_name in _row_label_candidates(row, cell_idx):
                item = EvidenceItem(
                    source_id="document-1",
                    page=number,
                    locator=locator,
                    observed=f"{row_name} · {metric} = {cell.text}",
                )
                if matches_table_target(item, label, focus):
                    matches.append((cell, row_name, metric))
                    break
    if len(matches) != 1:
        return None
    cell, row_name, metric = matches[0]
    return _cell_crop_box(cell, bbox, pad_x=3.0, pad_y=2.0), (locator, row_name, metric)


def _crop_from_rows(
    rows: list[list[Cell]],
    bbox: tuple[float, float, float, float],
    table: str,
) -> tuple[float, float, float, float] | None:
    left, bottom, right, top = bbox
    block = _table_block(rows, table, bbox=bbox)
    if block is None:
        return None
    table_rows, cap_row = block
    cells = [cell for row in [*table_rows, cap_row] for cell in row]
    if not cells:
        return None
    return (
        max(0.0, min(cell.left for cell in cells) - left - 5),
        max(0.0, min(cell.bottom for cell in cells) - bottom - 5),
        max(0.0, right - max(cell.right for cell in cells) - 5),
        max(0.0, top - max(cell.top for cell in cells) - 5),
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
                rot = page.get_rotation() % 360
                if rot not in (0, 90, 180, 270):
                    return None
                return _rows(page, rotation=rot), _display_bbox(page.get_bbox(), rot)
            except pdfium.PdfiumError:
                return None
            finally:
                page.close()


def table_crop(body: bytes, number: int, table: str) -> tuple[float, float, float, float] | None:
    """Find a captioned table region (above or below its caption) inside the visible page box."""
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
    labels = list(dict.fromkeys(label for _, _, label in _find_caption_occurrences(rows)))
    results: list[tuple[str, tuple[float, float, float, float]]] = []
    for label in labels:
        crop = _crop_from_rows(rows, bbox, label)
        if crop is not None:
            results.append((label, crop))
    return results


def _extract_paper_method_tokens(paper_title: str, paper_abstract: str = "") -> set[str]:
    """Extract likely proposed-method acronyms/names from title and abstract."""
    found: set[str] = set()
    head, sep, _ = (paper_title or "").partition(":")
    head_clean = head.strip()
    if sep and 2 <= len(head_clean) <= 24:
        if "-" in head_clean and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{2,20}", head_clean):
            found.add(head_clean.casefold())
        else:
            for tok in _tokens(head_clean):
                if len(tok) >= 3 and tok not in _GENERIC_TITLE_TOKENS:
                    found.add(tok)
    skip_acronyms = {"llm", "llms", "rag", "vlm", "vla", "mas", "ai"}
    for match in re.finditer(r"\b([A-Z]{2,}[A-Za-z0-9-]{1,12})\b", paper_title or ""):
        tok = match.group(1).casefold()
        if len(tok) >= 3 and tok not in _GENERIC_TITLE_TOKENS and tok not in skip_acronyms:
            found.add(tok)
    for match in _PROPOSED_METHOD_IN_ABS_RE.finditer(paper_abstract or ""):
        cand = match.group(1)
        tok = cand.casefold()
        if (
            len(tok) >= 3
            and tok not in _GENERIC_TITLE_TOKENS
            and tok not in {"llm", "llms", "rag", "vlm", "vla", "mas", "ai", "our", "this", "the"}
            and (cand.isupper() or any(c.isupper() for c in cand[1:]) or "-" in cand)
        ):
            found.add(tok)
    return found


def _row_matches_method_tokens(row: str, method_tokens: set[str]) -> bool:
    if not method_tokens:
        return False
    row_seq = _tokens(row)
    if not row_seq:
        return False
    row_toks = set(row_seq)
    for tok in method_tokens:
        if "-" not in tok:
            if tok in row_toks:
                return True
            continue
        parts = _tokens(tok)
        n = len(parts)
        if n and any(row_seq[i : i + n] == parts for i in range(len(row_seq) - n + 1)):
            return True
    return False


def _parse_numeric_value(value: str) -> tuple[Decimal | None, str]:
    cleaned = (
        unicodedata.normalize("NFKC", value.strip())
        .replace(",", "")
        .replace("−", "-")
        .replace("–", "-")
    )
    match = re.match(r"^([+\-]?\d+(?:\.\d+)?)\s*(.*)$", cleaned)
    if not match:
        return None, ""
    try:
        num = Decimal(match.group(1))
    except InvalidOperation:
        return None, ""
    tail = match.group(2).strip().casefold()
    # Strip trailing ± uncertainty while preserving unit suffix like "%", "ms", "s", "x".
    tail = re.sub(r"±\s*\d+(?:\.\d+)?", "", tail).strip()
    unit = tail.replace("×", "x")
    return num, unit


def _format_decimal_delta(delta: Decimal) -> str:
    if delta == 0:
        return "0"
    sign = "+" if delta > 0 else ""
    if delta == delta.to_integral_value():
        return f"{sign}{int(delta)}"
    rendered = format(delta.normalize(), "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return f"{sign}{rendered}"


def format_table_comparisons(
    items: list[EvidenceItem],
    *,
    paper_title: str = "",
    paper_abstract: str = "",
) -> list[dict[str, Any]]:
    """Pair verified table readings on the same (page, locator, metric) into comparisons."""
    method_tokens = _extract_paper_method_tokens(paper_title, paper_abstract)
    # Entry: (row, value, parsed_num, unit, is_ours, is_ablation)
    grouped: dict[
        tuple[int | None, str, str],
        list[tuple[str, str, Decimal | None, str, bool, bool]],
    ] = {}
    seen_entries: set[tuple[int | None, str, str, str, str]] = set()
    for item in items:
        if item.source_id == "abstract":
            continue
        row, sep, rest = item.observed.partition(" · ")
        metric, eq, value = rest.rpartition(" = ")
        if not sep or not eq:
            continue
        row_clean = row.strip()
        val_clean = value.strip()
        dedupe_key = (item.page, item.locator, metric, row_clean.casefold(), val_clean)
        if dedupe_key in seen_entries:
            continue
        seen_entries.add(dedupe_key)
        row_toks = set(_tokens(row_clean))
        is_ablation = bool(_ABLATION_ROW_RE.search(row_clean))
        has_ours = (
            "ours" in row_toks
            or "proposed" in row_toks
            or _row_matches_method_tokens(row_clean, method_tokens)
        )
        is_ours = has_ours and not is_ablation
        num, unit = _parse_numeric_value(val_clean)
        grouped.setdefault((item.page, item.locator, metric), []).append(
            (row_clean, val_clean, num, unit, is_ours, is_ablation)
        )
    comparisons: list[dict[str, Any]] = []
    for (page, locator, metric), entries in grouped.items():
        if len(entries) < 2:
            continue
        ours_list = [e for e in entries if e[4]]
        base_list = [e for e in entries if not e[4]]
        if not ours_list or not base_list:
            continue
        non_ablation_bases = [e for e in base_list if not e[5]]
        chosen_base = non_ablation_bases[0] if non_ablation_bases else base_list[0]
        ours_row, ours_val, ours_num, ours_unit, _, _ = ours_list[0]
        base_row, base_val, base_num, base_unit, _, _ = chosen_base
        delta_str = ""
        if ours_num is not None and base_num is not None and ours_unit == base_unit:
            delta_str = _format_decimal_delta(ours_num - base_num)
        page_label = f"P.{page} " if page else ""
        summary = (
            f"{page_label}{locator} · {metric}：{ours_row} = {ours_val} vs {base_row} = {base_val}"
            + (f"（差值 {delta_str}）" if delta_str else "")
        )
        comparisons.append(
            {
                "page": page,
                "locator": locator,
                "metric": metric,
                "ours_row": ours_row,
                "ours_value": ours_val,
                "baseline_row": base_row,
                "baseline_value": base_val,
                "delta": delta_str,
                "summary": summary,
            }
        )
    return comparisons


def salient_table_cell_targets(
    body: bytes,
    number: int,
    *,
    paper_title: str = "",
    paper_abstract: str = "",
    max_targets: int = 2,
    pair_baseline: bool = True,
) -> list[tuple[tuple[float, float, float, float], tuple[str, str, str]]]:
    """Locate salient visible table cells so a small VLM can blindly transcribe their pixels.

    Returns ``(cell_crop_box, (locator, row_name, metric_name))`` without leaking any cell value.
    Prioritizes the paper's proposed method ("Ours" / extracted method acronym) and, when
    ``pair_baseline=True`` and ``max_targets >= 2``, pairs it with a strong baseline cell in the
    same table & metric column for comparative verification.
    """
    loaded = _page_rows_and_bbox(body, number)
    if loaded is None:
        return []
    page_rows, bbox = loaded
    labels = list(dict.fromkeys(label for _, _, label in _find_caption_occurrences(page_rows)))
    method_tokens = _extract_paper_method_tokens(paper_title, paper_abstract)
    title_tokens = {
        tok
        for tok in _tokens(paper_title)
        if len(tok) >= 4 and tok not in _GENERIC_TITLE_TOKENS
    }
    # Each scored entry: (score, seq, crop, target_key, is_ours, is_ablation, row_idx)
    ScoredEntry = tuple[
        int, int, tuple[float, float, float, float], tuple[str, str, str], bool, bool, int
    ]
    scored: list[ScoredEntry] = []
    seq = 0
    for label in labels:
        block = _table_block(page_rows, label, bbox=bbox)
        if block is None:
            continue
        table_rows, _ = block
        locator = f"Table {label}"
        total_rows = max(1, len(table_rows))
        for row_idx, row in enumerate(table_rows):
            if not _is_numeric_table_row(row):
                continue
            for cell_idx, cell in enumerate(row[1:], 1):
                if not _VALUE.fullmatch(cell.text):
                    continue
                if (header := _column_for(table_rows, row_idx, cell)) is None:
                    continue
                metric = _metric_name(table_rows, *header)
                if not metric or not re.search(r"[A-Za-z\u4e00-\u9fff]", metric):
                    continue
                row_name = _primary_row_label(row, cell_idx)
                if (
                    not row_name
                    or not _tokens(row_name)
                    or row_name.endswith(".")
                    or _CITATION_ONLY_RE.fullmatch(row_name)
                ):
                    continue
                # Verify that an exact VLM pixel transcription will bind uniquely via bind_cell.
                probe = EvidenceItem(
                    source_id="document-1",
                    page=number,
                    locator=locator,
                    observed=f"{row_name} · {metric} = {cell.text}",
                )
                if not bind_cell(probe, page_rows, bbox=bbox):
                    continue
                target_key = (locator, row_name, metric)
                row_toks = set(_tokens(row_name))
                metric_toks = set(_tokens(metric))
                is_ablation = bool(_ABLATION_ROW_RE.search(row_name))
                method_hit = _row_matches_method_tokens(row_name, method_tokens)
                is_ours = (
                    not is_ablation
                    and (
                        "ours" in row_toks
                        or "proposed" in row_toks
                        or method_hit
                    )
                )
                score = 0
                if is_ours:
                    score += 55 if method_hit else 50
                    if "ours" in row_toks or "proposed" in row_toks:
                        score += 15
                elif is_ablation:
                    score -= 20
                elif title_tokens and (row_toks & title_tokens):
                    score += 25
                if row_idx >= int(total_rows * 0.65):
                    score += 12
                if "." in cell.text or "%" in cell.text:
                    score += 15
                if "±" in cell.text:
                    score -= 12
                if metric_toks & _PRIMARY_METRIC_TOKENS:
                    score += 12
                if metric_toks & _SETTING_METRIC_TOKENS:
                    score -= 25
                # Skip bare years or trivial 0/1 flags when real measurements exist.
                if re.fullmatch(r"(?:19|20)\d{2}", cell.text.strip()):
                    score -= 30
                if cell.text.strip() in {"0", "0.0", "1"}:
                    score -= 10
                # Prefer tighter single-number cells that are easy to OCR cleanly.
                if len(cell.text) <= 8:
                    score += 5
                crop = _cell_crop_box(cell, bbox, pad_x=4.0, pad_y=3.0)
                scored.append((score, seq, crop, target_key, is_ours, is_ablation, row_idx))
                seq += 1
    # Sort descending FIRST so higher-scoring rows (e.g. bottom Ours row) always win deduplication.
    scored.sort(key=lambda item: (-item[0], item[1]))
    deduped: list[ScoredEntry] = []
    seen_targets: set[tuple[str, str, str]] = set()
    for entry in scored:
        if entry[3] in seen_targets:
            continue
        seen_targets.add(entry[3])
        deduped.append(entry)

    picked: list[tuple[tuple[float, float, float, float], tuple[str, str, str]]] = []
    if not deduped:
        return picked

    top = deduped[0]
    picked.append((top[2], top[3]))
    seen_rows: set[tuple[str, str]] = {(top[3][0], top[3][1])}

    # When the top target is the paper's own proposed method, pair it with a clean/baseline
    # cell in the EXACT same table and metric column so 1B produces comparative evidence.
    if pair_baseline and max_targets >= 2 and top[4]:
        top_loc, top_row, top_metric = top[3]
        top_row_idx = top[6]
        same_col_baselines = [
            e
            for e in deduped[1:]
            if e[3][0] == top_loc
            and e[3][2] == top_metric
            and e[3][1] != top_row
            and not e[4]
            and not e[5]
        ]
        if same_col_baselines:
            # Prefer a baseline in the same sub-group, prioritizing Clean/No Attack or top score.
            base_kw = re.compile(r"\b(?:clean|no\s+attack|baseline|base|vanilla)\b", re.I)
            same_col_baselines.sort(
                key=lambda e: (
                    0 if abs(e[6] - top_row_idx) <= 4 else 1,
                    0 if base_kw.search(e[3][1]) else 1,
                    -e[0],
                    abs(e[6] - top_row_idx),
                )
            )
            partner = same_col_baselines[0]
            picked.append((partner[2], partner[3]))
            seen_rows.add((partner[3][0], partner[3][1]))

    for entry in deduped[1:]:
        if len(picked) >= max_targets:
            break
        key = (entry[3][0], entry[3][1])
        if key in seen_rows and len(deduped) > max_targets:
            continue
        seen_rows.add(key)
        picked.append((entry[2], entry[3]))
    return picked


def corroborate_table_cells(body: bytes, items: list[EvidenceItem]) -> list[EvidenceItem]:
    if not items:
        return []
    with PDFIUM_LOCK:
        try:
            pdf = pdfium.PdfDocument(body)
        except pdfium.PdfiumError:
            return []
        with pdf:
            layouts: dict[int, tuple[list[list[Cell]], tuple[float, float, float, float]]] = {}
            confirmed = []
            for item in items:
                if item.page is None or not 1 <= item.page <= len(pdf):
                    continue
                if item.page not in layouts:
                    page = pdf[item.page - 1]
                    try:
                        rot = page.get_rotation() % 360
                        layouts[item.page] = (
                            (_rows(page, rotation=rot), _display_bbox(page.get_bbox(), rot))
                            if rot in (0, 90, 180, 270)
                            else ([], page.get_bbox())
                        )
                    except pdfium.PdfiumError:
                        layouts[item.page] = ([], (0.0, 0.0, 0.0, 0.0))
                    finally:
                        page.close()
                page_rows, page_bbox = layouts[item.page]
                if page_rows and (observed := bind_cell(item, page_rows, bbox=page_bbox)):
                    confirmed.append(item.model_copy(update={"observed": observed}))
    return confirmed
