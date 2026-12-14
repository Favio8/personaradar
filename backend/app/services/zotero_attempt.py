"""Fence receipt writes after slow remote operations without locking during I/O."""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models_zotero import ZoteroExport


class ExportSuperseded(Exception):
    """A recovery task or a newer worker has taken over this receipt."""


@dataclass
class ExportAttempt:
    export_id: str
    stamp: datetime

    def current(self, session: Session, *, lock: bool = False) -> ZoteroExport:
        query = (
            select(ZoteroExport)
            .where(
                ZoteroExport.id == self.export_id,
                ZoteroExport.status == "running",
                ZoteroExport.updated_at == self.stamp,
            )
            .execution_options(populate_existing=True)
        )
        row = session.scalar(query.with_for_update() if lock else query)
        if row is None:
            raise ExportSuperseded
        return row

    def checkpoint(self, session: Session, row: ZoteroExport) -> None:
        # Read only the timestamp to avoid refreshing away uncommitted remote keys.
        with session.no_autoflush:
            stored = session.scalar(
                select(ZoteroExport.updated_at)
                .where(
                    ZoteroExport.id == self.export_id,
                    ZoteroExport.status == "running",
                )
                .with_for_update()
            )
        if stored is None or stored.replace(tzinfo=stored.tzinfo or UTC) != self.stamp.replace(
            tzinfo=self.stamp.tzinfo or UTC
        ):
            raise ExportSuperseded
        stamp = datetime.now(UTC)
        row.updated_at = stamp
        session.commit()
        self.stamp = stamp
