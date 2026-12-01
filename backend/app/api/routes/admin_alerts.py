"""Admin API for alert records."""

from datetime import date, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.security import require_admin
from app.core.config import get_settings
from app.db.models import AlertRecord
from app.db.session import get_db
from app.services.feishu_service import FeishuService

router = APIRouter(
    prefix="/api/admin/alerts",
    tags=["admin-alerts"],
    dependencies=[Depends(require_admin)],
)


@router.get("")
def list_alerts(
    session: Annotated[Session, Depends(get_db)],
    days: int = Query(14, ge=1, le=90),
    kind: str | None = Query(None),
) -> dict[str, object]:
    cutoff = date.today() - timedelta(days=days)
    stmt = select(AlertRecord).where(AlertRecord.digest_date >= cutoff)
    if kind:
        stmt = stmt.where(AlertRecord.kind == kind)
    stmt = stmt.order_by(AlertRecord.created_at.desc())
    items = list(session.scalars(stmt))
    return {
        "items": [
            {
                "id": r.id,
                "kind": r.kind,
                "severity": r.severity,
                "digest_date": str(r.digest_date),
                "chat_id": r.chat_id,
                "metric_value": float(r.metric_value),
                "threshold": float(r.threshold),
                "message": r.message,
                "notified": r.notified,
                "resolved_at": r.resolved_at.isoformat() if r.resolved_at else None,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in items
        ],
        "total": len(items),
    }


@router.post("/test")
def send_test_alert() -> dict[str, object]:
    """Send a fixed test message to alert_feishu_chat_id for wiring checks."""
    settings = get_settings()
    if not settings.alert_feishu_chat_id:
        raise HTTPException(status_code=400, detail="alert_feishu_chat_id not configured")
    try:
        FeishuService(settings).send_text(
            settings.alert_feishu_chat_id,
            "[测试告警] 这是来自科研雷达的告警通道自检消息。",
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"Feishu send failed: {exc}") from exc
    return {"sent": True}
