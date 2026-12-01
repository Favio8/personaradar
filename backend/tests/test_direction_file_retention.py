import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from app.services.direction_files import cleanup_expired, read_file, save_upload
from app.services.research_directions import DirectionError
from tests import test_research_directions as direction_fixtures

rd_db = direction_fixtures.rd_db
seeded = direction_fixtures.seeded
settings = direction_fixtures.settings
pytestmark = pytest.mark.integration


def test_private_upload_ownership_expiry_and_orphan_cleanup(rd_db, seeded, settings):
    root = Path(settings.rd_upload_dir)
    with rd_db() as session:
        row = save_upload(
            session,
            seeded["account_id"],
            filename="研究论文.pdf",
            content_type="application/pdf",
            data=b"%PDF-fixture",
            settings=settings,
        )
        session.commit()
        digest = row.sha256
        assert read_file(session, seeded["account_id"], row.id) == b"%PDF-fixture"
        with pytest.raises(DirectionError) as foreign:
            read_file(session, seeded["account_id"] + 1, row.id)
        assert foreign.value.status_code == 404
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        session.commit()
        with pytest.raises(DirectionError):
            read_file(session, seeded["account_id"], row.id)
        orphan = root / str(seeded["account_id"]) / (uuid4().hex + ".pdf")
        orphan.write_bytes(b"%PDF-orphan")
        old = (datetime.now(UTC) - timedelta(days=3)).timestamp()
        os.utime(orphan, (old, old))
        keep = orphan.parent / "not-a-generated-upload.pdf"
        keep.write_bytes(b"keep")
        os.utime(keep, (old, old))
        assert cleanup_expired(session, settings=settings) == 2
        session.commit()
        assert not (root / row.storage_key).exists()
        assert not orphan.exists()
        assert keep.exists()
        assert row.sha256 == digest and row.deleted_at is not None


@pytest.mark.parametrize(
    "name,data", [("paper.txt", b"%PDF-valid-header"), ("paper.pdf", b"not PDF")]
)
def test_invalid_upload_never_writes_a_file(rd_db, seeded, settings, name, data):
    with rd_db() as session:
        with pytest.raises(DirectionError):
            save_upload(
                session,
                seeded["account_id"],
                filename=name,
                content_type="application/pdf",
                data=data,
                settings=settings,
            )
        assert not list(Path(settings.rd_upload_dir).glob("*/*.pdf"))
