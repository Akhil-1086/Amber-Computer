import shutil
import tempfile
from dataclasses import replace
from datetime import date
from pathlib import Path

from amber.engine.approvals import ApprovalGate
from amber.engine.executor import Executor, ProposedAction
from amber.engine.recovery import RecoveryManager
from amber.sim.clock import SimulatedClock
from amber.store.db import Database
from amber.tools.registry import ToolRegistry, create_default_registry


ROOT = Path(__file__).resolve().parents[1]


def make_environment():
    temporary = tempfile.TemporaryDirectory(prefix=".test-recovery-", dir=ROOT)
    root = Path(temporary.name)
    data_dir = root / "data"
    shutil.copytree(ROOT / "data", data_dir)
    db_path = root / "state.sqlite3"
    db = Database(db_path)
    registry = create_default_registry(data_dir, root / "outbox", root / "tool_state")
    clock = SimulatedClock(db, start_date=date(2026, 12, 5))
    return temporary, root, db, registry, clock


def action():
    return ProposedAction(
        idem_key="job-recovery:mail.send:SUB-001:vendor:1",
        job_id="job-recovery",
        step_id="step-1",
        tool="mail.send",
        payload={
            "to": "mira@copperfinch.example.com",
            "subject": "SUB-001 follow-up",
            "body": "Please send SUB-001.",
            "idempotency_key": "job-recovery:mail.send:SUB-001:vendor:1",
        },
        reason="Submittal is late",
        sources=("submittals.csv:2",),
    )


def approve_and_mark_executing(db, registry, proposal):
    approvals = ApprovalGate(db)
    executor = Executor(db, registry, approvals)
    pending = executor.execute(proposal)
    assert pending.status == "awaiting_approval"
    approvals.approve(pending.approval_id, "Akhil", "Approved for recovery test")
    db.set_action_status(proposal.idem_key, "executing", None)
    return pending


def test_crash_after_save_before_send_recovers_to_approved_then_sends_once():
    temporary, root, db, registry, clock = make_environment()
    proposal = action()
    try:
        approve_and_mark_executing(db, registry, proposal)
        db.close()  # Simulate process exit after saving executing, before the tool call.

        restarted_db = Database(root / "state.sqlite3")
        restarted_registry = create_default_registry(root / "data", root / "outbox", root / "tool_state")
        restarted_clock = SimulatedClock(restarted_db, start_date=date(2030, 1, 1))
        report = RecoveryManager(restarted_db, restarted_registry, restarted_clock).recover("job-recovery")
        assert report.actions[0].status == "approved"
        assert report.actions[0].needs_human is False

        sent = Executor(restarted_db, restarted_registry).execute(proposal)
        assert sent.status == "succeeded"
        assert len(list((root / "outbox").glob("*.eml"))) == 1
        restarted_db.close()
    finally:
        try:
            db.close()
        except Exception:
            pass
        temporary.cleanup()


def test_crash_after_send_before_save_recovers_as_succeeded_without_resend():
    temporary, root, db, registry, clock = make_environment()
    proposal = action()
    try:
        approve_and_mark_executing(db, registry, proposal)
        tool = registry.get("mail.send")
        tool.call(dict(proposal.payload))  # Local outbox send completed before simulated crash.
        db.close()  # The action row still says executing.

        restarted_db = Database(root / "state.sqlite3")
        restarted_registry = create_default_registry(root / "data", root / "outbox", root / "tool_state")
        restarted_clock = SimulatedClock(restarted_db, start_date=date(2030, 1, 1))
        report = RecoveryManager(restarted_db, restarted_registry, restarted_clock).recover("job-recovery")
        assert report.actions[0].status == "succeeded"

        result = Executor(restarted_db, restarted_registry).execute(proposal)
        assert result.status == "succeeded"
        assert len(list((root / "outbox").glob("*.eml"))) == 1
        restarted_db.close()
    finally:
        try:
            db.close()
        except Exception:
            pass
        temporary.cleanup()


def test_expired_job_locks_are_released_using_simulated_date():
    temporary, _, db, registry, clock = make_environment()
    try:
        db.create_job("expired", "test", lock_owner="worker-a", lock_until="2026-12-04")
        db.create_job("current", "test", lock_owner="worker-b", lock_until="2026-12-06")

        report = RecoveryManager(db, registry, clock).recover()

        assert report.released_locks == ("expired",)
        assert db.get_job("expired")["lock_owner"] is None
        assert db.get_job("current")["lock_owner"] == "worker-b"
    finally:
        db.close()
        temporary.cleanup()


def test_failed_find_by_key_leaves_action_unknown_for_person():
    temporary, _, db, registry, clock = make_environment()
    try:
        proposal = action()
        approve_and_mark_executing(db, registry, proposal)
        original_tool = registry.get("mail.send")

        def failed_lookup(_key):
            raise OSError("outbox search unavailable")

        unavailable_registry = ToolRegistry()
        unavailable_registry.register(replace(original_tool, find_by_key=failed_lookup))
        report = RecoveryManager(db, unavailable_registry, clock).recover("job-recovery")

        assert report.actions[0].status == "unknown"
        assert report.actions[0].needs_human
        assert db.get_action(proposal.idem_key)["status"] == "unknown"
    finally:
        db.close()
        temporary.cleanup()
