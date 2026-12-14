"""The Zotero export must not hold row locks while the local model writes the note."""

from unittest.mock import Mock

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
    attempt = Mock()
    attempt.current.return_value = row
    attempt.checkpoint.side_effect = lambda s, _: s.commit()
    client = Mock()
    client.create_child_note.return_value = "NOTE"

    def draft(context, settings):
        events.append("draft")
        return "<p>reading</p>"

    monkeypatch.setattr(zotero_export, "prepare_reading_note", draft)
    result = zotero_export._write_paired_notes(
        session, Settings(_env_file=None), client, row, attempt
    )

    assert events[:2] == ["commit", "draft"], events
    assert result.note_html == "<p>reading</p>"
    assert result.note_key == "NOTE"


def test_paper_serialization_lock_does_not_block_foreign_key_inserts():
    session = Mock()
    session.get_bind.return_value.dialect.name = "postgresql"

    def lock_for(library, collection):
        row = ZoteroExport(
            id="exp", member_profile_id=1, paper_id=13, mode="web",
            library_id=library, collection_key=collection,
        )
        zotero_export._matching_pair(session, row)
        lock = session.execute.call_args.args[0].compile(dialect=postgresql.dialect())
        # Coordinate exporters without locking the paper referenced by member_feedback.
        assert "pg_advisory_xact_lock" in str(lock)
        assert "FOR UPDATE" not in str(lock) and "FOR NO KEY UPDATE" not in str(lock)
        return lock.params

    assert lock_for("1", "A") == lock_for("1", "B")
    assert lock_for("1", "A") != lock_for("2", "A")
