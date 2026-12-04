from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles, deregister
from sqlalchemy.orm import Session

from app.db.models import DesktopNotice
from app.services.desktop_delivery import (
    DeliveryPreferences,
    acknowledge_notices,
    claim_notices,
)


def test_unconfirmed_notice_can_be_reclaimed_and_only_current_claim_can_confirm():
    engine = create_engine("sqlite://")

    @compiles(JSONB, "sqlite")
    def sqlite_jsonb(_element, _compiler, **_kwargs):
        return "JSON"

    try:
        DesktopNotice.__table__.create(engine)
        with Session(engine) as session:
            notice = DesktopNotice(
                id=1, dedupe_key="test", kind="papers", title="paper", body="paper",
                items=[], created_at=datetime.now(UTC),
            )
            session.add(notice)
            session.commit()
            prefs = DeliveryPreferences(paper_desktop=True)
            first, = claim_notices(session, prefs)
            assert notice.desktop_claimed_at is None
            assert claim_notices(session, prefs) == []
            notice.desktop_lease_until = datetime.now(UTC) - timedelta(seconds=1)
            session.commit()
            second, = claim_notices(session, prefs)
            assert first["lease_token"] != second["lease_token"]
            acknowledge_notices(session, first["lease_token"], [notice.id])
            assert notice.desktop_claimed_at is None
            acknowledge_notices(session, second["lease_token"], [notice.id])
            assert notice.desktop_claimed_at is not None and notice.read_at is None
            assert claim_notices(session, prefs) == []
    finally:
        deregister(JSONB)
        engine.dispose()
