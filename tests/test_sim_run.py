import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

import pytest

from amber.engine.approvals import ApprovalGate
from amber.engine.executor import Executor, ProposedAction
from amber.engine.recovery import RecoveryManager
from amber.sim.clock import SimulatedClock
from amber.sim.run import Simulator, load_event_script
from amber.store.db import Database
from amber.tools.registry import create_default_registry


ROOT = Path(__file__).resolve().parents[1]


def make_action():
    key = "sim-crash:mail.send:SUB-001:vendor:1"
    return ProposedAction(
        idem_key=key,
        job_id="sim-crash",
        step_id="step-send",
        tool="mail.send",
        payload={
            "to": "mira@copperfinch.example.com",
            "subject": "SUB-001 follow-up",
            "body": "Please send SUB-001.",
            "idempotency_key": key,
        },
        reason="Test restart safety",
        sources=("submittals.csv:2",),
    )


def test_default_script_runs_seven_days_and_applies_expected_events():
    temporary = tempfile.TemporaryDirectory(prefix=".test-sim-run-", dir=ROOT)
    root = Path(temporary.name)
    shutil.copytree(ROOT / "data", root / "data")
    db = Database(root / "state.sqlite3")
    registry = create_default_registry(root / "data", root / "outbox", root / "tool_state")
    clock = SimulatedClock(db, start_date=date(2026, 12, 5))
    try:
        result = Simulator(clock, registry, database=db).run()

        assert result.start_date == "2026-12-05"
        assert result.end_date == "2026-12-11"
        assert len(result.events) == 7
        assert [event.event_type for event in result.events].count("email") == 5
        assert next(event for event in result.events if event.event_type == "schedule_change").result["rows"][0]["values"]["required_on_site_date"] == "2027-02-01"
        failure_probe = {
            "to": "mira@copperfinch.example.com",
            "subject": "failure probe",
            "body": "probe",
            "idempotency_key": "failure-probe",
        }
        with pytest.raises(RuntimeError, match="Simulated failure for mail.send"):
            registry.call("mail.send", failure_probe)
        with pytest.raises(RuntimeError, match="Simulated failure for mail.send"):
            registry.call("mail.send", failure_probe)
        assert registry.call("mail.send", failure_probe)["status"] == "sent"
        assert len(list((root / "outbox").glob("*.eml"))) == 1
    finally:
        db.close()
        temporary.cleanup()


def run_crash_case(crash_at: str):
    temporary = tempfile.TemporaryDirectory(prefix=".test-sim-crash-", dir=ROOT)
    root = Path(temporary.name)
    shutil.copytree(ROOT / "data", root / "data")
    db = Database(root / "state.sqlite3")
    registry = create_default_registry(root / "data", root / "outbox", root / "tool_state")
    db.create_job("sim-crash", "Crash recovery test")
    action = make_action()
    executor = Executor(db, registry)
    pending = executor.execute(action)
    assert pending.status == "awaiting_approval"
    ApprovalGate(db).approve(pending.approval_id, "test-person", "approved")
    db.close()

    child = """
import sys
from pathlib import Path
from amber.engine.executor import Executor, ProposedAction
from amber.sim.clock import SimulatedClock
from amber.sim.run import Simulator
from amber.store.db import Database
from amber.tools.registry import create_default_registry
root = Path(sys.argv[1])
key = 'sim-crash:mail.send:SUB-001:vendor:1'
action = ProposedAction(key, 'sim-crash', 'step-send', 'mail.send', {
    'to': 'mira@copperfinch.example.com', 'subject': 'SUB-001 follow-up',
    'body': 'Please send SUB-001.', 'idempotency_key': key,
}, reason='Test restart safety', sources=('submittals.csv:2',))
db = Database(root / 'state.sqlite3')
registry = create_default_registry(root / 'data', root / 'outbox', root / 'tool_state')
Simulator(SimulatedClock(db), registry)
Executor(db, registry).execute(action)
sys.exit(1)
"""
    environment = os.environ.copy()
    environment["CRASH_AT"] = crash_at
    process = subprocess.run(
        [sys.executable, "-c", child, str(root)],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return temporary, root, process


def test_before_and_after_send_crash_recover_without_duplicate():
    for crash_at, expected_code in (("before_send", 86), ("after_send", 87)):
        temporary, root, process = run_crash_case(crash_at)
        db = None
        try:
            assert process.returncode == expected_code, process.stderr
            db = Database(root / "state.sqlite3")
            registry = create_default_registry(root / "data", root / "outbox", root / "tool_state")
            clock = SimulatedClock(db, start_date=date(2030, 1, 1))
            recovery = RecoveryManager(db, registry, clock).recover("sim-crash")
            assert len(recovery.actions) == 1
            assert recovery.actions[0].status == ("approved" if crash_at == "before_send" else "succeeded")
            result = Executor(db, registry).execute(make_action())
            assert result.status == "succeeded"
            assert len(list((root / "outbox").glob("*.eml"))) == 1
            assert db.get_action(make_action().idem_key)["status"] == "succeeded"
        finally:
            if db is not None:
                db.close()
            temporary.cleanup()


def test_script_loader_rejects_invalid_tool_failure_event():
    temporary = tempfile.TemporaryDirectory(prefix=".test-invalid-events-", dir=ROOT)
    try:
        script = Path(temporary.name) / "invalid.yaml"
        script.write_text("days:\n  - day: 1\n    events:\n      - type: tool_failure\n        tool: mail.send\n", encoding="utf-8")

        with pytest.raises(ValueError, match="requires tool and times"):
            load_event_script(script)
    finally:
        temporary.cleanup()
