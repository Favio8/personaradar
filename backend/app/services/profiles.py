from sqlalchemy import func, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, object_session

from app.db.models import FeishuChat, MemberProfile
from app.services.commands import split_topics


def ensure_chat(session: Session, chat_id: str, tenant_key: str | None = None) -> FeishuChat:
    statement = insert(FeishuChat).values(chat_id=chat_id, tenant_key=tenant_key)
    chat_id_value = session.scalar(
        statement.on_conflict_do_update(
            index_elements=[FeishuChat.chat_id],
            set_={
                "tenant_key": func.coalesce(FeishuChat.tenant_key, statement.excluded.tenant_key)
            },
        ).returning(FeishuChat.id)
    )
    chat = session.get(FeishuChat, chat_id_value)
    if chat is None:
        raise RuntimeError("Feishu chat upsert did not return a row")
    return chat


def ensure_profile(
    session: Session,
    chat_id: str,
    open_id: str,
    user_id: str | None = None,
    name: str | None = None,
) -> MemberProfile:
    statement = insert(MemberProfile).values(
        primary_chat_id=chat_id,
        open_id=open_id,
        user_id=user_id,
        name=name,
    )
    profile_id = session.scalar(
        statement.on_conflict_do_update(
            index_elements=[MemberProfile.open_id],
            set_={
                "primary_chat_id": func.coalesce(
                    MemberProfile.primary_chat_id, statement.excluded.primary_chat_id
                ),
                "user_id": func.coalesce(statement.excluded.user_id, MemberProfile.user_id),
                "name": func.coalesce(statement.excluded.name, MemberProfile.name),
            },
        ).returning(MemberProfile.id)
    )
    profile = session.get(MemberProfile, profile_id)
    if profile is None:
        raise RuntimeError("Member profile upsert did not return a row")
    from app.services.member_chats import ensure_subscription

    ensure_subscription(session, chat_id, profile.id, source="feishu_sync")
    return profile


def _lock_profile_for_mutation(
    profile: MemberProfile,
    *,
    session: Session | None = None,
    refresh_field: str | None = None,
) -> None:
    """Lock the MemberProfile row FOR UPDATE and merge fresh JSONB/list state."""
    resolved = session if session is not None else object_session(profile)
    session_obj: object = resolved
    if not isinstance(session_obj, Session) or profile.id is None:
        return
    state = sa_inspect(profile, raiseerr=False)
    data_dirty = bool(state is not None and state.attrs.profile_data.history.has_changes())
    field_dirty = bool(
        refresh_field is not None
        and state is not None
        and getattr(state.attrs, refresh_field).history.has_changes()
    )
    with session_obj.no_autoflush:
        row = session_obj.execute(
            select(
                MemberProfile.keywords,
                MemberProfile.negative_keywords,
                MemberProfile.profile_data,
            )
            .where(MemberProfile.id == profile.id)
            .with_for_update()
        ).one_or_none()
    if row is None:
        return
    latest_keywords, latest_negatives, latest_data = row
    if not data_dirty and isinstance(latest_data, dict):
        profile.profile_data = dict(latest_data)
    if refresh_field == "keywords" and not field_dirty and isinstance(latest_keywords, list):
        profile.keywords = list(latest_keywords)
    elif (
        refresh_field == "negative_keywords"
        and not field_dirty
        and isinstance(latest_negatives, list)
    ):
        profile.negative_keywords = list(latest_negatives)


def set_direction(profile: MemberProfile, direction: str) -> None:
    _lock_profile_for_mutation(profile)
    profile.research_direction = direction.strip()
    profile.keywords = split_topics(direction)
    from app.services.profile_learning import sync_explicit_layer

    sync_explicit_layer(profile)
    propagate_explicit_profile(profile)


def add_keywords(profile: MemberProfile, value: str) -> list[str]:
    _lock_profile_for_mutation(profile, refresh_field="keywords")
    profile.keywords = list(dict.fromkeys([*profile.keywords, *split_topics(value)]))
    from app.services.profile_learning import sync_explicit_layer

    sync_explicit_layer(profile)
    propagate_explicit_profile(profile)
    return profile.keywords


def add_negative_keywords(profile: MemberProfile, value: str) -> list[str]:
    _lock_profile_for_mutation(profile, refresh_field="negative_keywords")
    profile.negative_keywords = list(
        dict.fromkeys([*profile.negative_keywords, *split_topics(value)])
    )
    from app.services.profile_learning import sync_explicit_layer

    sync_explicit_layer(profile)
    propagate_explicit_profile(profile)
    return profile.negative_keywords


def render_profile(profile: MemberProfile) -> str:
    direction = profile.research_direction or "未设置"
    keywords = "、".join(profile.keywords) or "无"
    negatives = "、".join(profile.negative_keywords) or "无"
    return f"研究方向：{direction}\n订阅关键词：{keywords}\n不看关键词：{negatives}"


def inherit_explicit_profile(session: Session, profile: MemberProfile) -> bool:
    """Fill a blank per-chat profile from the person's most recent other chat.

    Explicit settings (direction, keywords, negative keywords) belong to the
    person, so a profile created in a new chat starts from the person's
    latest settings instead of blank. Learning layers and recommendation
    history stay per chat.
    """
    if profile.research_direction or profile.keywords or profile.negative_keywords:
        return False
    donors = session.scalars(
        select(MemberProfile)
        .where(
            MemberProfile.open_id == profile.open_id,
            MemberProfile.id != profile.id,
        )
        .order_by(MemberProfile.updated_at.desc())
    ).all()
    from app.services.profile_learning import sync_explicit_layer

    for donor in donors:
        if not (donor.research_direction or donor.keywords or donor.negative_keywords):
            continue
        _lock_profile_for_mutation(profile, session=session)
        profile.research_direction = donor.research_direction
        profile.keywords = list(donor.keywords or [])
        profile.negative_keywords = list(donor.negative_keywords or [])
        sync_explicit_layer(profile)
        return True
    return False


def propagate_explicit_profile(profile: MemberProfile) -> int:
    """Push the person's explicit settings to their profiles in other chats.

    Returns the number of sibling profiles updated. Detached profiles (no
    session attached) are skipped; keyword lists are copied by value so the
    siblings never share mutable state.
    """
    session = object_session(profile)
    if session is None or profile.id is None or profile.open_id is None:
        return 0
    siblings = session.scalars(
        select(MemberProfile)
        .where(
            MemberProfile.open_id == profile.open_id,
            MemberProfile.id != profile.id,
        )
        .order_by(MemberProfile.id)
        .with_for_update()
    ).all()
    if not siblings:
        return 0
    from app.services.profile_learning import sync_explicit_layer

    for sibling in siblings:
        sibling.research_direction = profile.research_direction
        sibling.keywords = list(profile.keywords or [])
        sibling.negative_keywords = list(profile.negative_keywords or [])
        sync_explicit_layer(sibling)
    return len(siblings)
