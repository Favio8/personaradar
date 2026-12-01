"""End-to-end demo for research directions over the real ASGI app + PostgreSQL.

Proves, without a real model / Feishu / arXiv:
  1. portal login and CSRF
  2. create draft -> add two papers -> local resolution -> verify
  3. manual structured description -> confirm -> immutable version
  4. academic profile only contains the confirmed version
  5. cleanup

Run after alembic upgrade head:
    .venv\Scripts\python.exe scripts/research_direction_demo.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("RESEARCH_DIRECTIONS_ENABLED", "true")
os.environ.setdefault("RESEARCH_DIRECTION_RECOMMENDATIONS_ENABLED", "true")

from httpx import ASGITransport, AsyncClient  # noqa: E402
from pwdlib import PasswordHash  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

from app.db.models import FeishuChat, MemberAccount, MemberProfile, Paper  # noqa: E402
from app.db.models_research_directions import ResearchDirection  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402

USERNAME = "rd_demo"
PASSWORD = "demo-password-123"
OPEN_ID = "ou_rd_demo"
CHAT_ID = "rd_demo_chat"
TITLE_ONE = "Event Camera Object Detection at the Edge"
TITLE_TWO = "Neuromorphic Vision for Low-Power Sensing"
DOI_TWO = "10.1000/rd-demo.two"


def cleanup(session) -> None:  # type: ignore[no-untyped-def]
    account = session.scalar(select(MemberAccount).where(MemberAccount.username == USERNAME))
    if account is not None:
        # Direction children (versions, papers, events, tasks) cascade in DB.
        session.execute(
            delete(ResearchDirection).where(ResearchDirection.owner_account_id == account.id)
        )
        session.execute(delete(MemberProfile).where(MemberProfile.open_id == OPEN_ID))
        session.delete(account)
    session.execute(delete(Paper).where(Paper.title.in_([TITLE_ONE, TITLE_TWO])))
    chat = session.scalar(select(FeishuChat).where(FeishuChat.chat_id == CHAT_ID))
    if chat is not None:
        session.delete(chat)
    session.commit()


def seed() -> None:
    password_hash = PasswordHash.recommended()
    now = datetime.now(UTC)
    with SessionLocal() as session:
        cleanup(session)
        session.add(FeishuChat(chat_id=CHAT_ID, chat_name="方向演示群", enabled=True))
        session.add(
            MemberAccount(
                username=USERNAME,
                password_hash=password_hash.hash(PASSWORD),
                open_id=OPEN_ID,
                display_name="演示学生",
                enabled=True,
            )
        )
        session.flush()
        session.add(MemberProfile(chat_id=CHAT_ID, open_id=OPEN_ID, name="演示学生", enabled=True))
        session.add(
            Paper(
                source="arxiv",
                external_id="2401.90001",
                title=TITLE_ONE,
                abstract="We study event-camera object detection on low-power edge devices.",
                authors=["Demo Author"],
                url="https://arxiv.org/abs/2401.90001",
                doi="10.1000/rd-demo.one",
                categories=["cs.CV"],
                published_at=now,
                raw={},
            )
        )
        session.add(
            Paper(
                source="arxiv",
                external_id="2401.90002",
                title=TITLE_TWO,
                abstract="A survey of neuromorphic vision for low-power sensing.",
                authors=["Demo Author"],
                url="https://arxiv.org/abs/2401.90002",
                doi=DOI_TWO,
                categories=["cs.CV"],
                published_at=now,
                raw={},
            )
        )
        session.commit()


def show(title: str, payload: object) -> None:
    print("\n### " + title)
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


async def main() -> int:
    seed()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://demo") as client:
        login = await client.post(
            "/api/member/auth/login", json={"username": USERNAME, "password": PASSWORD}
        )
        login.raise_for_status()
        headers = {"X-CSRF-Token": login.json()["csrf_token"]}

        created = await client.post(
            "/api/member/research-directions",
            headers=headers,
            json={
                "name": "事件相机的低功耗目标检测",
                    "description": (
                        "关注事件相机在边缘端的目标检测精度、时延与功耗，"
                        "暂不关注自动驾驶规划。"
                    ),
                "relation_type": "primary",
                "excluded_topics": ["自动驾驶规划"],
            },
        )
        created.raise_for_status()
        direction_id = created.json()["id"]
        detail = (await client.get(f"/api/member/research-directions/{direction_id}")).json()
        revision = detail["draft"]["revision"]

        for kind, value in (("title", TITLE_ONE), ("doi", DOI_TWO)):
            with patch(
                "app.api.routes.research_directions.enqueue_resolve_paper",
                return_value="demo-inline",
            ):
                added = await client.post(
                    f"/api/member/research-directions/{direction_id}/papers",
                    headers=headers,
                    json={"expected_revision": revision, "input_kind": kind, "value": value},
                )
            added.raise_for_status()
            ref_id = added.json()["paper"]["id"]
            # This CLI deliberately resolves the local fixture synchronously;
            # the separate live E2E runtime verifies the real Celery queue.
            from app.db.models_research_directions import DirectionPaperReference
            from app.services.direction_papers import resolve_reference_entry

            with SessionLocal() as session:
                ref = session.get(DirectionPaperReference, ref_id)
                assert ref is not None
                resolve_reference_entry(session, ref)
                session.commit()
            revision = (await client.get(
                f"/api/member/research-directions/{direction_id}"
            )).json()["draft"]["revision"]
            verified = await client.post(
                f"/api/member/research-directions/{direction_id}/papers/verify",
                headers=headers,
                json={"expected_revision": revision, "ref_id": ref_id, "verified": True},
            )
            verified.raise_for_status()
            revision = verified.json()["draft_revision"]

        structure = {
            "normalized_name": "面向低功耗边缘设备的事件相机目标检测",
            "overview": "关注事件相机在边缘端的目标检测，兼顾精度、时延与功耗。",
            "core_questions": ["如何兼顾精度、时延与功耗"],
            "methods": [],
            "tasks": ["目标检测"],
            "research_objects": ["事件相机数据"],
            "keywords_zh": ["事件相机", "目标检测", "边缘计算", "低功耗"],
            "keywords_en": ["event camera", "object detection", "edge computing"],
            "boundaries": "关注检测任务；暂不关注自动驾驶规划。",
            "representative_papers": [],
            "matching_summary": "事件相机、边缘端、低功耗目标检测。",
            "pending_items": ["请补充所关注的方法，或接受方法暂为空"],
            "conflicts": [],
            "field_basis": {
                "normalized_name": {"source": "user_description", "ref_ids": [], "note": ""},
                "methods": {"source": "insufficient", "ref_ids": [], "note": ""},
            },
        }
        saved = await client.patch(
            f"/api/member/research-directions/{direction_id}",
            headers=headers,
            json={
                "expected_revision": revision,
                    "description": (
                        "关注事件相机在边缘端的目标检测精度、时延与功耗，"
                        "暂不关注自动驾驶规划。"
                    ),
                "structured": structure,
            },
        )
        saved.raise_for_status()
        revision = saved.json()["draft"]["revision"]

        confirmed = await client.post(
            f"/api/member/research-directions/{direction_id}/confirm",
            headers=headers,
            json={"expected_revision": revision, "acknowledge_conflicts": False},
        )
        confirmed.raise_for_status()
        show("confirm", confirmed.json())

        profile = (await client.get("/api/member/academic-profile")).json()
        show("academic-profile", profile)

        listed = (await client.get("/api/member/research-directions")).json()
        show(
            "direction-list",
            [
                {
                    "id": item["id"],
                    "state": item["state"],
                    "active_version": item["active_version"]["version_no"]
                    if item["active_version"]
                    else None,
                }
                for item in listed["items"]
            ],
        )

        assert profile["has_confirmed_directions"] is True
        assert len(profile["directions"]) == 1
        assert profile["directions"][0]["version_no"] == 1
        assert profile["directions"][0]["papers"][0]["verified"] is True
        print("\nDEMO OK: 填写 -> 论文核对 -> 手工规范 -> 确认 -> 画像聚合")

    with SessionLocal() as session:
        cleanup(session)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
