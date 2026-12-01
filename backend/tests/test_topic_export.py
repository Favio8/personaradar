"""Report export content, native Word structures, isolation and bounded rendering."""

from __future__ import annotations

import io
import zipfile
from copy import deepcopy
from typing import Any
from xml.etree import ElementTree as ET

import pytest
from docx import Document
from fastapi import HTTPException

from app.services import topic_export as export


def sample_report(rows: int = 4) -> dict[str, Any]:
    table = "| 方法 | 核心特点 | 适用场景 |\n| --- | --- | --- |\n"
    table += "\n".join(
        f"| 方法{i} | 结合异步事件与视觉信息，关注稳定性和证据范围。 | 运动估计与三维重建 |"
        for i in range(rows)
    )
    return {
        "topic": "事件相机与多模态三维重建：研究进展与方法比较",
        "owner_name": "科研同学",
        "created_at": "2026-10-27T00:00:00Z",
        "mode": "hybrid",
        "report": {
            "summary": (
                "事件相机以异步方式感知亮度变化。本报告比较**多模态视觉方法**，区分摘要与全文证据。"
            ),
            "sections": [
                {
                    "title": "研究背景与问题",
                    "content": (
                        "## 问题定义\n"
                        "本节介绍事件流、运动估计与三维场景重建。[1]\n"
                        "\n"
                        "1. 数据采集与标定\n"
                        "2. 多源融合与验证\n"
                        "\n"
                        "- **时间分辨率**与噪声\n"
                        "- 空间精度与鲁棒性\n"
                        "\n"
                        "> 仅有摘要时，不能据此推断未报告的实验结果。\n"
                        "\n"
                        "代码示例：`event_count += 1`。\n"
                        "\n"
                        "```python\n"
                        "for event in events:\n"
                        "    reconstruct(event)\n"
                        "```"
                    ),
                    "source_ids": [1],
                },
                {"title": "方法对比与应用边界", "content": table, "source_ids": [1, 2]},
                {
                    "title": "结论与后续研究",
                    "content": "应结合任务条件比较效果，避免跨数据集直接比较未经核对的数值。\n\n[原始资料](https://example.org/paper-1)",
                    "source_ids": [1],
                },
            ],
            "quality_review": {"scope": "基于本次收集的证据，未完成系统性文献覆盖。"},
        },
        "sources": [
            {
                "id": 1,
                "title": "事件相机视觉方法综述",
                "authors": ["研究者甲", "Researcher B"],
                "year": 2025,
                "venue": "视觉研究期刊",
                "doi": "10.1234/example.2025",
                "url": "https://example.org/paper-1",
                "evidence_note": "摘要级证据",
            },
            {
                "id": 2,
                "title": "多模态视觉工程实践",
                "url": "https://example.org/article-2",
                "citable": True,
                "evidence_note": "网页正文",
            },
        ],
        "coverage": {"gaps": ["缺少部分付费文献全文"]},
    }


def test_native_word_has_editable_tables_lists_links_and_page_fields():
    data = export.render_docx(export.snapshot(sample_report()))
    assert data.startswith(b"PK")
    doc = Document(io.BytesIO(data))
    assert len(doc.tables) == 1 and len(doc.tables[0].rows) == 5
    assert doc.tables[0].cell(4, 0).text == "方法3"
    assert any(p.style.name == "Heading 1" for p in doc.paragraphs)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = archive.read("word/document.xml").decode()
        assert "tblHeader" in xml and "numPr" in xml and "section_1" in xml
        assert "event_count += 1" in xml and "科研同学" in xml
        assert (
            "https://example.org/paper-1" in archive.read("word/_rels/document.xml.rels").decode()
        )
        assert "PAGE" in archive.read("word/footer1.xml").decode()
        ET.fromstring(xml)
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        tree = ET.fromstring(xml)
        assert all(n.get(f"{{{ns['w']}}}val") for n in tree.findall(".//w:shd", ns))
        for paragraph in tree.findall(".//w:p", ns):
            properties = paragraph.find("w:pPr", ns)
            if properties is not None:
                assert list(paragraph)[0] is properties
        settings = ET.fromstring(archive.read("word/settings.xml"))
        assert settings.find("w:zoom", ns).get(f"{{{ns['w']}}}percent") == "100"
    assert doc.sections[0].page_width.cm == pytest.approx(21, abs=0.01)


def test_untrusted_html_and_images_cannot_load_resources():
    data = sample_report()
    data["report"]["summary"] = (
        "<script>bad()</script>\n\n![网络图片](http://127.0.0.1/private)\n\n[bad](javascript:alert(1))"
    )
    html = export.pdf_html(export.snapshot(data))
    assert "<script>" not in html and "<img" not in html and 'href="javascript:' not in html
    assert "插图：网络图片" in html
    with pytest.raises(ValueError):
        export.deny_fetch("file:///etc/passwd")


def test_snapshot_preserves_sources_and_rejects_unresolved_references():
    data = sample_report()
    original = deepcopy(data)
    doc = export.snapshot(data)
    export.render_docx(doc)
    assert data == original and doc.date == "2026年10月27日"
    assert doc.notes == ["缺少部分付费文献全文", "基于本次收集的证据，未完成系统性文献覆盖。"]
    data["report"]["sections"][0]["source_ids"] = [999]
    with pytest.raises(HTTPException) as e:
        export.snapshot(data)
    assert e.value.status_code == 409


def test_bounded_concurrency_fails_without_waiting():
    export.SLOTS.acquire()
    export.SLOTS.acquire()
    try:
        with pytest.raises(HTTPException) as e:
            export.generate(export.snapshot(sample_report()), "docx")
        assert e.value.status_code == 429
    finally:
        export.SLOTS.release()
        export.SLOTS.release()


def test_filename_and_xml_controls_are_cleaned():
    data = sample_report()
    data["topic"] = "研究\x00成果 / 比较：A<B>"
    result = export.render_docx(export.snapshot(data))
    assert export.filename(data["topic"], "docx").endswith(".docx")
    assert "/" not in export.filename(data["topic"], "docx")
    with zipfile.ZipFile(io.BytesIO(result)) as archive:
        ET.fromstring(archive.read("word/document.xml"))
