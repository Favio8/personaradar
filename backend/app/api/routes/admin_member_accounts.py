from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pwdlib import PasswordHash
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.security import AdminPrincipal, extract_client_ip, require_admin
from app.db.models import FeishuChat, MemberAccount, MemberChatSubscription, MemberProfile
from app.db.session import get_db
from app.schemas.admin import (
    MemberAccountBulkCreate,
    MemberAccountCreate,
    MemberAccountResetPassword,
    MemberAccountUpdate,
)
from app.services.admin_audit import model_snapshot, record_audit

router = APIRouter(prefix="/api/admin/member-accounts", tags=["admin-member-accounts"])
password_hash = PasswordHash.recommended()

ACCOUNT_SNAPSHOT_EXCLUDE = {"password_hash"}


def _ip(request: Request) -> str | None:
    return extract_client_ip(request)


def _people_by_open_id(session: Session) -> dict[str, dict[str, object]]:
    rows = session.execute(
        select(
            MemberProfile,
            MemberChatSubscription.chat_id,
            MemberChatSubscription.enabled,
            FeishuChat.chat_name,
        )
        .join(
            MemberChatSubscription,
            MemberChatSubscription.member_profile_id == MemberProfile.id,
        )
        .join(FeishuChat, FeishuChat.chat_id == MemberChatSubscription.chat_id, isouter=True)
        .order_by(MemberProfile.id.asc(), MemberChatSubscription.id.asc())
    ).all()
    people: dict[str, dict[str, object]] = {}
    for profile, chat_id_value, subscription_enabled, chat_name in rows:
        person = people.setdefault(
            profile.open_id,
            {"open_id": profile.open_id, "name": profile.name, "chats": []},
        )
        if not person.get("name") and profile.name:
            person["name"] = profile.name
        chats = person["chats"]
        assert isinstance(chats, list)
        chats.append(
            {
                "chat_id": chat_id_value,
                "chat_name": chat_name,
                "member_profile_id": profile.id,
                "enabled": profile.enabled and subscription_enabled,
            }
        )
    return people


def _account_payload(
    account: MemberAccount, people: dict[str, dict[str, object]]
) -> dict[str, object]:
    person = people.get(account.open_id, {})
    return {
        "id": account.id,
        "username": account.username,
        "open_id": account.open_id,
        "display_name": account.display_name,
        "member_name": person.get("name"),
        "chats": person.get("chats", []),
        "enabled": account.enabled,
        "last_login_at": account.last_login_at,
        "created_at": account.created_at,
    }


@router.get("")
def list_accounts(
    session: Annotated[Session, Depends(get_db)],
    _: Annotated[AdminPrincipal, Depends(require_admin)],
) -> dict[str, object]:
    accounts = list(
        session.scalars(select(MemberAccount).order_by(MemberAccount.username.asc()))
    )
    people = _people_by_open_id(session)
    return {
        "items": [_account_payload(account, people) for account in accounts],
        "total": len(accounts),
    }


@router.get("/people")
def list_people(
    session: Annotated[Session, Depends(get_db)],
    _: Annotated[AdminPrincipal, Depends(require_admin)],
) -> dict[str, object]:
    people = _people_by_open_id(session)
    bound = {
        open_id: username
        for open_id, username in session.execute(
            select(MemberAccount.open_id, MemberAccount.username)
        )
    }
    items = []
    for person in people.values():
        open_id = str(person["open_id"])
        items.append({**person, "bound_username": bound.get(open_id)})
    return {"items": items, "total": len(items)}


@router.post("", status_code=201)
def create_account(
    payload: MemberAccountCreate,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    account = MemberAccount(
        username=payload.username.strip(),
        password_hash=password_hash.hash(payload.password),
        open_id=payload.open_id.strip(),
        display_name=payload.display_name,
    )
    session.add(account)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(
            status_code=409, detail="Username or open_id is already bound to an account"
        ) from exc
    record_audit(
        session,
        principal,
        "create",
        "member_account",
        account.id,
        after=model_snapshot(account, exclude=ACCOUNT_SNAPSHOT_EXCLUDE),
        ip_address=_ip(request),
    )
    session.commit()
    session.refresh(account)
    return _account_payload(account, _people_by_open_id(session))


@router.post("/bulk")
def bulk_create_accounts(
    payload: MemberAccountBulkCreate,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    """Create up to 100 accounts at once; a per-item conflict does not fail the batch."""
    results: list[dict[str, object]] = []
    created = 0
    seen_usernames: set[str] = set()
    seen_open_ids: set[str] = set()
    for item in payload.items:
        username = item.username.strip()
        open_id = item.open_id.strip()
        if username in seen_usernames or open_id in seen_open_ids:
            results.append(
                {
                    "username": username,
                    "status": "conflict",
                    "detail": "批次内学号或绑定人重复",
                }
            )
            continue
        account = MemberAccount(
            username=username,
            password_hash=password_hash.hash(item.password),
            open_id=open_id,
            display_name=item.display_name,
        )
        try:
            with session.begin_nested():
                session.add(account)
                session.flush()
        except IntegrityError:
            results.append(
                {
                    "username": username,
                    "status": "conflict",
                    "detail": "学号或 open_id 已存在",
                }
            )
            continue
        seen_usernames.add(username)
        seen_open_ids.add(open_id)
        record_audit(
            session,
            principal,
            "create",
            "member_account",
            account.id,
            after=model_snapshot(account, exclude=ACCOUNT_SNAPSHOT_EXCLUDE),
            ip_address=_ip(request),
        )
        created += 1
        results.append({"username": username, "status": "created"})
    session.commit()
    return {"created": created, "failed": len(results) - created, "results": results}


@router.patch("/{account_id}")
def update_account(
    account_id: int,
    payload: MemberAccountUpdate,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    try:
        account = session.get(MemberAccount, account_id, with_for_update=True)
    except TypeError:
        account = session.get(MemberAccount, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="Member account not found")
    before = model_snapshot(account, exclude=ACCOUNT_SNAPSHOT_EXCLUDE)
    revoke_sessions = False
    if payload.username is not None:
        account.username = payload.username.strip()
    if payload.open_id is not None:
        next_open_id = payload.open_id.strip()
        if next_open_id != account.open_id:
            account.open_id = next_open_id
            revoke_sessions = True
    if payload.display_name is not None:
        account.display_name = payload.display_name
    if payload.enabled is not None:
        account.enabled = payload.enabled
        if not payload.enabled:
            revoke_sessions = True
    if revoke_sessions:
        # Invalidate live sessions when identity bindings change or account is disabled.
        account.token_version += 1
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(
            status_code=409,
            detail="Username or open_id is already bound to another account",
        ) from exc
    record_audit(
        session,
        principal,
        "update",
        "member_account",
        account.id,
        before=before,
        after=model_snapshot(account, exclude=ACCOUNT_SNAPSHOT_EXCLUDE),
        ip_address=_ip(request),
    )
    session.commit()
    session.refresh(account)
    return _account_payload(account, _people_by_open_id(session))


@router.post("/{account_id}/reset-password")
def reset_password(
    account_id: int,
    payload: MemberAccountResetPassword,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    account = session.get(MemberAccount, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="Member account not found")
    account.password_hash = password_hash.hash(payload.new_password)
    account.token_version += 1
    record_audit(
        session,
        principal,
        "reset_password",
        "member_account",
        account.id,
        ip_address=_ip(request),
    )
    session.commit()
    return {"ok": True, "id": account.id}


@router.delete("/{account_id}")
def delete_account(
    account_id: int,
    request: Request,
    principal: Annotated[AdminPrincipal, Depends(require_admin)],
    session: Annotated[Session, Depends(get_db)],
) -> dict[str, object]:
    account = session.get(MemberAccount, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="Member account not found")
    before = model_snapshot(account, exclude=ACCOUNT_SNAPSHOT_EXCLUDE)
    session.delete(account)
    record_audit(
        session,
        principal,
        "delete",
        "member_account",
        account_id,
        before=before,
        ip_address=_ip(request),
    )
    session.commit()
    return {"ok": True, "id": account_id}


@router.get("/summary")
def accounts_summary(
    session: Annotated[Session, Depends(get_db)],
    _: Annotated[AdminPrincipal, Depends(require_admin)],
) -> dict[str, object]:
    total = int(session.scalar(select(func.count(MemberAccount.id))) or 0)
    enabled = int(
        session.scalar(
            select(func.count(MemberAccount.id)).where(MemberAccount.enabled.is_(True))
        )
        or 0
    )
    return {"total": total, "enabled": enabled, "disabled": total - enabled}
