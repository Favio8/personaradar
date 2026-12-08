"""The Zotero export must not hold row locks while the local model writes the note."""

from unittest.mock import Mock

from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from app.core.config import Settings
from app.db.models_zotero import ZoteroExport
from app.services import zotero_export


def test_reading_note_is_drafted_after_releasing_locks(monkeypatch):
    # Holding the paper row lock while MiniCPM drafted the note blocked every feedback
    # insert referencing that paper, so the "喜欢" button spun until the note finished.
    row = ZoteroExport(
        id="exp", member_profile_id=1, paper_id=13, mode="web", library_id="1",
        item_key="ITEM", recommendation_note_key="REASON", note_context={"title": "Paper"},
        note_version="v1",
    )
    events: list[str] = []
    session = Mock()
    session.commit.side_effect = lambda: events.append("commit")
    session.scalar.return_value = None
    session.execute.return_value.scalar_one.return_value = row
    client = Mock()
    client.create_child_note.return_value = "NOTE"

    def draft(context, settings):
        events.append("draft")
        return "<p>reading</p>"

    monkeypatch.setattr(zotero_export, "prepare_reading_note", draft)
    result = zotero_export._write_paired_notes(
        session, Settings(_env_file=None), client, row, select(ZoteroExport)
    )

    assert events[:2] == ["commit", "draft"], events
    assert result.note_html == "<p>reading</p>"
    assert result.note_key == "NOTE"


def test_paper_serialization_lock_does_not_block_foreign_key_inserts():
    session = Mock()
    row = ZoteroExport(id="exp", member_profile_id=1, paper_id=13, mode="web", library_id="1")
    zotero_export._matching_pair(session, row)
    lock = session.execute.call_args.args[0].compile(dialect=postgresql.dialect())
    # FOR UPDATE conflicts with the KEY SHARE lock an INSERT into member_feedback takes.
    assert "FOR NO KEY UPDATE" in str(lock)
