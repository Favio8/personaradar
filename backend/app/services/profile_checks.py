"""Read-only completeness checks with review snapshots in the existing audit trail."""

import hashlib
import json
from typing import Any

from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import AdminAuditLog, MemberAccount
from app.db.models_lab_directions import LabDirection, LabDirectionMaterial
from app.db.models_research_directions import ResearchDirection, ResearchDirectionVersion
from app.services.member_names import resolve_account_names

ISSUE_LABELS = {
    "unconfirmed": "个人方向尚未确认",
    "owner_unavailable": "方向负责人缺失或已停用",
    "empty_materials": "方向资料为空",
    "failed_materials": "方向资料处理失败",
    "profile_pending": "方向推荐画像待就绪",
}


def check_snapshot(session: Session, settings: Settings) -> list[dict[str, Any]]:
    accounts = list(session.scalars(select(MemberAccount).order_by(MemberAccount.id)))
    account_map = {account.id: account for account in accounts}
    names = resolve_account_names(session, accounts)
    confirmed = {
        account_id: count
        for account_id, count in session.execute(
            select(ResearchDirection.owner_account_id, func.count(ResearchDirection.id))
            .join(
                ResearchDirectionVersion,
                ResearchDirectionVersion.id == ResearchDirection.active_version_id,
            )
            .where(
                ResearchDirection.archived_at.is_(None),
                ResearchDirectionVersion.direction_id == ResearchDirection.id,
                ResearchDirectionVersion.confirmed_at.is_not(None),
            )
            .group_by(ResearchDirection.owner_account_id)
        ).all()
    }
    items: list[dict[str, Any]] = []
    if settings.research_directions_enabled:
        personal_stats = {
            account_id: (count, changed)
            for account_id, count, changed in session.execute(
                select(
                    ResearchDirection.owner_account_id,
                    func.count(ResearchDirection.id),
                    func.max(ResearchDirection.updated_at),
                )
                .where(ResearchDirection.archived_at.is_(None))
                .group_by(ResearchDirection.owner_account_id)
            )
        }
        for account in accounts:
            if account.enabled and not confirmed.get(account.id):
                count, changed = personal_stats.get(account.id, (0, None))
                items.append(
                    {
                        "key": f"member:{account.id}",
                        "kind": "member",
                        "object_id": account.id,
                        "name": names.get(account.open_id) or account.username,
                        "owner": account.username,
                        "issues": ["unconfirmed"],
                        "details": {
                            "account_updated_at": jsonable_encoder(account.updated_at),
                            "direction_count": count,
                            "directions_updated_at": jsonable_encoder(changed),
                        },
                        "href": "/members",
                    }
                )
    if settings.lab_directions_enabled:
        material_stats = {
            row[0]: row[1:]
            for row in session.execute(
                select(
                    LabDirectionMaterial.direction_id,
                    func.count(LabDirectionMaterial.id),
                    func.count(LabDirectionMaterial.id).filter(
                        LabDirectionMaterial.processing_status == "failed"
                    ),
                    func.count(LabDirectionMaterial.id).filter(
                        LabDirectionMaterial.processing_status == "ready"
                    ),
                    func.max(LabDirectionMaterial.updated_at),
                )
                .where(LabDirectionMaterial.removed_at.is_(None))
                .group_by(LabDirectionMaterial.direction_id)
            )
        }
        directions = session.scalars(
            select(LabDirection).where(LabDirection.status == "active").order_by(LabDirection.id)
        )
        for direction in directions:
            owner = account_map.get(direction.owner_account_id or -1)
            count, failed, ready, changed = material_stats.get(direction.id, (0, 0, 0, None))
            issues = []
            if owner is None or not owner.enabled:
                issues.append("owner_unavailable")
            if not count:
                issues.append("empty_materials")
            if failed:
                issues.append("failed_materials")
            if settings.lab_recommendations_enabled and direction.profile_status != "ready":
                issues.append("profile_pending")
            if issues:
                items.append(
                    {
                        "key": f"direction:{direction.id}",
                        "kind": "direction",
                        "object_id": direction.id,
                        "name": direction.name,
                        "owner": names.get(owner.open_id, owner.username)
                        if owner
                        else "待指定负责人",
                        "issues": issues,
                        "details": {
                            "material_count": count,
                            "ready_count": ready,
                            "failed_count": failed,
                            "profile_status": direction.profile_status,
                            "updated_at": jsonable_encoder(direction.updated_at),
                            "materials_updated_at": jsonable_encoder(changed),
                            "profile_input_hash": direction.profile_input_hash,
                            "owner_id": direction.owner_account_id,
                            "owner_enabled": bool(owner and owner.enabled),
                        },
                        "href": f"/lab-directions/{direction.id}",
                    }
                )
    reviews = session.scalars(
        select(AdminAuditLog)
        .where(
            AdminAuditLog.action == "review_profile_check",
            AdminAuditLog.resource_type == "profile_check",
        )
        .distinct(AdminAuditLog.resource_id)
        .order_by(
            AdminAuditLog.resource_id, AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc()
        )
    )
    review_map = {review.resource_id: review for review in reviews}
    for item in items:
        item["fingerprint"] = hashlib.sha256(
            json.dumps(item, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        review = review_map.get(item["key"])
        item["review_state"] = "needs_review"
        item["review"] = None
        if review:
            if review.after_data.get("fingerprint") == item["fingerprint"]:
                item["review_state"] = "reviewed"
            item["review"] = {
                "actor": review.actor,
                "note": review.after_data.get("note", ""),
                "created_at": jsonable_encoder(review.created_at),
            }
    return items
