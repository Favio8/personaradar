"""Private PDF storage for representative papers (PRD 3.11)."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.models_research_directions import DirectionFile
from app.services.research_directions import DirectionError

PDF_MAGIC = b"%PDF"


def _storage_root(settings: Settings | None = None) -> Path:
    configured = (settings or get_settings()).rd_upload_dir
    root = Path(configured)
    if not root.is_absolute():
        root = Path.cwd() / root
    return root


def save_upload(
    session: Session,
    account_id: int,
    *,
    filename: str | None,
    content_type: str | None,
    data: bytes,
    settings: Settings | None = None,
) -> DirectionFile:
    settings = settings or get_settings()
    if filename and Path(filename).suffix.casefold() != ".pdf":
        raise DirectionError("bad_extension", "请选择扩展名为 .pdf 的文件", 422)
    limit = settings.rd_max_upload_mb * 1024 * 1024
    if not data:
        raise DirectionError("empty_file", "上传文件为空", 422)
    if len(data) > limit:
        raise DirectionError("file_too_large", f"PDF 不能超过 {settings.rd_max_upload_mb} MiB", 413)
    if data[:4] != PDF_MAGIC:
        raise DirectionError("not_pdf", "文件不是有效的 PDF（文件头校验失败）", 422)
    if content_type and "pdf" not in content_type.casefold():
        raise DirectionError("bad_mime", "文件类型不是 PDF", 422)

    digest = hashlib.sha256(data).hexdigest()
    root = _storage_root(settings) / str(account_id)
    root.mkdir(parents=True, exist_ok=True)
    storage_key = f"{account_id}/{uuid4().hex}.pdf"
    target = _storage_root(settings) / storage_key
    target.write_bytes(data)

    file_row = DirectionFile(
        owner_account_id=account_id,
        sha256=digest,
        size_bytes=len(data),
        mime="application/pdf",
        storage_key=storage_key,
        original_name=(filename or "")[:255] or None,
        expires_at=datetime.now(UTC) + timedelta(hours=settings.rd_upload_retention_hours),
    )
    session.add(file_row)
    try:
        session.flush()
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return file_row


def read_file(session: Session, account_id: int, file_id: int) -> bytes:
    file_row = session.get(DirectionFile, file_id)
    if (
        file_row is None
        or file_row.owner_account_id != account_id
        or file_row.deleted_at is not None
        or (file_row.expires_at is not None and file_row.expires_at <= datetime.now(UTC))
    ):
        raise DirectionError("not_found", "文件不存在", 404)
    path = _storage_root() / file_row.storage_key
    if not path.exists():
        raise DirectionError("not_found", "文件已过期清理", 404)
    return path.read_bytes()


def read_file_by_id(session: Session, file_id: int) -> bytes:
    file_row = session.get(DirectionFile, file_id)
    if (
        file_row is None
        or file_row.deleted_at is not None
        or (file_row.expires_at is not None and file_row.expires_at <= datetime.now(UTC))
    ):
        raise DirectionError("not_found", "文件不存在", 404)
    path = _storage_root() / file_row.storage_key
    if not path.exists():
        raise DirectionError("not_found", "文件已过期清理", 404)
    return path.read_bytes()


def cleanup_expired(session: Session, *, settings: Settings | None = None, limit: int = 200) -> int:
    settings = settings or get_settings()
    rows = list(
        session.scalars(
            select(DirectionFile)
            .where(
                DirectionFile.deleted_at.is_(None),
                DirectionFile.expires_at.is_not(None),
                DirectionFile.expires_at < datetime.now(UTC),
            )
            .limit(limit)
        )
    )
    root = _storage_root(settings)
    deleted = 0
    for row in rows:
        path = root / row.storage_key
        try:
            if path.exists():
                path.unlink()
        except OSError:
            continue
        row.deleted_at = datetime.now(UTC)
        deleted += 1
    # A failed DB commit can leave a private upload without a database row.
    # Only expired files in our generated account/UUID layout are eligible.
    # Check DB references in bounded batches instead of loading the entire table.
    import re

    cutoff = (datetime.now(UTC) - timedelta(hours=settings.rd_upload_retention_hours)).timestamp()
    root_resolved = root.resolve()
    candidates: list[tuple[str, Path]] = []
    try:
        account_dirs = list(root.iterdir()) if root.is_dir() else []
    except OSError:
        account_dirs = []
    for account_dir in account_dirs:
        if len(candidates) >= limit * 2:
            break
        try:
            if not account_dir.is_dir():
                continue
            pdf_paths = list(account_dir.iterdir())
        except OSError:
            continue
        for path in pdf_paths:
            if len(candidates) >= limit * 2:
                break
            try:
                resolved = path.resolve()
                if not resolved.is_relative_to(root_resolved):
                    continue
                key = path.relative_to(root).as_posix()
                if not re.fullmatch(r"\d+/[a-f0-9]{32}\.pdf", key):
                    continue
                if path.is_file() and path.stat().st_mtime < cutoff:
                    candidates.append((key, path))
            except OSError:
                continue
    for idx in range(0, len(candidates), 200):
        if deleted >= limit:
            break
        batch = candidates[idx : idx + 200]
        known = set(
            session.scalars(
                select(DirectionFile.storage_key).where(
                    DirectionFile.storage_key.in_([key for key, _ in batch])
                )
            )
        )
        for key, path in batch:
            if deleted >= limit:
                break
            if key in known:
                continue
            try:
                path.unlink()
                deleted += 1
            except OSError:
                continue
    session.flush()
    return deleted
