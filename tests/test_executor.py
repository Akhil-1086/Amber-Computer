import shutil
import tempfile
from pathlib import Path

from amber.engine.approvals import ApprovalGate
from amber.engine.executor import Executor, ProposedAction
from amber.store.db import Database
from amber.tools.registry import create_default_registry


ROOT = Path(__file__).resolve().parents[1]


def make_executor():
    temporary = tempfile.TemporaryDirectory(prefix=".test-executor-", dir=ROOT)
    root = Path(temporary.name)
    data_dir = root / "data"
    shutil.copytree(ROOT / "data", data_dir)
    database = Database(root / "state.sqlite3")
    registry = create_default_registry(data_dir, root / "outbox", root / "tool_state")
    approvals = ApprovalGate(database)
    executor = Executor(database, registry, approvals)
    return temporary, database, approvals, executor, root / "outbox"


def send_action(body="Original draft"):
    return ProposedAction(
        idem_key="job-1:mail.send:SUB-001:vendor:1",
        job_id="job-1",
        step_id="step-1",
        tool="mail.send",
        payload={
            "to": "mira@copperfinch.example.com",
            "subject": "SUB-001 follow-up",
            "body": body,
            "idempotency_key": "job-1:mail.send:SUB-001:vendor:1",
        },
        reason="Submittal is overdue",
        sources=("submittals.csv:2",),
        consequence="Schedule may be affected if it remains outstanding.",
    )


def test_irreversible_action_waits_for_approval_then_executes_once():
    temporary, db, approvals, executor, outbox = make_executor()
    try:
        proposal = send_action()
        pending = executor.execute(proposal)
        assert pending.status == "awaiting_approval"
        assert pending.result["payload"] == dict(proposal.payload)
        assert not outbox.exists() or list(outbox.glob("*.eml")) == []

        first_click = approvals.approve(pending.approval_id, "Akhil", "Reviewed the cited row")
        second_click = approvals.approve(pending.approval_id, "Someone else", "Second click")
        assert first_click.status == "approved" and first_click.changed
        assert second_click.status == "approved" and not second_click.changed
        assert db.get_approval(pending.approval_id)["approver"] == "Akhil"

        sent = executor.execute(proposal)
        repeated = executor.execute(proposal)
        assert sent.status == "succeeded"
        assert repeated.status == "succeeded"
        assert sent.result == repeated.result
        assert len(list(outbox.glob("*.eml"))) == 1
    finally:
        db.close()
        temporary.cleanup()


def test_payload_change_expires_approval_and_blocks_execution():
    temporary, db, approvals, executor, outbox = make_executor()
    try:
        original = send_action()
        pending = executor.execute(original)
        approvals.approve(pending.approval_id, "Akhil", "Approved original draft")

        changed = send_action("Changed draft after approval")
        result = executor.execute(changed)
        assert result.status == "awaiting_approval"
        assert result.approval_id != pending.approval_id
        assert db.get_approval(pending.approval_id)["status"] == "expired"
        assert db.get_approval(result.approval_id)["status"] == "pending"
        assert not outbox.exists() or list(outbox.glob("*.eml")) == []

        late_click = approvals.approve(pending.approval_id, "Akhil", "Old approval")
        assert late_click.status == "expired" and not late_click.changed
    finally:
        db.close()
        temporary.cleanup()


def test_rejected_payload_is_not_reproposed_unchanged():
    temporary, db, approvals, executor, outbox = make_executor()
    try:
        proposal = send_action()
        pending = executor.execute(proposal)
        decision = approvals.reject(pending.approval_id, "Akhil", "Incorrect recipient")
        assert decision.status == "rejected" and decision.changed
        again = executor.execute(proposal)
        assert again.status == "blocked"
        assert len(db.get_approvals(proposal.idem_key)) == 1
        assert not outbox.exists() or list(outbox.glob("*.eml")) == []
    finally:
        db.close()
        temporary.cleanup()
