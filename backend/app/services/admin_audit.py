from typing import Any, cast

from fastapi.encoders import jsonable_encoder
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.api.security import AdminPrincipal, sanitize_ip_address
from app.db.models import AdminAuditLog


def model_snapshot(instance: object, *, exclude: set[str] | None = None) -> dict[str, Any]:
    excluded = exclude or set()
    state = inspect(instance, raiseerr=True)
    if state is None:
        return {}
    mapper = cast(Any, state).mapper
    return {
        column.key: jsonable_encoder(getattr(instance, column.key))
        for column in mapper.column_attrs
        if column.key not in excluded
    }


def record_audit(
    session: Session,
    principal: AdminPrincipal,
    action: str,
    resource_type: str,
    resource_id: str | int | None,
    *,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    ip_address: str | None = None,
) -> None:
    session.add(
        AdminAuditLog(
            admin_user_id=principal.user_id,
            actor=principal.username,
            action=action,
            resource_type=resource_type,
            resource_id=str(resource_id) if resource_id is not None else None,
            before_data=before or {},
            after_data=after or {},
            ip_address=sanitize_ip_address(ip_address),
        )
    )
