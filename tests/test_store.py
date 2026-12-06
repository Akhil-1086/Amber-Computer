import sqlite3
import tempfile
from pathlib import Path

import pytest

from amber.store.db import Database


ROOT = Path(__file__).resolve().parents[1]


def make_db():
    temporary = tempfile.TemporaryDirectory(prefix=".test-store-", dir=ROOT)
    db = Database(Path(temporary.name) / "state.sqlite3")
    return temporary, db


def test_duplicate_idempotency_key_is_rejected():
    temporary, db = make_db()
    try:
        assert db._connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        db.add_action("job:send:SUB-001:vendor@example.com:1", "job-1", "step-1", "mail.send", "{}", "hash", "proposed")
        with pytest.raises(sqlite3.IntegrityError):
            db.add_action("job:send:SUB-001:vendor@example.com:1", "job-1", "step-1", "mail.send", "{}", "hash", "proposed")
    finally:
        db.close()
        temporary.cleanup()


def test_log_rows_are_append_only():
    temporary, db = make_db()
    try:
        seq = db.append_log("job-1", "2026-12-05T10:00:00Z", "engine", "created", "first")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db._connection.execute("UPDATE log SET detail = 'changed' WHERE seq = ?", (seq,))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db._connection.execute("DELETE FROM log WHERE seq = ?", (seq,))
        assert db.get_log("job-1")[0]["detail"] == "first"
    finally:
        db.close()
        temporary.cleanup()


def test_explicit_transaction_rolls_back_on_error():
    temporary, db = make_db()
    try:
        with pytest.raises(RuntimeError, match="force rollback"):
            with db.transaction():
                db.create_job("job-rollback", "sample request")
                db.append_log("job-rollback", "2026-12-05T10:00:00Z", "engine", "created", "temporary")
                raise RuntimeError("force rollback")
        assert db.get_job("job-rollback") is None
        assert db.get_log("job-rollback") == []
    finally:
        db.close()
        temporary.cleanup()
