"""Reproduce the competition evidence using synthetic inputs and the application services."""

# ruff: noqa: E402 -- allow direct execution from an uninstalled backend checkout.
import argparse
import base64
import ctypes
import io
import json
import platform
import sys
import time
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx
import pytest
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from redis.exceptions import RedisError

from app.core.config import Settings, get_settings
from app.db.models import MemberProfile, Paper
from app.schemas.llm import MemberContext
from app.services.arxiv_service import ArxivPaper
from app.services.llm_service import LlmService, LlmUnavailableError, probe_ollama_readiness
from app.services.paper_decision import evaluate_paper_decision
from app.services.pipeline import PipelineService
from app.services.sources.base import PaperCandidate
from app.services.zotero_client import ZoteroClient, ZoteroClientError


def peak_rss():
    if sys.platform != "win32":
        import resource

        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (
            1 if sys.platform == "darwin" else 1024
        )

    class Counters(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_uint32), ("faults", ctypes.c_uint32)] + [
            (field, ctypes.c_size_t)
            for field in (
                "peak_working_set",
                "working_set",
                "peak_paged",
                "paged",
                "peak_nonpaged",
                "nonpaged",
                "pagefile",
                "peak_pagefile",
            )
        ]

    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    if not ctypes.windll.psapi.GetProcessMemoryInfo(
        ctypes.c_void_p(-1), ctypes.byref(counters), counters.cb
    ):
        raise ctypes.WinError()
    return counters.peak_working_set


GOALS = {
    "Search in PubMed for clinical PET imaging.": "pubmed",
    "Start with arXiv. Find recent research on event camera reconstruction.": "arxiv",
}


def goal_routes(settings, live):
    llm = LlmService(settings) if live else Mock(spec=LlmService)
    if not live:

        def response(system, prompt, **kwargs):
            goal = json.loads(prompt)["goal"]
            return dict(
                queries=[goal], sources=[GOALS[goal]], lookback_days=30, rationale="按领域选源"
            )

        llm._json_completion.side_effect = response
    records = []
    for goal, expected in GOALS.items():
        plan = LlmService.plan_goal_search(llm, goal, {}, single_source=True)
        model = llm.last_call_metadata.get("model") if live else None
        service = PipelineService(Mock(), settings, llm_service=llm)
        if not live:
            service._arxiv = Mock()
            service._arxiv.search.return_value = [
                ArxivPaper("synthetic", goal, goal, [], "", None, [], datetime.now(UTC), {})
            ]
            service._sources = {"pubmed": Mock()}
            service._sources["pubmed"].search_window.return_value = [
                PaperCandidate("pubmed", "synthetic", goal, [], goal, "")
            ]
        topics = ["PET", "positron emission tomography"] if expected == "pubmed" else [
            "event camera", "event cameras", "event-based vision", "event-based camera",
        ]
        context = MemberContext(
            member_profile_id=1, open_id="", research_direction=goal, keywords=topics,
        )
        discovery = service._discover_from_goal_plan(plan, [context], 3, goal=goal)
        called = discovery.source.removeprefix("goal_plan:").split(",")
        failed_sources = list(discovery.failed_sources)
        records.append(dict(
            goal=goal, plan=plan.model_dump(), executed_sources=called, model=model,
            expected_source=expected, candidates=len(discovery.candidates),
            failed_sources=failed_sources,
            search_steps=discovery.search_steps,
            candidate_sources=sorted({candidate.source for candidate in discovery.candidates}),
            confirmed=called[0] == expected and bool(discovery.candidates),
        ))
    if set(records[0]["executed_sources"]) == set(records[1]["executed_sources"]):
        for record in records:
            record["confirmed"] = False
    return records


def example_paper():
    return Paper(
        id=1,
        source="demo",
        external_id="synthetic-latency-v1",
        url="https://example.invalid/personaradar/demo-latency-v1",
        title="Synthetic event camera latency benchmark",
        abstract="Synthetic event-camera reconstruction reduced latency from 16 ms to 8 ms.",
        authors=["PersonaRadar Demo"],
        categories=["Event cameras"],
        published_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def demo_pdf(full):
    writer = PdfWriter()
    for _ in range(8):
        page = writer.add_blank_page(width=500, height=250)
    if full:
        name = NameObject
        page[name("/Resources")] = DictionaryObject({
            name("/Font"): DictionaryObject({
                name("/F1"): DictionaryObject({
                    name("/Type"): name("/Font"),
                    name("/Subtype"): name("/Type1"),
                    name("/BaseFont"): name("/Helvetica"),
                }),
            }),
        })
        content = DecodedStreamObject()
        content.set_data(
            b"BT /F1 16 Tf 30 215 Td (Table 2. Reconstruction Latency) Tj "
            b"1 0 0 1 30 185 Tm (Method) Tj 1 0 0 1 225 185 Tm (Latency) Tj "
            b"1 0 0 1 30 155 Tm (Baseline) Tj 1 0 0 1 225 155 Tm (16 ms) Tj "
            b"1 0 0 1 30 125 Tm (Proposed) Tj 1 0 0 1 225 125 Tm (8 ms) Tj ET"
        )
        page.replace_contents(content)
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


def visual_pair(settings, live):
    paper = example_paper()
    profile = MemberProfile(
        research_direction="Event camera latency",
        keywords=["event cameras"],
        negative_keywords=[],
        profile_data={},
    )
    llm = LlmService(settings) if live else Mock(spec=LlmService)
    if not live:
        llm.last_call_metadata = {"model": "fixture-v1"}
        llm.assess_paper_decision.return_value = dict(
            tier="must_read",
            raw_relevance=94,
            summary_zh="合成实验的重建延迟减半。",
            core_method="事件重建",
            key_results=["延迟减半"],
            topic_fit=["低延迟视觉"],
            must_read_reason="表格可核查测量值",
            evidence=[
                dict(source_id="abstract", page=None, locator="Abstract", observed="reduced latency from 16 ms to 8 ms")
            ],
        )
        llm.critic_paper_decision.return_value = dict(critic_passed=True, critic_reason="依据完整")

        def inspect(*, images, **kwargs):
            with Image.open(io.BytesIO(base64.b64decode(images[0].split(",")[1]))) as image:
                present = image.convert("L").getextrema()[0] < 100
            return dict(
                sufficient=present,
                reason="合成页像素检查",
                evidence=[dict(
                    source_id="document-1", page=8, locator="Table 2",
                    observed="Proposed · Latency = 8 ms",
                )]
                if present
                else [],
            )

        llm.inspect_paper_visuals.side_effect = inspect
    records = []
    for full in (True, False):
        snapshot = evaluate_paper_decision(
            llm,
            paper=paper,
            profile=profile,
            raw_relevance=94,
            summary_zh="合成实验",
            core_method="事件重建",
            key_results=["延迟减半"],
            reason="低延迟视觉",
            profile_version="demo-v1",
            settings=settings,
            pdf_bytes=demo_pdf(full),
            visual_pages=[8],
            max_pdf_pages=8,
            **({
                "requested_table": "2",
                "evidence_focus": "Table 2, Proposed, Latency",
            } if live else {}),
        )
        decision = snapshot["decision"]
        records.append(
            dict(
                input="full" if full else "blank",
                tier=decision["tier"],
                evidence=decision["evidence"],
                deliverable=snapshot["deliverable"],
                text_model=snapshot["text_model"],
                vision_model=snapshot["vision_model"],
                critic_model=snapshot["critic_model"],
            )
        )
        expected = "must_read" if full else "daily_digest"
        if (
            not snapshot["deliverable"]
            or decision["tier"] != expected
            or (
                full
                and not any(
                    e["page"] == 8 and "table 2" in e["locator"].lower()
                    for e in decision["evidence"]
                )
            )
        ):
            raise ValueError(f"Expected {expected} for synthetic PDF, observed {records[-1]}")
    return records


def checked_cases(*cases):
    """Run executable fault/delivery fixtures in this process so RSS includes the workload."""
    results = []

    class Capture:
        def pytest_runtest_logreport(self, report):
            if report.when == "call":
                results.append(
                    dict(
                        case=report.nodeid.split("::", 1)[-1],
                        passed=report.passed,
                        observations=dict(report.user_properties),
                    )
                )

    output = io.StringIO()
    paths = [str(ROOT / "tests" / case) for case in cases]
    with redirect_stdout(output):
        rc = pytest.main(
            ["-q", "--disable-warnings", "-p", "no:cacheprovider", *paths], plugins=[Capture()]
        )
    if rc or not results or not all(r["passed"] for r in results):
        raise ValueError(f"Fixture failed: {cases}, pytest exit {rc}; {results}")
    return results


def live_readback(settings, key):
    if not key:
        raise ValueError(
            "Choose a dedicated Zotero verification collection"
        )
    client = ZoteroClient(settings)
    client.authorize_local()
    if key not in {row["key"] for row in client.list_collections()["items"]}:
        raise ValueError("Select an existing Zotero collection and retry")
    paper = example_paper()
    parent = client.ensure_parent_in_collection(
        paper=paper, collection_key=key, write_token="PersonaRadarDemoParentV1"
    )
    note = client.create_child_note(
        parent_item_key=parent,
        note_html="<p>Synthetic Table 2, page 8.</p>",
        write_token=f"PersonaRadarDemoNote{parent}",
    )
    client.verify_readback(item_key=parent, collection_key=key, note_key=note)
    return dict(
        category="desktop_readback", parent_in_selected_collection=True, note_link_verified=True
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("mock", "live"), default="mock")
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--zotero-test-collection", help="Opt in to writes in a dedicated Zotero collection",
    )
    args = parser.parse_args()
    started = time.perf_counter()
    live = args.mode == "live"
    settings = get_settings() if live else Settings(
        _env_file=None,
        llm_provider="ollama",
        ollama_base_url="http://127.0.0.1:11434",
        zotero_mode="local",
        zotero_local_base_url="http://127.0.0.1:23119",
        minicpm_text_model="openbmb/minicpm5-2b:2b",
        minicpm_vision_model="openbmb/minicpm-v4.7:1b",
    )
    stages = []
    report = dict(
        mode=args.mode,
        device=dict(
            os=platform.system(),
            machine=platform.machine(),
            processor=platform.processor(),
            python=platform.python_version(),
        ),
        stages=stages,
    )
    category = "live_model" if live else "unit_mock"
    try:
        if live:
            if settings.llm_provider != "ollama":
                raise ValueError("Live verification requires the native Ollama provider.")
            diagnostics = []
            try:
                probe_ollama_readiness(settings, require_vision=True)
            except LlmUnavailableError as exc:
                diagnostics.append(f"{exc} Start Ollama and pull both model tags, then retry.")
            if args.zotero_test_collection:
                try:
                    ZoteroClient(settings).probe_connector_capability()
                except ZoteroClientError as exc:
                    diagnostics.append(
                        f"{exc.code}: start Zotero with its local API enabled, then retry."
                    )
            if diagnostics:
                raise ValueError(" ".join(diagnostics))
        for name, kind, run in [
            ("goal_plan", category, lambda: goal_routes(settings, live)),
            ("visual_decision", category, lambda: visual_pair(settings, live)),
            (
                "hard_gates",
                "unit_mock",
                lambda: checked_cases(
                    "test_paper_decision.py::test_hard_gates",
                    "test_paper_decision.py::test_must_read_rejection_retains_verdict",
                    "test_paper_decision.py::test_invalid_json_propagates_and_model_outage_degrades_to_abstract",
                ),
            ),
            (
                "zotero",
                "unit_mock",
                lambda: checked_cases(
                    "test_zotero_service.py::test_partial_resume_and_feedback[manual]",
                    "test_zotero_service.py::test_readback_retry_preserves_both_receipts",
                ),
            ),
            (
                "feishu",
                "unit_mock",
                lambda: checked_cases(
                    *[
                        "test_single_user_feishu_and_demo.py::test_" + case
                        for case in ("off", "webhook", "app")
                    ]
                ),
            ),
        ]:
            stage = dict(name=name, category=kind, passed=False)
            stages.append(stage)
            stage["evidence"] = run()
            if name == "zotero" and live and args.zotero_test_collection:
                stage["desktop"] = live_readback(settings, args.zotero_test_collection.strip())
            stage["passed"] = name != "goal_plan" or all(
                record["confirmed"] for record in stage["evidence"]
            )
        if any(not stage["passed"] for stage in stages):
            report["error"] = "Expected source or matching candidates missing in goal search"
    except RedisError:
        report["error"] = "Start Redis for the Ollama request semaphore, then retry."
    except (ValueError, LlmUnavailableError, ZoteroClientError, httpx.HTTPError) as exc:
        report["error"] = str(exc)
    report.update(
        elapsed_seconds=round(time.perf_counter() - started, 3), peak_rss_bytes=peak_rss()
    )
    encoded = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(encoded + "\n", encoding="utf-8")
    sys.stdout.buffer.write((encoded + "\n").encode("utf-8"))
    return int("error" in report)


if __name__ == "__main__":
    raise SystemExit(main())
