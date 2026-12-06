import shutil
import tempfile
from email import policy
from email.parser import BytesParser
from pathlib import Path

from amber.tools.registry import Risk, create_default_registry


ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"


def make_fixture():
    temporary = tempfile.TemporaryDirectory(prefix=".test-tools-", dir=ROOT)
    base = Path(temporary.name)
    data_dir = base / "data"
    shutil.copytree(DATA_DIR, data_dir)
    registry = create_default_registry(
        data_dir=data_dir,
        outbox_dir=base / "outbox",
        tool_state_dir=base / "tool_state",
    )
    return temporary, data_dir, base / "outbox", registry


def test_same_mail_idempotency_key_writes_one_message_and_returns_first_result():
    temporary, _, outbox, registry = make_fixture()
    try:
        first = registry.call("mail.send", {
            "to": "mira@copperfinch.example.com",
            "subject": "SUB-001 follow-up",
            "body": "Please send the package.",
            "idempotency_key": "job-1:send:SUB-001:vendor:1",
        })
        second = registry.call("mail.send", {
            "to": "other@example.com",
            "subject": "Changed draft",
            "body": "This changed payload must not send.",
            "idempotency_key": "job-1:send:SUB-001:vendor:1",
        })

        assert first == second
        files = list(outbox.glob("*.eml"))
        assert len(files) == 1
        message = BytesParser(policy=policy.default).parsebytes(files[0].read_bytes())
        assert message["X-Amber-Idempotency-Key"] == "job-1:send:SUB-001:vendor:1"
        assert "This changed draft" not in message.get_content()
    finally:
        temporary.cleanup()


def test_read_tools_return_line_level_source_references():
    temporary, _, _, registry = make_fixture()
    try:
        log = registry.call("log.query", {"submittal_id": "SUB-014"})
        schedule = registry.call("schedule.query", {"submittal_id": "SUB-014"})
        file_lines = registry.call("files.read", {"path": "submittals.csv", "start_line": 2, "end_line": 2})
        mail = registry.call("mail.search", {"thread": "THREAD-SUB-001"})

        assert log["rows"][0]["source_ref"] == "submittals.csv:15"
        assert schedule["rows"][0]["source_ref"] == "schedule.csv:15"
        assert file_lines["lines"][0]["source_ref"] == "submittals.csv:2"
        assert mail["messages"][0]["source_ref"] == "mailbox/MAIL-001.json:1"
    finally:
        temporary.cleanup()


def test_registry_exposes_schemas_risk_and_key_lookup_support():
    temporary, _, _, registry = make_fixture()
    try:
        mail_send = registry.get("mail.send")
        assert mail_send.risk is Risk.IRREVERSIBLE
        assert mail_send.find_by_key is not None
        assert "properties" in mail_send.input_schema
        assert "properties" in mail_send.output_schema
        assert {tool["name"] for tool in registry.list_tools()} == {
            "mail.search", "mail.read", "mail.send", "log.query", "log.update", "schedule.query", "files.read",
            "po.query", "delivery.query",
        }
    finally:
        temporary.cleanup()


def test_log_update_saves_old_value_and_replays_by_key():
    temporary, _, _, registry = make_fixture()
    try:
        request = {
            "submittal_id": "SUB-001",
            "field": "status",
            "new_value": "submitted",
            "idempotency_key": "job-1:update:SUB-001:1",
        }
        first = registry.call("log.update", request)
        second = registry.call("log.update", {**request, "new_value": "approved"})
        assert first == second
        assert first["old_value"] == "not_submitted"
        assert first["new_value"] == "submitted"
    finally:
        temporary.cleanup()
