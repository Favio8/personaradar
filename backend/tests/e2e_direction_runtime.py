"""Opt-in isolated real HTTP/Celery/PostgreSQL runtime for direction E2E.

Never loaded by the product. External discovery/model/delivery adapters alone
are deterministic; HTTP auth, CSRF, storage, PDF parsing and queue tasks are real.
Run init, api and worker as separate processes, using a dedicated Redis port.
"""

from __future__ import annotations

import io
import json
import os
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
OUT = BACKEND.parent.parent / "_workspace/.tmp-quality/research-directions-fix-20261018"
OUT.mkdir(parents=True, exist_ok=True)

from app.core import config  # noqa: E402

DATABASE = os.environ.get("RD_E2E_DATABASE", "rr_rd_e2e_20261018")
if not re.fullmatch(r"rr_rd_e2e_[a-z0-9_]+", DATABASE):
    raise RuntimeError("Only a named isolated E2E database is allowed")
DB_URL = "postgresql+psycopg://research_radar:research_radar_dev@127.0.0.1:5432/" + DATABASE
settings = config.Settings(
    _env_file=None,
    app_env="test",
    database_url=DB_URL,
    redis_url="redis://127.0.0.1:6397/0",
    celery_broker_url="redis://127.0.0.1:6397/1",
    celery_result_backend="redis://127.0.0.1:6397/2",
    admin_api_token="rd-e2e-token",
    admin_session_secret="rd-e2e-isolated-session-secret",
    admin_initial_password="rd-e2e-admin-pass",
    research_directions_enabled=os.environ.get("RD_E2E_ENABLED", "true") == "true",
    research_direction_recommendations_enabled=os.environ.get("RD_E2E_RECOMMENDATIONS", "true") == "true",
    rd_upload_dir=str(OUT / "uploads"),
    openai_api_key="mock-only-no-real-credential",
    openai_model="e2e-adapter-v1",
    openai_base_url="http://127.0.0.1:8199/v1",
    semantic_scholar_enabled=False,
    feishu_app_id="e2e-only",
    feishu_app_secret="e2e-only-no-real-credential",
    pubmed_enabled=False,
    ingest_enabled=False,
    news_ingest_enabled=False,
    discovery_screen_floor=0,
)
config.get_settings = lambda: settings

from sqlalchemy import create_engine, select, text  # noqa: E402

from app.db.models import FeishuChat, MemberAccount, MemberProfile, Paper  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.schemas.llm import DirectionHit, MatchAssessment, PaperAnalysis  # noqa: E402
from app.schemas.research_directions import StructuredDirection  # noqa: E402
from app.services import direction_papers  # noqa: E402
from app.services.feishu_service import FeishuService  # noqa: E402
from app.services.llm_service import LlmService  # noqa: E402
from app.services.pipeline import (  # noqa: E402
    CandidateDiscovery,
    PipelineService,
    terms_from_context,
)
from app.services.sources.base import PaperCandidate  # noqa: E402


def pdf_bytes():
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(612, 792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
    )
    stream = DecodedStreamObject()
    stream.set_data(
        b"BT /F1 16 Tf 50 720 Td (Event Camera Low Power Detection) Tj 0 -30 Td "
        b"(Abstract: We study edge event detection with low power.) Tj ET"
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def model_direction(self, context):
    time.sleep(0.6)
    if "FAIL_MODEL" in context["student"]["description"]:
        raise ValueError("Injected model outage")
    return StructuredDirection(
        normalized_name=context["student"]["name"],
        overview=context["student"]["description"],
        matching_summary=context["student"]["description"],
        keywords_en=["event camera", "edge detection"],
        representative_papers=[
            {"ref_id": p["ref_id"], "title": p["title"]} for p in context["papers"]
        ],
        pending_items=["方法尚未说明，可以保持留空"],
        field_basis={
            "normalized_name": {"source": "user_description", "ref_ids": []},
            "matching_summary": {"source": "user_description", "ref_ids": []},
        },
    )


def model_analysis(self, candidate, members):
    return PaperAnalysis(
        summary_zh="用于联调的事件视觉检测论文摘要。",
        contributions=[],
        method="",
        limitations="",
        keywords=["event camera"],
        matches=[
            MatchAssessment(
                member_profile_id=member.member_profile_id,
                score=90,
                reason="研究对象与检测任务相关",
                matched_keywords=["event camera"],
                direction_hits=[
                    DirectionHit(
                        direction_id=d.direction_id,
                        score=90,
                        reason="事件相机与边缘检测任务相关",
                        hit_concepts=["event camera", "edge detection"],
                    )
                    for d in member.directions
                ],
            )
            for member in members
        ],
    )


def discovery(self, job_kind, contexts, query, max_results, **kwargs):
    batch = uuid4().hex[:8]
    candidates = [
        PaperCandidate(
            source="arxiv",
            external_id="e2e-" + batch + "-" + str(i),
            title="Event Camera Edge Object Detection " + str(i),
            abstract="Event camera edge detection with low power.",
            authors=["Fixture Author"],
            url="https://arxiv.org/abs/2610.9100" + str(i),
            pdf_url=None,
            doi="10.1000/e2e.candidate." + batch + "." + str(i),
            categories=["cs.CV"],
            published_at=datetime.now(UTC),
            raw={},
        )
        for i in range(1, 4)
    ]
    terms = list(dict.fromkeys(term for ctx in contexts for term in terms_from_context(ctx)))
    return CandidateDiscovery(
        candidates=candidates,
        source="isolated-source-adapter",
        terms=terms,
        categories=["cs.CV"],
        screen_scores={
            p.external_id: {ctx.member_profile_id: 90 for ctx in contexts} for p in candidates
        },
    )


def deliver(self, target, card):
    with (OUT / "deliveries.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"target": target, "card": card}, ensure_ascii=False) + "\n")
    return "e2e-message-" + uuid4().hex


original_fetch = direction_papers.fetch_public_http


def fixture_pdf(url, **kwargs):
    from httpx import Response

    if url == "https://papers.example.org/fixture.pdf":
        return Response(200, content=pdf_bytes(), headers={"content-type": "application/pdf"})
    if url.startswith(("http://127.", "http://localhost", "http://192.168.", "http://169.254.")):
        return original_fetch(url, **kwargs)
    raise ValueError("隔离联调不访问真实论文站点")


def title_lookup(title, **kwargs):
    if "FAIL_SOURCE" in title:
        raise ValueError("来源暂不可用，请重试或补充材料")
    return []


LlmService.generate_direction_description = model_direction
LlmService.analyze_paper = model_analysis
PipelineService._discover_candidates = discovery
PipelineService._init_sources = lambda self: None
FeishuService.send_card = deliver
FeishuService.send_card_to_user = deliver
FeishuService.send_text = deliver
direction_papers.fetch_public_http = fixture_pdf
direction_papers.crossref_by_title = title_lookup
direction_papers.crossref_by_doi = lambda doi, **kw: {
    "title": "DOI Fixture Paper " + doi,
    "doi": doi,
    "authors": ["Fixture Author"],
    "source": "crossref",
    "year": 2025,
    "abstract": "Event camera edge detection.",
}
direction_papers.arxiv_by_id = lambda value, **kw: [
    {
        "title": "arXiv Fixture Paper",
        "arxiv": value,
        "authors": ["Fixture Author"],
        "source": "arxiv",
        "year": 2025,
        "abstract": "Event camera research.",
    }
]


def initialize():
    from alembic.config import Config
    from pwdlib import PasswordHash

    from alembic import command

    admin = create_engine(DB_URL.rsplit("/", 1)[0] + "/postgres", isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        if connection.scalar(
            text("SELECT 1 FROM pg_database WHERE datname=:name"), {"name": DATABASE}
        ):
            raise RuntimeError("Isolated database already exists; choose a new RD_E2E_DATABASE")
        connection.exec_driver_sql('CREATE DATABASE "' + DATABASE + '"')
    config_file = Config(str(BACKEND / "alembic.ini"))
    config_file.set_main_option("script_location", str(BACKEND / "alembic"))
    command.upgrade(config_file, "b1c4d7e2f3a5")
    with SessionLocal() as session:
        session.add_all(
            [
                FeishuChat(
                    chat_id="e2e_chat",
                    chat_name="联调研究群",
                    enabled=True,
                    push_config={"night_silence": {"enabled": False}, "min_interval_minutes": 0},
                ),
                FeishuChat(chat_id="e2e_chat_2", chat_name="联调第二群", enabled=True),
            ]
        )
        for username, open_id in [
            ("e2e_student", "ou_e2e_student"),
            ("e2e_other", "ou_e2e_other"),
            ("e2e_legacy", "ou_e2e_legacy"),
        ]:
            session.add(
                MemberAccount(
                    username=username,
                    open_id=open_id,
                    password_hash=PasswordHash.recommended().hash("e2e-password-123"),
                    display_name="联调账号",
                    enabled=True,
                )
            )
            session.add(
                MemberProfile(
                    primary_chat_id="e2e_chat",
                    open_id=open_id,
                    name="联调成员",
                    enabled=True,
                    research_direction="旧研究描述" if username == "e2e_legacy" else "",
                    keywords=["legacy keyword"] if username == "e2e_legacy" else [],
                    profile_data={},
                )
            )
        session.add(
            MemberProfile(
                primary_chat_id="e2e_chat_2",
                open_id="ou_e2e_student",
                name="联调成员",
                enabled=True,
                profile_data={},
            )
        )
        p = Paper(
            source="arxiv",
            external_id="2610.90000",
            title="Legacy recommendation fixture",
            abstract="Existing data before upgrade",
            authors=["Fixture Author"],
            url="https://example.org/legacy",
            categories=["cs.CV"],
            published_at=datetime.now(UTC),
            raw={},
        )
        session.add(p)
        session.flush()
        profile = session.scalar(
            select(MemberProfile).where(MemberProfile.open_id == "ou_e2e_legacy")
        )
        session.execute(
            text(
                "INSERT INTO member_recommendations "
                "(chat_id,member_profile_id,paper_id,score,reason,rank,channel,status) "
                "VALUES ('e2e_chat',:member,:paper,77,'原有推荐理由保持不变',1,'digest','pushed')"
            ),
            {"member": profile.id, "paper": p.id},
        )
        session.commit()
    command.upgrade(config_file, "head")
    command.check(config_file)
    command.downgrade(config_file, "b1c4d7e2f3a5")
    command.upgrade(config_file, "head")
    with SessionLocal() as session:
        old = session.execute(
            text("SELECT reason,direction_evidence FROM member_recommendations")
        ).one()
        assert old.reason == "原有推荐理由保持不变" and old.direction_evidence == []
    (OUT / "研究论文.pdf").write_bytes(pdf_bytes())
    (OUT / "not-a-paper.pdf").write_bytes(b"not a PDF")
    (OUT / "migration.json").write_text(
        json.dumps(
            {
                "database": DATABASE,
                "upgrade_from_old_head": True,
                "alembic_check": True,
                "downgrade_upgrade": True,
                "legacy_recommendation_preserved": True,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("Isolated migration, rollback and legacy-record checks passed")


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "init":
        initialize()
    elif mode == "api":
        import uvicorn
        from fastapi import HTTPException
        from fastapi.responses import FileResponse
        from fastapi.staticfiles import StaticFiles

        from app.main import app

        dist = BACKEND.parent / "frontend/dist"
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="e2e-assets")

        @app.get("/{path:path}", include_in_schema=False)
        def frontend(path: str):
            if path.startswith(("api/", "data/", "assets/")):
                raise HTTPException(status_code=404)
            return FileResponse(dist / "index.html")

        uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("RD_E2E_PORT", "8107")), log_level="warning")
    elif mode == "worker":
        from app.workers.celery_app import celery_app

        celery_app.worker_main(
            [
                "worker",
                "--pool=solo",
                "--concurrency=1",
                "-Q",
                "core,llm",
                "--loglevel=WARNING",
                "--without-heartbeat",
                "--without-gossip",
                "--without-mingle",
            ]
        )
