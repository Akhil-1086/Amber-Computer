import tempfile
from pathlib import Path

from amber.intelligence.model import ModelAdapter
from amber.intelligence.reply_reader import ReplyReader
from amber.store.db import Database


ROOT = Path(__file__).resolve().parents[1]

MESSAGE = {
    "id": "MAIL-001",
    "thread": "THREAD-SUB-001",
    "sender": "Mira Sol <mira@copperfinch.example.com>",
    "date": "2026-12-06T09:00:00+05:30",
    "subject": "SUB-001 status",
    "body": "We expect to send SUB-001 on 2026-12-11.",
    "attachments": [],
}
VENDOR = {
    "vendor_id": "VEN-001",
    "name": "Copper Finch Systems",
    "email": "mira@copperfinch.example.com",
    "alternate_email": "niko@copperfinch.example.com",
}


def read_with_replay(output, message=MESSAGE, vendor=VENDOR):
    temporary = tempfile.TemporaryDirectory(prefix=".test-reply-reader-", dir=ROOT)
    db = Database(Path(temporary.name) / "state.sqlite3")
    records_dir = Path(temporary.name) / "records"
    adapter = ModelAdapter(
        model_name="claude-sonnet-5-5",
        mode="replay",
        records_dir=records_dir,
        database=db,
        transport=lambda *_: (_ for _ in ()).throw(AssertionError("replay must not call network")),
    )
    reader = ReplyReader(adapter)
    task, system, data, schema = reader.model_request(message, vendor)
    input_hash = adapter._input_hash(adapter.model_name, task, system, data, schema)
    adapter._save_record(input_hash, {
        "input_hash": input_hash,
        "provider": "anthropic",
        "model": adapter.model_name,
        "status": "ok",
        "output": output,
        "raw_reply": "fixed test replay response",
        "error": None,
        "attempts": 1,
        "input_tokens": 50,
        "output_tokens": 20,
        "elapsed_seconds": 0.1,
        "estimated_cost_usd": 0.0003,
    })
    return temporary, db, reader


def test_promise_date_quote_is_extracted_and_verified_from_replay():
    temporary, db, reader = read_with_replay({
        "message_id": "MAIL-001",
        "items": [{
            "submittal_id": "SUB-001",
            "intent": "promise_date",
            "date": "2026-12-11",
            "quote": "We expect to send SUB-001 on 2026-12-11.",
            "confidence": 0.94,
        }],
    })
    try:
        report = reader.read(MESSAGE, VENDOR)
        assert report.status == "ok"
        assert report.result.items[0].intent == "promise_date"
        assert report.result.items[0].date == "2026-12-11"
        assert report.result.items[0].quote in MESSAGE["body"]
        assert all(check.status == "pass" for check in report.checks)
        assert len(db.get_log("__model_calls__")) == 1
    finally:
        db.close()
        temporary.cleanup()


def test_made_up_quote_is_flagged_from_replay():
    temporary, db, reader = read_with_replay({
        "message_id": "MAIL-001",
        "items": [{
            "submittal_id": "SUB-001",
            "intent": "promise_date",
            "date": "2026-12-11",
            "quote": "We guarantee delivery on 2026-12-11.",
            "confidence": 0.99,
        }],
    })
    try:
        report = reader.read(MESSAGE, VENDOR)
        assert report.status == "needs_human"
        quote_check = next(check for check in report.checks if check.name == "quotes_verbatim")
        assert quote_check.status == "fail"
        assert "does not appear verbatim" in quote_check.reason
    finally:
        db.close()
        temporary.cleanup()


def test_unknown_sender_is_flagged():
    unknown = {**MESSAGE, "sender": "stranger@example.net"}
    temporary, db, reader = read_with_replay({
        "message_id": "MAIL-001",
        "items": [{
            "submittal_id": "SUB-001",
            "intent": "promise_date",
            "date": "2026-12-11",
            "quote": "We expect to send SUB-001 on 2026-12-11.",
            "confidence": 0.9,
        }],
    }, message=unknown)
    try:
        report = reader.read(unknown, VENDOR)
        assert report.status == "needs_human"
        sender_check = next(check for check in report.checks if check.name == "sender_belongs_to_vendor")
        assert sender_check.status == "fail"
    finally:
        db.close()
        temporary.cleanup()
