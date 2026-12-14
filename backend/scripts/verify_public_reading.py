"""Compare grounded readings of Table 2 of arXiv:1706.03762, with and without its rows."""

import argparse
import io
import json
import re
import sys
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.generic import RectangleObject

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.db.models import MemberProfile, Paper  # noqa: E402
from app.services.llm_service import LlmService  # noqa: E402
from app.services.paper_decision import evaluate_paper_decision, uses_visual_followup  # noqa: E402


def table_input(path: Path, *, with_rows: bool) -> tuple[str, bytes]:
    reader = PdfReader(path)
    abstract = (reader.pages[0].extract_text() or "").split("Abstract", 1)[1]
    # The v7 title page puts the author-contribution footnote before the venue.
    abstract = re.split(
        r"\n\s*[∗*]\s*Equal contribution\b|31st Conference|1 Introduction", abstract, maxsplit=1
    )[0]
    abstract = " ".join(abstract.replace("-\n", "-").split())
    page = reader.pages[7]
    if "Table 2:" not in (page.extract_text() or ""):
        raise ValueError("Expected the published Table 2 on PDF page 8")
    # Both views retain the original source, page number and table headings.
    page.cropbox = RectangleObject((100, 667 if not with_rows else 546, 520, 726))
    output = PdfWriter()
    for source in reader.pages[:8]:
        output.add_page(source)
    stream = io.BytesIO()
    output.write(stream)
    return abstract, stream.getvalue()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path, help="Official Attention Is All You Need PDF")
    parser.add_argument("--column", choices=("EN-DE", "EN-FR"))
    args = parser.parse_args()
    settings = get_settings()
    if settings.llm_provider != "ollama":
        raise SystemExit("Configure the local Ollama models first")
    model = LlmService(settings)
    profile = MemberProfile(
        research_direction="Transformer translation quality and training cost",
        keywords=["Transformer", "BLEU"],
        negative_keywords=[],
        profile_data={},
    )
    outcomes = []
    expected = None
    target = {}
    if args.column:
        expected = {
            "EN-DE": "Transformer (base model) · BLEU / EN-DE = 27.3",
            "EN-FR": "Transformer (base model) · BLEU / EN-FR = 38.1",
        }[args.column]
        target = {
            "requested_table": "2",
            "evidence_focus": f"Table 2, Transformer (base model), {args.column} BLEU.",
        }
    for full in (True, False):
        abstract, body = table_input(args.pdf, with_rows=full)
        result = evaluate_paper_decision(
            model,
            paper=Paper(title="Attention Is All You Need", abstract=abstract),
            profile=profile,
            raw_relevance=96,
            summary_zh="评估 Transformer 的翻译质量和训练成本。",
            core_method="完全基于注意力的序列转换模型",
            key_results=["在机器翻译任务上提高 BLEU"],
            reason="与机器翻译性能研究相关",
            profile_version="public-table-comparison",
            settings=settings,
            pdf_bytes=body,
            visual_pages=[8],
            max_pdf_pages=8,
            **target,
        )
        print(json.dumps({"table_rows_visible": full, **result}, ensure_ascii=False), flush=True)
        outcomes.append(result)
    complete, hidden = outcomes
    if not (
        complete["deliverable"]
        and complete["decision"]["tier"] == "must_read"
        and any(e["page"] == 8 for e in complete["decision"]["evidence"])
        and (expected is None or expected in complete["decision"]["key_results"])
        and hidden["decision"]["tier"] != "must_read"
        and not any(e["page"] for e in hidden["decision"]["evidence"])
    ):
        raise SystemExit("Comparison did not meet the evidence and routing criteria")
    if uses_visual_followup(settings):
        steps = complete.get("visual_review", [])
        if not (
            len(steps) == 2
            and steps[0].get("target_page") == 8
            and steps[1].get("outcome") == "confirmed"
            and hidden.get("visual_review")
        ):
            raise SystemExit("Comparison did not exercise the bounded visual follow-up")


if __name__ == "__main__":
    main()
