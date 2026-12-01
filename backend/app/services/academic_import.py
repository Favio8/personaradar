"""Parse bibliographic exports (RIS/BibTeX/CSV) for the academic P0 path.

No network access happens here.  The parsed records travel with the create
request in ``academic.imported_documents`` so CNKI can stay manual-only until
the library grants a machine-readable licence.
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import PurePath
from typing import Any

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_RECORDS = 1000

_HEADER_ALIASES = {
    "title": {"title", "题名", "篇名", "文献题名", "article title"},
    "authors": {"author", "authors", "作者"},
    "year": {"year", "年份", "年", "出版年"},
    "venue": {"venue", "journal", "source", "期刊", "来源", "出版物", "刊名"},
    "doi": {"doi", "digital object identifier"},
    "abstract": {"abstract", "summary", "摘要"},
    "url": {"url", "link", "链接", "网址"},
    "keywords": {"keywords", "keyword", "关键词"},
    "doc_type": {"type", "document type", "文献类型"},
}


class AcademicImportError(ValueError):
    pass


def parse_academic_file(
    filename: str | None, content: bytes
) -> tuple[str, list[dict[str, Any]], list[str]]:
    if not content:
        raise AcademicImportError("文件为空")
    if len(content) > MAX_FILE_BYTES:
        raise AcademicImportError("文件超过 10MB 上限")
    text = _decode(content)
    suffix = PurePath(filename or "").suffix.lower()
    if suffix == ".ris" or re.search(r"(?m)^TY  - ", text):
        records = _parse_ris(text)
        fmt = "ris"
    elif suffix in {".bib", ".bibtex"} or re.search(r"(?m)^@\w+\s*[{(]", text):
        records = _parse_bibtex(text)
        fmt = "bibtex"
    else:
        records = _parse_delimited(text)
        fmt = "csv"
    source = "manual"  # A filename does not verify database provenance.
    items, errors = _normalize(records, source=source)
    if not items:
        raise AcademicImportError("未解析到有效题录；请检查文件格式或标题列")
    return fmt, items, errors


def _decode(content: bytes) -> str:
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise AcademicImportError("无法识别文件编码，请使用 UTF-8 或 GB18030")


def _looks_like_cnki(filename: str | None) -> bool:
    value = (filename or "").lower()
    return "cnki" in value or "知网" in value


def _clean(value: object) -> str:
    text = str(value or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    return re.sub(r"\s+", " ", text).strip()


def _year(value: object) -> int | None:
    match = re.search(r"(19|20)\d{2}", str(value or ""))
    if not match:
        return None
    year = int(match.group(0))
    return year if 1900 <= year <= 2100 else None


def _doi(value: object) -> str | None:
    text = _clean(value)
    match = re.search(r"10\.\d{4,9}/[^\s\"<>]+", text)
    return match.group(0).rstrip(".,;") if match else None


def _split_authors(value: object) -> list[str]:
    if isinstance(value, list):
        return [item for item in (_clean(part) for part in value) if item][:30]
    text = _clean(value)
    if not text:
        return []
    parts = re.split(r"\s*;\s*|\s+and\s+", text)
    return [item for item in (part.strip() for part in parts) if item][:30]


def _split_keywords(value: object) -> list[str]:
    if isinstance(value, list):
        return [item for item in (_clean(part) for part in value) if item][:20]
    text = _clean(value)
    if not text:
        return []
    parts = re.split(r"\s*[;；,，、]\s*", text)
    return [item for item in (part.strip() for part in parts) if item][:20]


def _doc_type(value: object) -> str | None:
    text = _clean(value).lower()
    if not text:
        return None
    if any(key in text for key in ("jour", "article", "期刊")):
        return "journal"
    if any(key in text for key in ("conf", "meeting", "会议")):
        return "conference"
    if any(key in text for key in ("thes", "dissertation", "学位", "博士", "硕士")):
        return "dissertation"
    if any(key in text for key in ("book", "图书", "专著")):
        return "book"
    if any(key in text for key in ("report", "报告")):
        return "report"
    return text[:30]


def _parse_ris(text: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    current: dict[str, list[str]] = {}
    last_tag: str | None = None
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        if not line.strip():
            continue
        match = re.match(r"^([A-Z0-9]{2})  -(?: (.*))?$", line)
        if match:
            tag, value = match.group(1), (match.group(2) or "").strip()
            if tag == "ER":
                if current:
                    records.append(current)
                    current = {}
                last_tag = None
                continue
            current.setdefault(tag, []).append(value)
            last_tag = tag
        elif last_tag and line.startswith((" ", "\t")):
            current[last_tag][-1] = f"{current[last_tag][-1]} {line.strip()}".strip()
    if current:
        records.append(current)
    rows = []
    for record in records:
        rows.append(
            {
                "title": _first(record, "TI", "T1"),
                "authors": record.get("AU", []) + record.get("A1", []),
                "year": _first(record, "PY", "Y1"),
                "venue": _first(record, "JO", "JF", "JA", "T2"),
                "doi": _first(record, "DO"),
                "abstract": _first(record, "AB", "N2"),
                "url": _first(record, "UR", "L2"),
                "keywords": record.get("KW", []),
                "doc_type": _first(record, "TY"),
            }
        )
    return rows


def _first(record: dict[str, list[str]], *tags: str) -> str:
    for tag in tags:
        values = record.get(tag) or []
        if values and values[0].strip():
            return values[0].strip()
    return ""


def _parse_bibtex(text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    position = 0
    while True:
        at = text.find("@", position)
        if at < 0:
            break
        open_pos = min(
            (pos for pos in (text.find("{", at), text.find("(", at)) if pos >= 0),
            default=-1,
        )
        if open_pos < 0:
            break
        close_pos = _matching(text, open_pos)
        if close_pos < 0:
            break
        block = text[open_pos + 1 : close_pos]
        position = close_pos + 1
        comma = block.find(",")
        if comma < 0:
            continue
        entry_type = block[:comma].strip().lower()
        fields = _bib_fields(block[comma + 1 :])
        if not fields.get("title"):
            continue
        rows.append(
            {
                "title": fields.get("title", ""),
                "authors": fields.get("author", ""),
                "year": fields.get("year", ""),
                "venue": fields.get("journal")
                or fields.get("booktitle")
                or fields.get("publisher", ""),
                "doi": fields.get("doi", ""),
                "abstract": fields.get("abstract", ""),
                "url": fields.get("url", ""),
                "keywords": fields.get("keywords", ""),
                "doc_type": entry_type,
            }
        )
    return rows


def _matching(text: str, open_pos: int) -> int:
    opener = text[open_pos]
    closer = "}" if opener == "{" else ")"
    depth = 0
    for index in range(open_pos, len(text)):
        char = text[index]
        if char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if depth == 0:
                return index
    return -1


def _bib_fields(body: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    position = 0
    while position < len(body):
        match = re.search(r"(\w+)\s*=\s*", body[position:])
        if not match:
            break
        key = match.group(1).lower()
        value_start = position + match.end()
        if value_start >= len(body):
            break
        char = body[value_start]
        if char in "{":
            end = _matching(body, value_start)
            if end < 0:
                break
            value = body[value_start + 1 : end]
            position = end + 1
        elif char == '"':
            end = body.find('"', value_start + 1)
            if end < 0:
                break
            value = body[value_start + 1 : end]
            position = end + 1
        else:
            end = body.find(",", value_start)
            end = len(body) if end < 0 else end
            value = body[value_start:end]
            position = end
        fields[key] = _clean(value.replace("{", "").replace("}", ""))
        while position < len(body) and body[position] in ", \n\t\r":
            position += 1
    return fields


def _parse_delimited(text: str) -> list[dict[str, Any]]:
    first_line = text.splitlines()[0] if text.splitlines() else ""
    delimiter = "\t" if "\t" in first_line else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    if not reader.fieldnames:
        return []
    mapping: dict[str, str] = {}
    for header in reader.fieldnames:
        key = header.strip().lower().lstrip("\ufeff")
        for canonical, aliases in _HEADER_ALIASES.items():
            if key in aliases:
                mapping[header] = canonical
                break
    rows = []
    for raw in reader:
        row = {mapping[key]: value for key, value in raw.items() if key in mapping}
        if not row.get("title"):
            continue
        rows.append(row)
    return rows


def _normalize(
    rows: list[dict[str, Any]], *, source: str
) -> tuple[list[dict[str, Any]], list[str]]:
    items: list[dict[str, Any]] = []
    errors: list[str] = []
    seen: set[str] = set()
    for index, row in enumerate(rows[:MAX_RECORDS], 1):
        title = _clean(row.get("title"))[:500]
        if not title:
            errors.append(f"第 {index} 条缺少标题，已跳过")
            continue
        year = _year(row.get("year"))
        doi = _doi(row.get("doi"))
        dedupe = (doi or _title_key(title, year)).lower()
        if dedupe in seen:
            continue
        seen.add(dedupe)
        items.append(
            {
                "title": title,
                "authors": _split_authors(row.get("authors")),
                "year": year,
                "venue": _clean(row.get("venue"))[:300] or None,
                "doi": doi,
                "abstract": _clean(row.get("abstract"))[:8000] or None,
                "url": _clean(row.get("url"))[:1000] or None,
                "keywords": _split_keywords(row.get("keywords")),
                "doc_type": _doc_type(row.get("doc_type")),
                "source": source,
            }
        )
    if len(rows) > MAX_RECORDS:
        errors.append(f"超过 {MAX_RECORDS} 条，仅解析前 {MAX_RECORDS} 条")
    return items, errors


def _title_key(title: str, year: int | None) -> str:
    normalized = re.sub(r"[^\w\u4e00-\u9fff]+", "", title.lower())
    return f"{normalized}:{year or ''}"
