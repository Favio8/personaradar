from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from pydantic import ValidationError
from sqlalchemy import JSON, BigInteger, CheckConstraint, Integer, MetaData, create_engine, select
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.base import Base
from app.db.models import FeishuChat, MemberProfile, ProfileEvent, ZoteroExport, ZoteroSetting
from app.services.profile_learning import daily_decay_all, record_zotero_saved_event


def test_zotero_settings(monkeypatch):
    for name in Settings.model_fields:
        if name.startswith("zotero_"):
            monkeypatch.delenv(name.upper(), raising=False)
    defaults = Settings(_env_file=None)
    assert defaults.zotero_mode == "disabled"
    assert defaults.zotero_local_base_url == "http://127.0.0.1:23119"
    assert defaults.zotero_api_key.get_secret_value() == ""
    assert defaults.zotero_library_id == defaults.zotero_default_collection_key == ""
    assert defaults.zotero_auto_export_must_read is False
    for mode in ("local", "web"):
        monkeypatch.setenv("ZOTERO_MODE", mode)
        assert Settings(_env_file=None).zotero_mode == mode
    monkeypatch.setenv("ZOTERO_LOCAL_BASE_URL", "http://localhost:23119")
    monkeypatch.setenv("ZOTERO_API_KEY", "test-only-secret")
    monkeypatch.setenv("ZOTERO_LIBRARY_ID", "123")
    monkeypatch.setenv("ZOTERO_DEFAULT_COLLECTION_KEY", "TESTKEY1")
    monkeypatch.setenv("ZOTERO_AUTO_EXPORT_MUST_READ", "true")
    configured = Settings(_env_file=None)
    assert configured.zotero_local_base_url == "http://localhost:23119"
    assert configured.zotero_api_key.get_secret_value() == "test-only-secret"
    assert "test-only-secret" not in configured.model_dump_json()
    assert configured.zotero_library_id == "123"
    assert configured.zotero_default_collection_key == "TESTKEY1"
    assert configured.zotero_auto_export_must_read is True
    monkeypatch.setenv("ZOTERO_MODE", "invalid")
    with pytest.raises(ValidationError, match="zotero_mode"):
        Settings(_env_file=None)


def test_zotero_metadata():
    settings = Base.metadata.tables["zotero_settings"]
    exports = Base.metadata.tables["zotero_exports"]
    assert settings is ZoteroSetting.__table__
    assert exports is ZoteroExport.__table__
    assert {(idx.name, idx.unique) for idx in settings.indexes} == {
        ("ix_zotero_settings_member_profile_id", True)
    }
    assert {c.name for c in exports.constraints if isinstance(c, CheckConstraint)} == {
        "ck_zotero_export_mode",
        "ck_zotero_export_trigger",
        "ck_zotero_export_status",
    }
    indexes = {idx.name: idx for idx in exports.indexes}
    assert indexes.keys() == {
        "uq_zotero_export_member_idem",
        "ix_zotero_exports_member_dedupe",
        "ix_zotero_exports_member_paper",
        "ix_zotero_exports_member_profile_id",
        "ix_zotero_exports_paper_id",
        "ix_zotero_exports_dedupe_key",
        "ix_zotero_exports_status",
    }
    idem = indexes["uq_zotero_export_member_idem"]
    assert idem.unique and idem.columns.keys() == ["member_profile_id", "idempotency_key"]
    assert str(idem.dialect_options["postgresql"]["where"]) == "idempotency_key IS NOT NULL"


def test_zotero_migration_head():
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    script = ScriptDirectory.from_config(config)
    assert script.get_heads() == ["8f4c2b9e1a6d"]
    assert script.get_revision("8f4c2b9e1a6d").down_revision == "7c9e4a1f2b3d"
    assert script.get_revision("7c9e4a1f2b3d").down_revision == "607bca5c0a21"
    assert script.get_revision("607bca5c0a21").down_revision == "52ad3107bf6c"
    assert script.get_revision("52ad3107bf6c").down_revision == "7c4e19d8a2b5"
    assert script.get_revision("7c4e19d8a2b5").down_revision == "6b3f0a7c12e9"


def test_manual_save_updates_inferred_once_per_member_and_paper():
    engine = create_engine("sqlite://")
    engine.dialect.colspecs = {**engine.dialect.colspecs, ARRAY: JSON, JSONB: JSON}
    metadata = MetaData()
    for model in (FeishuChat, MemberProfile, ProfileEvent):
        table = model.__table__.to_metadata(metadata)
        for column in table.columns:
            if isinstance(column.type, (JSONB, ARRAY)):
                column.type = JSON()
            elif isinstance(column.type, BigInteger):
                column.type = Integer()
    metadata.create_all(engine)
    with Session(engine, autoflush=False) as session:
        first = MemberProfile(open_id="reader")
        other = MemberProfile(open_id="another-reader")
        session.add_all([first, other])
        session.flush()
        event = record_zotero_saved_event(session, first.id, 42, [" ML ", "", "ml"])
        assert event.event_type == "zotero_saved"
        assert event.payload == {
            "topics": ["ML"],
            "paper_id": 42,
            "source": "zotero_manual",
            "weight_delta": 0.4,
        }
        session.commit()
        assert record_zotero_saved_event(session, first.id, 42, ["other"]) is None
        assert first.profile_data["inferred"]["directions"] == [{"name": "ML", "weight": 0.4}]
        assert list(session.scalars(select(ProfileEvent))) == [event]
        assert record_zotero_saved_event(session, other.id, 42) is not None
        assert record_zotero_saved_event(session, first.id, 43) is not None
        event.created_at = datetime.now(UTC) - timedelta(days=100)
        session.flush()
        daily_decay_all(session)
        assert record_zotero_saved_event(session, first.id, 42) is None
