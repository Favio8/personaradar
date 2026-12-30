"""Validated private feedback uploads with transactional publication."""

from __future__ import annotations

import hashlib
import io
import re
import warnings
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models_support import (
    SupportAttachment,
    SupportEntry,
    SupportTicket,
    SupportUploadSession,
)
from app.schemas.support import SupportError, UploadSessionRequest
from app.services.support_auth import SupportActor

ALLOWED_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".pdf", ".txt", ".md", ".log")


def storage_path(settings: Settings, key: str) -> Path:
    root = Path(settings.support_upload_dir).resolve()
    path = (root / key).resolve()
    if not path.is_relative_to(root):
        raise SupportError("invalid_storage_key", "附件存储标识无效", 404)
    return path


def create_upload_session(
    session: Session, actor: SupportActor, payload: UploadSessionRequest, settings: Settings
) -> SupportUploadSession:
    from app.services.support_tickets import get_ticket

    actor.require_work()
    ticket = None
    if payload.purpose == "entry":
        if not payload.ticket_key:
            raise SupportError("ticket_required", "请选择需要补充的工单", 422)
        ticket = get_ticket(session, actor, payload.ticket_key)
        actor.require_ticket_work(ticket)
        if ticket.status == "closed":
            raise SupportError("closed", "请重开反馈后添加材料", 409)
    elif actor.kind == "agent":
        raise SupportError("forbidden", "Agent 通过已有工单添加处理材料", 403)
    upload = SupportUploadSession(
        owner_key=actor.key,
        purpose=payload.purpose,
        ticket_id=ticket.id if ticket else None,
        expires_at=datetime.now(UTC) + timedelta(hours=settings.support_staged_upload_hours),
    )
    session.add(upload)
    session.flush()
    return upload


def load_upload_session(
    session: Session,
    actor: SupportActor,
    identity: str,
    *,
    lock: bool = False,
    allow_consumed: bool = False,
) -> SupportUploadSession:
    from app.services.support_tickets import get_ticket

    query = select(SupportUploadSession).where(
        SupportUploadSession.id == identity, SupportUploadSession.owner_key == actor.key
    )
    if lock:
        query = query.with_for_update()
    upload = session.scalar(query.execution_options(populate_existing=True))
    if upload is None:
        raise SupportError("upload_not_found", "上传会话不存在或你无权访问", 404)
    consumed = upload.result_ticket_id is not None or upload.result_entry_id is not None
    if consumed and not allow_consumed:
        raise SupportError("upload_consumed", "该上传会话已提交，请重新添加材料", 409)
    if not consumed and upload.expires_at <= datetime.now(UTC):
        raise SupportError(
            "upload_expired", "上传会话已过期，请重新添加附件，正文可以继续使用", 409
        )
    if upload.ticket_id:
        ticket = get_ticket(session, actor, upload.ticket_id)
        if lock:
            actor.require_ticket_work(ticket)
    return upload


def inspect_file(filename: str, body: bytes) -> tuple[str, str | None, bytes | None]:
    extension = Path(filename).suffix.casefold()
    if extension not in ALLOWED_EXTENSIONS:
        raise SupportError("file_type", "支持 PNG、JPG、WebP、PDF 和 TXT/MD/LOG", 422)
    if extension in {".png", ".jpg", ".jpeg", ".webp"}:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(body)) as image:
                    mime = Image.MIME.get(image.format or "", "")
                    expected = {
                        ".png": "image/png",
                        ".jpg": "image/jpeg",
                        ".jpeg": "image/jpeg",
                        ".webp": "image/webp",
                    }[extension]
                    if mime != expected or image.width * image.height > 40_000_000:
                        raise SupportError(
                            "invalid_image", "图片类型与扩展名不符，或像素超过 4000 万", 422
                        )
                    image.verify()
                with Image.open(io.BytesIO(body)) as image:
                    image.thumbnail((1800, 1800))
                    preview = io.BytesIO()
                    normalized = image.convert("RGBA")
                    normalized.info.clear()
                    normalized.save(preview, format="PNG")
                    return mime, None, preview.getvalue()
        except (
            UnidentifiedImageError,
            OSError,
            ValueError,
            Image.DecompressionBombWarning,
            Image.DecompressionBombError,
        ) as exc:
            raise SupportError("invalid_image", "图片无法安全读取，请重新导出截图", 422) from exc
    if extension == ".pdf":
        if not body.startswith(b"%PDF"):
            raise SupportError("invalid_pdf", "文件不是有效的 PDF", 422)
        try:
            PdfReader(io.BytesIO(body))
        except Exception as exc:
            raise SupportError("invalid_pdf", "PDF 结构无法读取", 422) from exc
        return "application/pdf", None, None
    encodings = (
        ["utf-8-sig", "utf-16", "gb18030"]
        if body.startswith((b"\xff\xfe", b"\xfe\xff"))
        else ["utf-8-sig", "gb18030"]
    )
    for encoding in encodings:
        try:
            decoded = body.decode(encoding)
        except UnicodeError:
            continue
        if "\x00" not in decoded and not any(
            ord(char) < 9 or 13 < ord(char) < 27 for char in decoded
        ):
            return "text/plain", encoding, None
    raise SupportError("invalid_text", "文本或日志编码无法读取，或包含二进制内容", 422)


def save_upload(
    session: Session,
    actor: SupportActor,
    identity: str,
    filename: str,
    body: bytes,
    settings: Settings,
) -> SupportAttachment:
    actor.require_work()
    upload = load_upload_session(session, actor, identity, lock=True)
    name = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name or len(name) > 255 or any(ord(char) < 32 for char in name):
        raise SupportError("filename", "附件文件名无效或过长", 422)
    if not body:
        raise SupportError("empty_file", "附件为空", 422)
    if len(body) > settings.support_max_file_mb * 1024 * 1024:
        raise SupportError("file_too_large", f"单文件最多 {settings.support_max_file_mb} MiB", 413)
    mime, encoding, preview = inspect_file(name, body)
    digest = hashlib.sha256(body).hexdigest()
    previous = session.scalar(
        select(SupportAttachment).where(
            SupportAttachment.upload_session_id == upload.id, SupportAttachment.sha256 == digest
        )
    )
    if previous is not None and previous.deleted_at is None:
        return previous
    used = (
        session.scalar(
            select(func.count())
            .select_from(SupportAttachment)
            .where(
                SupportAttachment.upload_session_id == upload.id,
                SupportAttachment.deleted_at.is_(None),
            )
        )
        or 0
    )
    if used >= settings.support_max_files_per_entry:
        raise SupportError(
            "file_count", f"每次最多 {settings.support_max_files_per_entry} 个附件", 422
        )
    file_id = previous.id if previous is not None else str(uuid4())
    key = f"files/{uuid4().hex}{Path(name).suffix.casefold()}"
    target = storage_path(settings, key)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".upload")
    temporary.write_bytes(body)
    temporary.replace(target)
    preview_key = f"previews/{uuid4().hex}.png" if preview is not None else None
    if preview_key and preview is not None:
        path = storage_path(settings, preview_key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(preview)
    row = previous or SupportAttachment(
        id=file_id, owner_key=actor.key, upload_session_id=upload.id
    )
    row.original_name, row.storage_key, row.preview_key = name, key, preview_key
    row.mime, row.text_encoding, row.sha256, row.size_bytes = mime, encoding, digest, len(body)
    row.expires_at, row.deleted_at = upload.expires_at, None
    session.add(row)
    try:
        session.flush()
    except Exception:
        target.unlink(missing_ok=True)
        if preview_key:
            storage_path(settings, preview_key).unlink(missing_ok=True)
        raise
    return row


def bind_files(
    session: Session,
    actor: SupportActor,
    upload: SupportUploadSession,
    ticket: SupportTicket,
    entry: SupportEntry,
    identities: list[str],
    settings: Settings,
) -> None:
    if upload.owner_key != actor.key or upload.ticket_id not in {None, ticket.id}:
        raise SupportError("attachment_scope", "附件不属于本次反馈", 422)
    if entry.kind != "created" and (upload.purpose != "entry" or upload.ticket_id != ticket.id):
        raise SupportError("attachment_scope", "请选择该工单的补充附件", 422)
    ids = list(dict.fromkeys(identities))
    files = list(
        session.scalars(
            select(SupportAttachment)
            .where(
                SupportAttachment.id.in_(ids),
                SupportAttachment.upload_session_id == upload.id,
                SupportAttachment.owner_key == actor.key,
                SupportAttachment.ticket_id.is_(None),
                SupportAttachment.deleted_at.is_(None),
            )
            .with_for_update()
        )
    )
    if len(files) != len(ids):
        raise SupportError("attachment_scope", "附件已失效、已提交或不属于本次上传", 422)
    used = (
        session.scalar(
            select(func.coalesce(func.sum(SupportAttachment.size_bytes), 0)).where(
                SupportAttachment.ticket_id == ticket.id, SupportAttachment.deleted_at.is_(None)
            )
        )
        or 0
    )
    if used + sum(row.size_bytes for row in files) > settings.support_max_ticket_mb * 1024 * 1024:
        raise SupportError(
            "ticket_files_too_large", f"工单附件总量最多 {settings.support_max_ticket_mb} MiB", 413
        )
    for row in files:
        row.ticket_id, row.entry_id, row.expires_at = ticket.id, entry.id, None
    session.flush()


def load_attachment(session: Session, actor: SupportActor, identity: str) -> SupportAttachment:
    from app.services.support_tickets import get_ticket

    row = session.get(SupportAttachment, identity)
    if row is None or row.deleted_at is not None:
        raise SupportError("file_not_found", "附件不存在或你无权访问", 404)
    if row.ticket_id is None:
        if row.owner_key != actor.key or (
            row.expires_at is not None and row.expires_at <= datetime.now(UTC)
        ):
            raise SupportError("file_not_found", "附件不存在或你无权访问", 404)
        load_upload_session(session, actor, row.upload_session_id)
    else:
        get_ticket(session, actor, row.ticket_id)
        entry = session.get(SupportEntry, row.entry_id) if row.entry_id else None
        if entry is None or (entry.visibility == "internal" and not actor.internal):
            raise SupportError("file_not_found", "附件不存在或你无权访问", 404)
    return row


def attachment_data(row: SupportAttachment) -> dict[str, Any]:
    return {
        "id": row.id,
        "entry_id": row.entry_id,
        "name": row.original_name,
        "mime": row.mime,
        "size_bytes": row.size_bytes,
        "sha256": row.sha256,
        "has_preview": row.preview_key is not None,
        "text_encoding": row.text_encoding,
    }


def cleanup_expired(session: Session, settings: Settings) -> dict[str, int]:
    now = datetime.now(UTC)
    rows = list(
        session.scalars(
            select(SupportAttachment)
            .where(
                SupportAttachment.ticket_id.is_(None),
                SupportAttachment.expires_at < now,
                SupportAttachment.deleted_at.is_(None),
            )
            .limit(200)
            .with_for_update(skip_locked=True)
        )
    )
    for row in rows:
        row.deleted_at = now
    session.commit()
    removed = 0
    for row in rows:
        for key in [row.storage_key, row.preview_key]:
            if key:
                try:
                    storage_path(settings, key).unlink(missing_ok=True)
                    removed += 1
                except OSError:
                    continue
    # Prune expired, unconsumed upload sessions that no longer hold active attachments.
    active_session_ids = select(SupportAttachment.upload_session_id).where(
        SupportAttachment.deleted_at.is_(None)
    )
    session_res = session.execute(
        delete(SupportUploadSession).where(
            SupportUploadSession.expires_at < now,
            SupportUploadSession.result_ticket_id.is_(None),
            SupportUploadSession.result_entry_id.is_(None),
            ~SupportUploadSession.id.in_(active_session_ids),
        )
    )
    expired_sessions = int(getattr(session_res, "rowcount", 0) or 0)
    session.commit()
    # A failed outer transaction can leave an unreferenced file. Only our UUID
    # layout and files older than the staging lifetime are eligible for cleanup.
    # Check DB references in bounded batches instead of loading the entire table.
    cutoff_ts = (now - timedelta(hours=settings.support_staged_upload_hours)).timestamp()
    root = Path(settings.support_upload_dir).resolve()
    candidates: list[str] = []
    for directory in ("files", "previews"):
        dir_path = root / directory
        if not dir_path.is_dir():
            continue
        try:
            entries = list(dir_path.iterdir())
        except OSError:
            continue
        for path in entries:
            if len(candidates) >= 800:
                break
            if not re.fullmatch(r"[0-9a-f]{32}\.[a-z]+(?:\.upload)?", path.name):
                continue
            try:
                if path.is_file() and path.stat().st_mtime < cutoff_ts:
                    candidates.append(f"{directory}/{path.name}")
            except OSError:
                continue
    for idx in range(0, len(candidates), 200):
        if removed >= 400:
            break
        batch = candidates[idx : idx + 200]
        known: set[str] = set()
        for skey, pkey in session.execute(
            select(SupportAttachment.storage_key, SupportAttachment.preview_key).where(
                SupportAttachment.deleted_at.is_(None),
                or_(
                    SupportAttachment.storage_key.in_(batch),
                    SupportAttachment.preview_key.in_(batch),
                ),
            )
        ):
            if skey:
                known.add(skey)
            if pkey:
                known.add(pkey)
        for key in batch:
            if removed >= 400:
                break
            if key in known:
                continue
            try:
                storage_path(settings, key).unlink(missing_ok=True)
                removed += 1
            except OSError:
                continue
    return {
        "expired_rows": len(rows),
        "expired_sessions": expired_sessions,
        "removed_files": removed,
    }
