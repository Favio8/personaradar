from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import text

from app.core.config import get_settings
from app.core.redis import get_redis
from app.db.session import engine

router = APIRouter(tags=["system"])


@router.get("/api/workspace")
def workspace_mode() -> dict[str, bool]:
    settings = get_settings()
    return {
        "single_user_mode": settings.single_user_mode,
        "embedding_available": bool(
            settings.topic_embedding_base_url.strip() and settings.topic_embedding_model.strip()
        ),
    }


class HealthResponse(BaseModel):
    status: Literal["ok"]


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(status="ok")


@router.get("/ready")
def readiness() -> dict[str, str]:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        redis_client = get_redis()
        if not redis_client.ping():
            raise RuntimeError("Redis ping failed")
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Dependencies are not ready") from exc
    return {"status": "ready", "postgres": "ok", "redis": "ok"}
