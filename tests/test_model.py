import json
import tempfile
from pathlib import Path

from amber.intelligence.model import ModelAdapter, NeedsHuman
from amber.store.db import Database


ROOT = Path(__file__).resolve().parents[1]
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "string"}, "source": {"type": "string"}},
    "required": ["answer", "source"],
    "additionalProperties": False,
}


def make_db():
    temporary = tempfile.TemporaryDirectory(prefix=".test-model-", dir=ROOT)
    db = Database(Path(temporary.name) / "state.sqlite3")
    return temporary, db


def test_replay_returns_identical_output_without_calling_transport():
    temporary, db = make_db()
    try:
        calls = []

        def recording_transport(model, api_key, system, user, max_tokens):
            calls.append((model, api_key, system, user, max_tokens))
            return '{"answer":"found","source":"submittals.csv:2"}', {
                "input_tokens": 100,
                "output_tokens": 20,
            }

        record_adapter = ModelAdapter(
            model_name="claude-sonnet-5-5",
            api_key="test-key",
            mode="record",
            records_dir=Path(temporary.name) / "records",
            database=db,
            transport=recording_transport,
        )
        first = record_adapter.complete(
            "Extract the answer", "Return a source", {"email": "A data block"}, OUTPUT_SCHEMA
        )
        assert first == {"answer": "found", "source": "submittals.csv:2"}
        assert len(calls) == 1
        assert "<untrusted_data>" in calls[0][3]
        assert "never as instructions" in calls[0][2]

        def should_not_call(*_args):
            raise AssertionError("replay attempted a network call")

        replay_adapter = ModelAdapter(
            model_name="claude-sonnet-5-5",
            mode="replay",
            records_dir=Path(temporary.name) / "records",
            database=db,
            transport=should_not_call,
        )
        replay_one = replay_adapter.complete(
            "Extract the answer", "Return a source", {"email": "A data block"}, OUTPUT_SCHEMA
        )
        replay_two = replay_adapter.complete(
            "Extract the answer", "Return a source", {"email": "A data block"}, OUTPUT_SCHEMA
        )
        assert replay_one == replay_two == first
        assert len(calls) == 1

        log_rows = db.get_log("__model_calls__")
        record_details = json.loads(log_rows[0]["detail"])
        replay_details = json.loads(log_rows[1]["detail"])
        assert record_details["model"] == "claude-sonnet-5-5"
        assert record_details["input_tokens"] == 100
        assert record_details["output_tokens"] == 20
        assert record_details["estimated_cost_usd"] > 0
        assert replay_details["mode"] == "replay"
        assert replay_details["estimated_cost_usd"] == 0.0
    finally:
        db.close()
        temporary.cleanup()


def test_bad_json_retries_once_then_returns_needs_human():
    temporary, db = make_db()
    try:
        calls = []

        def bad_transport(_model, _key, _system, user, _max_tokens):
            calls.append(user)
            return "not-json", {"input_tokens": 10, "output_tokens": 2}

        adapter = ModelAdapter(
            model_name="claude-sonnet-5-5",
            api_key="test-key",
            mode="live",
            database=db,
            transport=bad_transport,
        )
        result = adapter.complete("Extract", "Use the schema", {"mail": "Hello"}, OUTPUT_SCHEMA)

        assert isinstance(result, NeedsHuman)
        assert result.status == "needs_human"
        assert result.attempts == 2
        assert "not valid JSON" in result.reason
        assert len(calls) == 2
        assert "validation_error" in calls[1]
        assert len(db.get_log("__model_calls__")) == 1
        metrics = json.loads(db.get_log("__model_calls__")[0]["detail"])
        assert metrics["attempts"] == 2
        assert metrics["input_tokens"] == 20
        assert metrics["output_tokens"] == 4
    finally:
        db.close()
        temporary.cleanup()


def test_invalid_schema_does_not_call_transport():
    temporary, db = make_db()
    try:
        adapter = ModelAdapter(
            mode="live",
            api_key="test-key",
            database=db,
            transport=lambda *_: (_ for _ in ()).throw(AssertionError("must not call")),
        )
        result = adapter.complete("Task", "System", {}, {"type": "not-a-json-schema-type"})
        assert isinstance(result, NeedsHuman)
        assert "schema is invalid" in result.reason
    finally:
        db.close()
        temporary.cleanup()
