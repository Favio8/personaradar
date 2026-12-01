"""Explicit, expiring interests stored independently from feedback learning."""

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models_research_updates import MemberCurrentFocus


def focus_payload(row: MemberCurrentFocus | None) -> dict[str, Any]:
    active = bool(row and row.expires_at > datetime.now(UTC))
    return {
        "keywords": list(row.keywords) if row and active else [],
        "revision": row.revision if row else 0,
        "expires_at": jsonable_encoder(row.expires_at) if row else None,
        "active": active,
    }


def save_focus(
    session: Session, member_id: int, keywords: list[str], revision: int, request_key: str
) -> dict[str, Any]:
    clean = list(dict.fromkeys(word.strip() for word in keywords if word.strip()))
    session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"focus:{member_id}", 0)))
    )
    row = session.get(MemberCurrentFocus, member_id, populate_existing=True)
    if row and row.request_key == request_key:
        if row.keywords != clean:
            raise HTTPException(409, "重复请求的关键词内容不同")
        return focus_payload(row)
    if revision != (row.revision if row else 0):
        raise HTTPException(409, "当前关注已更新，请刷新后重试")
    now = datetime.now(UTC)
    if row is None:
        row = MemberCurrentFocus(member_profile_id=member_id, revision=0)
        session.add(row)
    row.keywords = clean
    row.revision += 1
    row.request_key = request_key
    row.updated_at = now
    row.expires_at = now + timedelta(days=7) if clean else now
    session.flush()
    return focus_payload(row)


def active_focus_keywords(session: Session, member_id: int) -> list[str]:
    row = session.get(MemberCurrentFocus, member_id)
    if row is None or row.expires_at <= datetime.now(UTC):
        return []
    return list(row.keywords)
