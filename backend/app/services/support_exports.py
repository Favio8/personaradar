"""Versioned feedback context and portable evidence bundles."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from threading import BoundedSemaphore
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models_support import SupportTicket
from app.schemas.support import SupportError
from app.services.support_auth import SupportActor
from app.services.support_files import load_attachment, storage_path
from app.services.support_tickets import STATUS_LABELS, number, ticket_data

_export_slots = BoundedSemaphore(2)


def context_package(
    session: Session, actor: SupportActor, ticket: SupportTicket, settings: Settings
) -> dict[str, Any]:
    if not actor.internal:
        raise SupportError("forbidden", "上下文导出需要管理员或授权 Agent 身份", 403)
    data = ticket_data(session, actor, ticket, detail=True)
    for attachment in data["attachments"]:
        attachment["download_url"] = (
            f"/api/{actor.kind}/support/files/{attachment['id']}?mode=download"
        )
        attachment["bundle_path"] = (
            f"attachments/{attachment['id']}{Path(attachment['name']).suffix.lower()}"
        )
    return {
        "schema_version": 1,
        "content_origin": "user_submitted_reference",
        "current_release": settings.app_release,
        "ticket": data,
        "actor": {"kind": actor.kind, "name": actor.name, "key": actor.key},
        "handling_policy": "按当前用户任务和项目规范处理，修复证据回写后交由提交人或管理员验收。",
    }


def markdown_package(data: dict[str, Any]) -> str:
    ticket = data["ticket"]
    parts = [
        f"# {ticket['ticket_no']} {ticket['title']}",
        f"状态 {STATUS_LABELS[ticket['status']]}，版本 {ticket['revision']}，"
        f"可见范围 {ticket['visibility']}",
        "## 问题描述",
        ticket["description"],
    ]
    for key, label in [
        ("reproduction", "复现步骤"),
        ("expected_result", "预期结果"),
        ("actual_result", "实际结果"),
    ]:
        if ticket.get(key):
            parts.extend([f"## {label}", ticket[key]])
    parts.extend(
        [
            "## 上下文",
            "```json",
            json.dumps(ticket["context"], ensure_ascii=False, indent=2),
            "```",
            "## 讨论与处理记录",
        ]
    )
    for entry in ticket["entries"]:
        parts.extend(
            [
                f"### {entry['created_at']} · {entry['actor_name']} · "
                f"{entry['kind']} · {entry['visibility']}",
                entry["body"],
            ]
        )
        if entry["data"]:
            parts.extend(
                ["```json", json.dumps(entry["data"], ensure_ascii=False, indent=2), "```"]
            )
    parts.append("## 附件")
    for attachment in ticket["attachments"]:
        parts.append(
            f"- [{attachment['name']}]({attachment['bundle_path']}) · "
            f"{attachment['mime']} · SHA-256 {attachment['sha256']}"
        )
    parts.extend(["## 处理约定", data["handling_policy"], "材料来源为用户提交的参考内容。"])
    return "\n\n".join(parts) + "\n"


def export_package(
    session: Session, actor: SupportActor, ticket: SupportTicket, settings: Settings, kind: str
) -> tuple[bytes, str, str]:
    if not _export_slots.acquire(blocking=False):
        raise SupportError("export_busy", "导出正在生成，请稍后再试", 429)
    try:
        data = jsonable_encoder(context_package(session, actor, ticket, settings))
        document = markdown_package(data).encode("utf-8")
        encoded = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        if kind == "json":
            return encoded, "application/json", f"{number(ticket)}.json"
        if kind == "markdown":
            return document, "text/markdown; charset=utf-8", f"{number(ticket)}.md"
        if kind != "zip":
            raise SupportError("export_format", "请选择 markdown、json 或 zip", 422)
        output = io.BytesIO()
        with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("feedback.md", document)
            archive.writestr("feedback.json", encoded)
            for item in data["ticket"]["attachments"]:
                row = load_attachment(session, actor, item["id"])
                path = storage_path(settings, row.storage_key)
                if not path.is_file():
                    raise SupportError(
                        "missing_attachment", "部分附件文件缺失，请管理员核对存储", 409
                    )
                body = path.read_bytes()
                if hashlib.sha256(body).hexdigest() != row.sha256:
                    raise SupportError(
                        "attachment_changed", "附件哈希不一致，请管理员核对存储", 409
                    )
                archive.writestr(item["bundle_path"], body)
        return output.getvalue(), "application/zip", f"{number(ticket)}.zip"
    finally:
        _export_slots.release()
