"""Report snapshots rendered as editable Word and typeset PDF; no external fetching."""

from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass
from datetime import datetime
from html import escape
from pathlib import Path
from threading import BoundedSemaphore
from typing import Any, Literal
from zoneinfo import ZoneInfo

from docx import Document
from docx.document import Document as WordDocument
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from docx.text.paragraph import Paragraph
from docx.text.run import Run
from fastapi import HTTPException
from markdown_it import MarkdownIt
from markdown_it.token import Token
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from app.core.config import get_settings
from app.services.safe_http import safe_article_url

ExportFormat = Literal["pdf", "docx"]
SLOTS = BoundedSemaphore(2)
TEAL = "0F625C"
BODY_FONT = "Noto Serif CJK SC"
HEADING_FONT = "Noto Sans CJK SC"
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def clean(value: Any) -> str:
    return CONTROL.sub("", str(value or ""))


def image_description(renderer: Any, tokens: list[Token], i: int, options: Any, env: Any) -> str:
    return '<span class="image-note">[插图：' + escape(tokens[i].content) + "]</span>"


def markdown() -> MarkdownIt:
    parser = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
    # Reports keep image descriptions, never dereference arbitrary image/file URLs.
    parser.add_render_rule("image", image_description)
    return parser


@dataclass(frozen=True)
class ReportDocument:
    title: str
    author: str
    date: str
    mode: str
    summary: str
    sections: list[dict[str, Any]]
    references: list[dict[str, Any]]
    notes: list[str]


def snapshot(data: dict[str, Any]) -> ReportDocument:
    body = data.get("report") or {}
    if not body.get("summary") or not body.get("sections"):
        raise HTTPException(409, "报告正文尚未就绪，暂不能导出")
    references = [dict(s) for s in data.get("sources") or []]
    known = {s.get("id") for s in references}
    if any(type(s.get("id")) is not int for s in references) or len(known) != len(references):
        raise HTTPException(409, "报告来源编号异常，请重新生成报告")
    sections = [dict(s) for s in body["sections"]]
    if any(not set(s.get("source_ids") or []).issubset(known) for s in sections):
        raise HTTPException(409, "报告引用不完整，请重新生成报告")
    total = sum(len(clean(s.get("content"))) for s in sections) + len(clean(body["summary"]))
    if total > 200000 or len(sections) > 50 or len(references) > 200:
        raise HTTPException(413, "报告过长，暂不支持一次导出")
    cells = 0
    for text in [clean(body["summary"]), *[clean(s.get("content")) for s in sections]]:
        tokens = markdown().parse(text)
        columns = 0
        for token in tokens:
            if token.type == "tr_open":
                columns = 0
            elif token.type in {"td_open", "th_open"}:
                cells += 1
                columns += 1
                if columns > 12 or cells > 6000:
                    raise HTTPException(413, "报告表格过大，暂不能导出")
    date = datetime.fromisoformat(str(data["created_at"]).replace("Z", "+00:00"))
    if date.tzinfo is None:
        date = date.replace(tzinfo=ZoneInfo("UTC"))
    notes = [clean(n) for n in (data.get("coverage") or {}).get("gaps", [])]
    notes.extend(clean(n) for n in data.get("warnings") or [])
    review = body.get("quality_review") or {}
    if review.get("scope"):
        notes.append(clean(review["scope"]))
    return ReportDocument(
        title=clean(data["topic"]),
        author=clean(data.get("owner_name")),
        date=date.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y年%m月%d日"),
        mode={"academic": "学术综述", "hybrid": "学术与实时调研"}.get(
            str(data.get("mode")), "主题调研"
        ),
        summary=clean(body["summary"]),
        sections=sections,
        references=references,
        notes=list(dict.fromkeys(notes)),
    )


def limit_export(actor: str) -> None:
    client = Redis.from_url(
        get_settings().redis_url,
        socket_connect_timeout=1,
        socket_timeout=2,
        retry=Retry(NoBackoff(), 0),
    )
    key = "topic-export:" + hashlib.sha256(actor.encode()).hexdigest()
    key += datetime.now(ZoneInfo("Asia/Shanghai")).strftime(":%Y%m%d%H%M")
    try:
        with client.pipeline() as pipeline:
            pipeline.incr(key)
            pipeline.expire(key, 120)
            count, _ = pipeline.execute()
        if int(count) > 10:
            raise HTTPException(429, "导出过于频繁，请稍后再试")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "导出限流服务暂不可用，请稍后再试") from exc
    finally:
        client.close()


def filename(title: str, format: ExportFormat) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", clean(title)).strip(". ")[:100]
    return f"{name or '主题报告'}.{format}"


def reference_lines(source: dict[str, Any]) -> tuple[str, str, str]:
    label = f"[{source['id']}] {clean(source.get('title') or '未命名资料')}"
    authors = source.get("authors") or []
    details = [
        "、".join(clean(a) for a in authors) if isinstance(authors, list) else clean(authors)
    ]
    details += [
        clean(source.get("venue")),
        clean(source.get("year") or source.get("published_at")),
        clean(source.get("doi")),
    ]
    if source.get("citable") is False:
        details.append("发现记录，未用于正文引用")
    evidence = clean(
        source.get("evidence_note") or source.get("evidence_level") or source.get("evidence")
    )
    if evidence:
        details.append(evidence)
    url = (
        safe_article_url(clean(source.get("original_url")))
        or safe_article_url(clean(source.get("url")))
        or ""
    )
    return label, " · ".join(x for x in details if x), url


def pdf_html(doc: ReportDocument) -> str:
    parser = markdown()
    toc = "".join(
        f'<li><a href="#section-{i}">{i:02d}　{escape(clean(s["title"]))}</a></li>'
        for i, s in enumerate(doc.sections, 1)
    )
    sections = []
    for i, section in enumerate(doc.sections, 1):
        refs = " ".join(
            f'<a href="#ref-{sid}">[{sid}]</a>' for sid in section.get("source_ids", [])
        )
        sections.append(
            f'<section><h1 id="section-{i}"><span>{i:02d}</span> '
            + escape(clean(section["title"]))
            + "</h1>"
            + str(parser.render(clean(section["content"])))
            + f'<p class="section-refs">参考资料：{refs}</p></section>'
        )
    references = []
    for source in doc.references:
        title, detail, url = reference_lines(source)
        references.append(
            f'<div class="reference" id="ref-{source["id"]}"><p><b>{escape(title)}</b></p>'
            + (f'<p class="reference-meta">{escape(detail)}</p>' if detail else "")
            + (
                f'<p class="reference-url"><a href="{escape(url, quote=True)}">'
                + escape(url)
                + "</a></p>"
                if url
                else ""
            )
            + "</div>"
        )
    notes = "".join(f"<p>{escape(n)}</p>" for n in doc.notes)
    css = Path(__file__).with_name("topic_export.css").read_text(encoding="utf-8")
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        f"<title>{escape(doc.title)}</title><style>{css}</style></head><body>"
        '<header class="report-title"><div class="eyebrow">科研雷达 · RESEARCH REPORT</div>'
        f'<h1>{escape(doc.title)}</h1><p class="metadata">{escape(doc.mode)}　/　'
        f"{escape(doc.author)}　/　{doc.date}</p></header>"
        '<section class="abstract"><h2>调研摘要</h2>'
        + str(parser.render(doc.summary))
        + "</section>"
        '<nav class="contents"><h2>内容导航</h2><ol>'
        + toc
        + "</ol></nav>"
        + "".join(sections)
        + (f'<aside class="notes"><h2>阅读说明与覆盖范围</h2>{notes}</aside>' if notes else "")
        + '<section class="references"><h1>参考资料</h1>'
        + "".join(references)
        + "</section>"
        + "</body></html>"
    )


def deny_fetch(url: str, *args: Any, **kwargs: Any) -> Any:
    raise ValueError("Export rendering cannot access external resources")


def render_pdf(doc: ReportDocument) -> bytes:
    from weasyprint import HTML  # type: ignore[import-untyped]

    return bytes(HTML(string=pdf_html(doc), url_fetcher=deny_fetch).write_pdf())


def element(tag: str, **attrs: Any) -> Any:
    node = OxmlElement("w:" + tag)
    for key, value in attrs.items():
        node.set(qn("w:" + key), str(value))
    return node


def inline(paragraph: Paragraph, tokens: list[Token]) -> None:
    bold = italic = False
    link: str | None = None
    for token in tokens:
        if token.type in {"strong_open", "strong_close"}:
            bold = token.type.endswith("open")
        elif token.type in {"em_open", "em_close"}:
            italic = token.type.endswith("open")
        elif token.type == "link_open":
            link = safe_article_url(str(token.attrGet("href") or ""))
        elif token.type == "link_close":
            link = None
        elif token.type in {"text", "code_inline", "softbreak", "hardbreak", "image"}:
            text = "\n" if token.type in {"softbreak", "hardbreak"} else clean(token.content)
            if token.type == "image":
                text = f"[插图：{text}]"
            if link:
                from docx.opc.constants import RELATIONSHIP_TYPE as RT

                hyperlink = OxmlElement("w:hyperlink")
                hyperlink.set(
                    qn("r:id"), paragraph.part.relate_to(link, RT.HYPERLINK, is_external=True)
                )
                node = element("r")
                hyperlink.append(node)
                paragraph._p.append(hyperlink)
                run = Run(node, paragraph)
                run.text = text
                run.font.color.rgb = RGBColor.from_string(TEAL)
                run.underline = True
            else:
                run = paragraph.add_run(text)
            run.bold = True if bold else None
            run.italic = True if italic else None
            if token.type == "code_inline":
                run.font.name = "Consolas"
                run.font.size = Pt(9)


def numbering(doc: WordDocument, ordered: bool, start: int, depth: int) -> int:
    root = doc.part.numbering_part.element
    abstract_id = (
        max(int(n.get(qn("w:abstractNumId"))) for n in root.findall(qn("w:abstractNum"))) + 1
    )
    abstract = element("abstractNum", abstractNumId=abstract_id)
    level = element("lvl", ilvl=0)
    for node in [
        element("start", val=start),
        element("numFmt", val="decimal" if ordered else "bullet"),
        element("lvlText", val="%1." if ordered else "•"),
    ]:
        level.append(node)
    properties = element("pPr")
    properties.append(element("ind", left=360 * (depth + 1), hanging=240))
    level.append(properties)
    abstract.append(level)
    root.insert_element_before(abstract, "w:num", "w:numIdMacAtCleanup")
    num = root.add_num(abstract_id)
    return int(num.numId)


def word_table(doc: WordDocument, tokens: list[Token]) -> None:
    rows: list[list[list[Token]]] = []
    for token in tokens:
        if token.type == "tr_open":
            rows.append([])
        elif token.type == "inline" and rows:
            rows[-1].append(token.children or [])
    if not rows:
        return
    columns = max(len(row) for row in rows)
    if columns > 12 or sum(len(row) for row in rows) > 6000:
        raise HTTPException(413, "报告表格过大，暂不能导出")
    table = doc.add_table(rows=0, cols=columns)
    table.autofit = False
    table.style = "Table Grid"
    borders = element("tblBorders")
    for edge in ["top", "left", "bottom", "right", "insideH", "insideV"]:
        borders.append(element(edge, val="single", sz=4, color="D6E0DA"))
    table._tbl.tblPr.insert_element_before(
        borders,
        "w:shd",
        "w:tblLayout",
        "w:tblCellMar",
        "w:tblLook",
        "w:tblCaption",
        "w:tblDescription",
        "w:tblPrChange",
    )
    width = Cm(17.4) // columns
    for column in table.columns:
        column.width = width
    for index, row in enumerate(rows):
        cells = table.add_row().cells
        if sum(len(t.content) for cell in row for t in cell) < 900:
            table.rows[-1]._tr.get_or_add_trPr().append(element("cantSplit"))
        if index == 0:
            table.rows[-1]._tr.get_or_add_trPr().append(element("tblHeader"))
        for j, cell in enumerate(cells):
            cell.width = width
            properties = cell._tc.get_or_add_tcPr()
            properties.append(
                element(
                    "shd",
                    val="clear",
                    fill="E8F1EF" if index == 0 else "F7FAF9" if index % 2 == 0 else "FFFFFF",
                )
            )
            paragraph = cell.paragraphs[0]
            paragraph.style = "Export Table" if columns <= 6 else "Export Wide Table"
            paragraph.paragraph_format.space_after = Pt(5)
            paragraph.paragraph_format.space_before = Pt(5)
            paragraph.paragraph_format.line_spacing = 1.35
            if j < len(row):
                inline(paragraph, row[j])
            for run in paragraph.runs:
                run.font.size = Pt(9 if columns <= 6 else 8)
                if index == 0:
                    run.bold = True
    doc.add_paragraph().paragraph_format.space_after = Pt(0)


def word_markdown(doc: WordDocument, text: str) -> None:
    tokens = markdown().parse(clean(text))
    lists: list[int] = []
    list_item = False
    quote = 0
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token.type == "table_open":
            end = next(j for j in range(i + 1, len(tokens)) if tokens[j].type == "table_close")
            word_table(doc, tokens[i:end])
            i = end
        elif token.type in {"bullet_list_open", "ordered_list_open"}:
            lists.append(
                numbering(
                    doc,
                    token.type.startswith("ordered"),
                    int(token.attrGet("start") or 1),
                    len(lists),
                )
            )
        elif token.type in {"bullet_list_close", "ordered_list_close"}:
            lists.pop()
        elif token.type == "list_item_open":
            list_item = True
        elif token.type == "blockquote_open":
            quote += 1
        elif token.type == "blockquote_close":
            quote -= 1
        elif token.type in {"heading_open", "paragraph_open"}:
            following = tokens[i + 1]
            if token.type == "heading_open":
                paragraph = doc.add_heading(level=min(3, int(token.tag[1:]) + 1))
            else:
                paragraph = doc.add_paragraph(style="Quote" if quote else "Body Text")
                if lists and list_item:
                    properties = paragraph._p.get_or_add_pPr()
                    num = element("numPr")
                    num.append(element("ilvl", val=0))
                    num.append(element("numId", val=lists[-1]))
                    properties.append(num)
                    list_item = False
            if following.type == "inline":
                inline(paragraph, following.children or [])
        elif token.type in {"fence", "code_block"}:
            paragraph = doc.add_paragraph(clean(token.content).rstrip(), style="Export Code")
            paragraph._p.get_or_add_pPr().append(element("shd", val="clear", fill="F2F5F4"))
        elif token.type == "hr":
            paragraph = doc.add_paragraph()
            borders = element("pBdr")
            borders.append(element("bottom", val="single", sz=4, color="DAE4DF"))
            paragraph._p.get_or_add_pPr().append(borders)
        i += 1


def render_docx(report: ReportDocument) -> bytes:
    from docx.enum.style import WD_STYLE_TYPE
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    doc = Document()
    zoom = doc.settings.element.find(qn("w:zoom"))
    if zoom is not None:
        zoom.set(qn("w:percent"), "100")
    page = doc.sections[0]
    page.page_width, page.page_height = Cm(21), Cm(29.7)
    page.top_margin, page.bottom_margin = Cm(2.1), Cm(2)
    page.left_margin = page.right_margin = Cm(1.8)
    page.header_distance = page.footer_distance = Cm(1)
    for name in ["Normal", "Body Text", "Quote", "Heading 1", "Heading 2", "Heading 3", "Title"]:
        style = doc.styles[name]
        style.font.name = (
            HEADING_FONT if name.startswith("Heading") or name == "Title" else BODY_FONT
        )
        style.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), style.font.name)
        style.font.size = Pt(11)
        style.font.color.rgb = RGBColor.from_string("24352F")
        style.paragraph_format.line_spacing = 1.65
        style.paragraph_format.space_after = Pt(9)
        style.paragraph_format.widow_control = True
        if name.startswith("Heading"):
            style.font.color.rgb = RGBColor.from_string(TEAL)
            style.font.size = Pt({"Heading 1": 17, "Heading 2": 13, "Heading 3": 11}[name])
            style.font.bold = True
            style.paragraph_format.space_before = Pt(20)
            style.paragraph_format.keep_with_next = True
    code = doc.styles.add_style("Export Code", WD_STYLE_TYPE.PARAGRAPH)
    code.font.name, code.font.size = "Consolas", Pt(9)
    code.paragraph_format.line_spacing = 1.25
    for name, size in [("Export Table", 9), ("Export Wide Table", 8)]:
        style = doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
        style.base_style = doc.styles["Normal"]
        style.font.size = Pt(size)
    doc.styles["Title"].font.size = Pt(26)
    doc.styles["Title"].font.color.rgb = RGBColor.from_string(TEAL)
    doc.styles["Title"].paragraph_format.space_after = Pt(14)
    subtitle = doc.styles["Subtitle"]
    subtitle.font.name, subtitle.font.size = HEADING_FONT, Pt(8)
    subtitle.font.color.rgb = RGBColor.from_string("718079")
    subtitle.font.italic = False
    header = page.header.paragraphs[0]
    header.text = "科研雷达  /  主题调研报告"
    header.runs[0].font.size = Pt(8)
    header.runs[0].font.color.rgb = RGBColor(112, 128, 121)
    footer = page.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer.add_run("- ")
    footer._p.append(element("fldSimple", instr="PAGE"))
    footer.add_run(" -")
    doc.add_paragraph("RESEARCH REPORT", style="Subtitle")
    title_paragraph = doc.add_paragraph(report.title, style="Title")
    borders = element("pBdr")
    borders.append(element("bottom", val="single", sz=12, color=TEAL, space=12))
    title_paragraph._p.get_or_add_pPr().append(borders)
    meta = doc.add_paragraph(f"{report.mode}  /  {report.author}  /  {report.date}")
    meta.paragraph_format.space_after = Pt(22)
    doc.add_heading("调研摘要", 1)
    word_markdown(doc, report.summary)
    doc.add_heading("内容导航", 2)
    for i, section in enumerate(report.sections, 1):
        paragraph = doc.add_paragraph()
        hyperlink = element("hyperlink", anchor=f"section_{i}")
        node = element("r")
        hyperlink.append(node)
        paragraph._p.append(hyperlink)
        run = Run(node, paragraph)
        run.text = f"{i:02d}　{clean(section['title'])}"
        run.font.color.rgb = RGBColor.from_string(TEAL)
    for i, section in enumerate(report.sections, 1):
        heading = doc.add_heading(f"{i:02d}　{clean(section['title'])}", 1)
        heading._p.insert(
            1 if heading._p.pPr is not None else 0,
            element("bookmarkStart", id=i, name=f"section_{i}"),
        )
        heading._p.append(element("bookmarkEnd", id=i))
        word_markdown(doc, clean(section["content"]))
        refs = doc.add_paragraph("参考资料：")
        refs.paragraph_format.space_after = Pt(14)
        for sid in section.get("source_ids") or []:
            source = next(s for s in report.references if s["id"] == sid)
            link = reference_lines(source)[2]
            inline(
                refs,
                [
                    Token("link_open", "a", 1, attrs={"href": link}),
                    Token("text", "", 0, content=f"[{sid}] "),
                    Token("link_close", "a", -1),
                ],
            )
    if report.notes:
        doc.add_heading("阅读说明与覆盖范围", 1)
        for note in report.notes:
            doc.add_paragraph(note)
    doc.add_heading("参考资料", 1)
    for source in report.references:
        title, detail, url = reference_lines(source)
        paragraph = doc.add_paragraph()
        paragraph.add_run(title).bold = True
        paragraph.paragraph_format.keep_with_next = True
        if detail:
            doc.add_paragraph(detail).paragraph_format.space_after = Pt(3)
        if url:
            paragraph = doc.add_paragraph()
            inline(
                paragraph,
                [
                    Token("link_open", "a", 1, attrs={"href": url}),
                    Token("text", "", 0, content=url),
                    Token("link_close", "a", -1),
                ],
            )
    doc.core_properties.title, doc.core_properties.author = report.title, report.author
    output = io.BytesIO()
    doc.save(output)
    return output.getvalue()


def generate(report: ReportDocument, format: ExportFormat) -> bytes:
    if not SLOTS.acquire(blocking=False):
        raise HTTPException(429, "当前导出任务较多，请稍后重试")
    try:
        return render_pdf(report) if format == "pdf" else render_docx(report)
    finally:
        SLOTS.release()
