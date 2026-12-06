import tempfile
from datetime import date
from pathlib import Path

import pytest

from amber.engine.orchestrator import (
    InvalidStepTransition,
    Orchestrator,
    StepOutcome,
)
from amber.engine.recovery import RecoveryManager
from amber.sim.clock import SimulatedClock
from amber.store.db import Database
from amber.tools.registry import ToolRegistry


ROOT = Path(__file__).resolve().parents[1]


def make_orchestrator(handler, event_handlers=None):
    temporary = tempfile.TemporaryDirectory(prefix=".test-orchestrator-", dir=ROOT)
    db = Database(Path(temporary.name) / "state.sqlite3")
    clock = SimulatedClock(db, start_date=date(2026, 12, 5))
    registry = ToolRegistry()
    recovery = RecoveryManager(db, registry, clock)
    orchestrator = Orchestrator(db, clock, recovery, handler, event_handlers)
    return temporary, db, clock, orchestrator


def test_three_step_job_waits_wakes_and_finishes():
    def handler(step):
        if step["id"] == "step-2" and step["attempts"] == 1:
            return StepOutcome("waiting", wake_date="2026-12-06", detail="Waiting for vendor reply")
        return StepOutcome("done", detail="Work completed")

    temporary, db, clock, orchestrator = make_orchestrator(handler)
    try:
        db.create_job("job-1", "Run three sequential steps")
        db.add_step("step-1", "job-1", "first")
        db.add_step("step-2", "job-1", "wait_for_reply", depends_on="step-1")
        db.add_step("step-3", "job-1", "final", depends_on="step-2")

        first_tick = orchestrator.tick("job-1")
        statuses = {step["id"]: step["status"] for step in db.get_steps("job-1")}
        assert first_tick.status == "waiting"
        assert statuses == {"step-1": "done", "step-2": "waiting", "step-3": "pending"}

        clock.advance(1)
        second_tick = orchestrator.tick("job-1")
        statuses = {step["id"]: step["status"] for step in db.get_steps("job-1")}
        assert second_tick.status == "done"
        assert statuses == {"step-1": "done", "step-2": "done", "step-3": "done"}
    finally:
        db.close()
        temporary.cleanup()


def test_illegal_step_transition_raises():
    temporary, db, _, orchestrator = make_orchestrator(lambda _step: StepOutcome("done"))
    try:
        db.create_job("job-1", "Illegal transition")
        db.add_step("step-1", "job-1", "first")
        with pytest.raises(InvalidStepTransition, match="pending -> done"):
            orchestrator.transition_step("step-1", "done")
    finally:
        db.close()
        temporary.cleanup()


def test_failed_step_is_marked_and_other_ready_steps_continue():
    def handler(step):
        if step["id"] == "step-fail":
            raise RuntimeError("simulated failure")
        return StepOutcome("done")

    temporary, db, _, orchestrator = make_orchestrator(handler)
    try:
        db.create_job("job-1", "Continue after a failed step")
        db.add_step("step-fail", "job-1", "fails")
        db.add_step("step-ok", "job-1", "works")

        result = orchestrator.tick("job-1")

        statuses = {step["id"]: step["status"] for step in db.get_steps("job-1")}
        assert result.steps_run == 2
        assert result.status == "needs_human"
        assert statuses == {"step-fail": "needs_human", "step-ok": "done"}
    finally:
        db.close()
        temporary.cleanup()


def test_event_state_change_and_processed_flag_commit_together():
    def handler(_step):
        return StepOutcome("done")

    temporary, db, _, orchestrator = make_orchestrator(handler)
    try:
        db.create_job("job-1", "Process reply event")
        db.add_step("step-1", "job-1", "waiting_step", status="waiting")

        waiting = orchestrator.tick("job-1")
        assert waiting.steps_run == 0
        assert waiting.status == "waiting"

        db.add_event("event-1", "job-1", "reply", "mailbox", '{"step_id":"step-1"}', "2026-12-05")

        result = orchestrator.tick("job-1")

        event = db._connection.execute("SELECT processed FROM event WHERE id='event-1'").fetchone()
        assert result.events_processed == 1
        assert event["processed"] == 1
        assert db.get_step("step-1")["status"] == "done"
    finally:
        db.close()
        temporary.cleanup()
