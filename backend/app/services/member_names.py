"""Resolve a human-facing display name for member open_ids.

``member_profiles.name`` is synced from Feishu and may be empty (the contact
API sometimes returns nothing for a chat member). Before falling back to the
generic "组员" label, prefer any sibling profile name of the same person
(same open_id in another chat), then the portal account display name.
"""

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import MemberAccount, MemberProfile


def resolve_display_names(
    session: Session, entries: Iterable[tuple[str | None, str | None]]
) -> dict[str, str]:
    """Map open_id -> the name to show, admin-set ``display_name`` first.

    ``entries`` pairs each account's open_id with its stored
    ``member_accounts.display_name``. Only the ids whose stored value is blank
    trigger the profile lookup, so a whole batch costs one SELECT.
    """
    names: dict[str, str] = {}
    pending: list[str] = []
    for open_id, display_name in entries:
        if not open_id:
            continue
        explicit = str(display_name or "").strip()
        if explicit:
            names[open_id] = explicit
        elif open_id not in pending:
            pending.append(open_id)
    if pending:
        for open_id, name in session.execute(
            select(MemberProfile.open_id, MemberProfile.name)
            .where(MemberProfile.open_id.in_(pending))
            .order_by(MemberProfile.id.asc())
        ).all():
            clean = str(name or "").strip()
            if clean and open_id not in names:
                names[open_id] = clean
    return names


def resolve_account_names(
    session: Session, accounts: Iterable[MemberAccount]
) -> dict[str, str]:
    """``resolve_display_names`` for account rows already loaded in memory."""
    return resolve_display_names(
        session, [(account.open_id, account.display_name) for account in accounts]
    )


def resolve_member_names(session: Session, open_ids: set[str] | list[str]) -> dict[str, str]:
    """Map open_id -> best known display name for the ids whose primary name is missing."""
    ids = list(dict.fromkeys(oid for oid in open_ids if oid))
    if not ids:
        return {}
    names: dict[str, str] = {}
    # Sibling profiles first: Feishu-synced names from the person's other chats.
    for open_id, name in session.execute(
        select(MemberProfile.open_id, MemberProfile.name)
        .where(MemberProfile.open_id.in_(ids))
        .order_by(MemberProfile.id.asc())
    ).all():
        clean = str(name or "").strip()
        if clean and open_id not in names:
            names[open_id] = clean
    missing = [oid for oid in ids if oid not in names]
    if missing:
        for open_id, display in session.execute(
            select(MemberAccount.open_id, MemberAccount.display_name).where(
                MemberAccount.open_id.in_(missing)
            )
        ).all():
            clean = str(display or "").strip()
            if clean:
                names[open_id] = clean
    return names
