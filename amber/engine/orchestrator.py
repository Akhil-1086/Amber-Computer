"""Durable job tick loop, event processing, and step state machine."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable, Mapping

from amber.engine.recovery import RecoveryManager, RecoveryReport
from amber.sim.clock import SimulatedClock
from amber.store.db import Database


STEP_STATES = frozenset({
    "pending", "ready", "running", "awaiting_approval", "waiting",
    "done", "needs_human", "cancelled",
})

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "pending": frozenset({"ready", "cancelled"}),
    "ready": frozenset({"running", "cancelled"}),
    "running": frozenset({"awaiting_approval", "waiting", "done", "needs_human", "cancelled"}),
    "awaiting_approval": frozenset({"ready", "cancelled"}),
    "waiting": frozenset({"ready", "cancelled"}),
    "needs_human": frozenset({"ready", "cancelled"}),
    "done": frozenset(),
    "cancelled": frozenset(),
}

JOB_STATES = frozenset({"planning", "running", "waiting", "needs_human", "done", "failed", "cancelled"})
STEP_OUTCOMES = frozenset({"done", "waiting", "awaiting_approval", "needs_human"})


class InvalidStepTransition(ValueError):
    """Raised when a step transition is not listed in the design state table."""


class JobLockedError(RuntimeError):
    """Raised when another live tick owns the job lock."""


@dataclass(frozen=True)
class StepOutcome:
    status: str
    wake_date: str | None = None
    detail: str = ""


@dataclass(frozen=True)
class TickResult:
    job_id: str
    status: str
    steps_run: int
    events_processed: int
    event_errors: tuple[str, ...]
    step_failures: tuple[str, ...]
    recovery: RecoveryReport


StepHandler = Callable[[dict[str, object]], StepOutcome]
EventHandler = Callable[[dict[str, object]], None]


class Orchestrator:
    def __init__(
        self,
        database: Database,
        clock: SimulatedClock,
        recovery: RecoveryManager,
        step_handler: StepHandler | None = None,
        event_handlers: Mapping[str, EventHandler] | None = None,
    ):
        self.database = database
        self.clock = clock
        self.recovery = recovery
        self.step_handler = step_handler
        self.event_handlers = dict(event_handlers or {})

    def transition_step(
        self,
        step_id: str,
        new_status: str,
        *,
        wake_date: str | None = None,
        increment_attempts: bool = False,
        detail: str = "",
    ) -> None:
        if new_status not in STEP_STATES:
            raise InvalidStepTransition(f"Unknown step state: {new_status}")
        step = self.database.get_step(step_id)
        if step is None:
            raise KeyError(f"Unknown step id: {step_id}")
        old_status = str(step["status"])
        if new_status not in ALLOWED_TRANSITIONS.get(old_status, frozenset()):
            raise InvalidStepTransition(f"Illegal step transition: {old_status} -> {new_status}")
        with self.database.transaction():
            self.database.set_step_state(step_id, new_status, wake_date, increment_attempts)
            self.database.append_log(
                str(step["job_id"]),
                self.clock.today().isoformat(),
                "orchestrator",
                "step_state_changed",
                json.dumps({
                    "step_id": step_id,
                    "from": old_status,
                    "to": new_status,
                    "detail": detail,
                }, ensure_ascii=False),
            )

    @staticmethod
    def _dependencies(step: dict[str, object]) -> list[str]:
        value = step.get("depends_on")
        if value is None or not str(value).strip():
            return []
        raw = str(value).strip()
        if raw.startswith("["):
            decoded = json.loads(raw)
            if not isinstance(decoded, list) or not all(isinstance(item, str) for item in decoded):
                raise ValueError(f"Invalid dependencies for step {step['id']}")
            return decoded
        return [part.strip() for part in raw.split(",") if part.strip()]

    def _dependencies_done(self, step: dict[str, object], steps: list[dict[str, object]]) -> bool:
        status_by_id = {str(item["id"]): str(item["status"]) for item in steps}
        return all(status_by_id.get(dependency) == "done" for dependency in self._dependencies(step))

    def _wake_reached(self, wake_date: object, today: date) -> bool:
        if wake_date is None or not str(wake_date).strip():
            return False
        try:
            return date.fromisoformat(str(wake_date)) <= today
        except ValueError as exc:
            raise ValueError(f"Invalid ISO wake date: {wake_date}") from exc

    def _refresh_readiness(self, job_id: str) -> None:
        today = self.clock.today()
        steps = self.database.get_steps(job_id)
        for step in steps:
            status = str(step["status"])
            pending_wake_ready = (
                step["wake_date"] is None
                or not str(step["wake_date"]).strip()
                or self._wake_reached(step["wake_date"], today)
            )
            if status == "pending" and self._dependencies_done(step, steps) and pending_wake_ready:
                self.transition_step(str(step["id"]), "ready", detail="Dependencies done and wake date reached")
            elif status == "waiting" and self._wake_reached(step["wake_date"], today):
                self.transition_step(str(step["id"]), "ready", detail="Wake date reached")

    def _apply_builtin_event(self, event: dict[str, object]) -> None:
        event_type = str(event["type"])
        if event_type in self.event_handlers:
            self.event_handlers[event_type](event)
            return
        body_text = str(event["body"] or "")
        body = json.loads(body_text) if body_text.strip() else {}
        if event_type == "clock_advanced":
            return
        if event_type == "reply":
            step_id = body.get("step_id")
            if not step_id:
                raise ValueError("reply event requires step_id")
            step = self.database.get_step(str(step_id))
            if step is None or step["status"] != "waiting":
                return
            self.transition_step(str(step_id), "ready", detail=f"Reply event {event['id']}")
            return
        if event_type in {"human_answer", "person_answer"}:
            step_id = body.get("step_id")
            if not step_id:
                raise ValueError("human_answer event requires step_id")
            step = self.database.get_step(str(step_id))
            if step is None or step["status"] != "needs_human":
                return
            self.transition_step(str(step_id), "ready", detail=f"Person answer event {event['id']}")
            return
        if event_type == "approval":
            approval_id = body.get("approval_id")
            if not approval_id:
                raise ValueError("approval event requires approval_id")
            approval = self.database.get_approval(str(approval_id))
            if approval is None:
                raise ValueError(f"Unknown approval id: {approval_id}")
            if approval["status"] not in {"approved", "rejected", "expired"}:
                return
            action = self.database.get_action(str(approval["idem_key"]))
            if action is None:
                raise ValueError(f"Approval {approval_id} has no action")
            step_id = str(action["step_id"])
            step = self.database.get_step(step_id)
            if step is not None and step["status"] == "awaiting_approval":
                self.transition_step(step_id, "ready", detail=f"Approval decision: {approval['status']}")
            return
        if event_type == "cancel":
            for step in self.database.get_steps(str(event["job_id"])):
                if str(step["status"]) in {"pending", "ready", "running", "awaiting_approval", "waiting", "needs_human"}:
                    self.transition_step(str(step["id"]), "cancelled", detail="Cancellation event")
            return
        raise ValueError(f"No handler registered for event type {event_type!r}")

    def _process_events(self, job_id: str) -> tuple[int, tuple[str, ...]]:
        processed = 0
        errors: list[str] = []
        for event in self.database.get_unprocessed_events(job_id):
            try:
                with self.database.transaction():
                    self._apply_builtin_event(event)
                    self.database.mark_event_processed(str(event["id"]))
                processed += 1
            except Exception as exc:
                detail = f"Event {event['id']} failed: {exc}"
                errors.append(detail)
                self.database.append_log(
                    job_id,
                    self.clock.today().isoformat(),
                    "orchestrator",
                    "event_processing_failed",
                    detail,
                )
        return processed, tuple(errors)

    def _run_step(self, step: dict[str, object]) -> tuple[bool, str]:
        step_id = str(step["id"])
        self.transition_step(step_id, "running", increment_attempts=True, detail="Picked by orchestrator")
        running_step = self.database.get_step(step_id)
        try:
            if self.step_handler is None:
                raise RuntimeError("No step handler is registered")
            outcome = self.step_handler(running_step or step)
            if not isinstance(outcome, StepOutcome) or outcome.status not in STEP_OUTCOMES:
                raise ValueError("Step handler must return a valid StepOutcome")
            if outcome.status == "waiting" and outcome.wake_date is not None:
                date.fromisoformat(outcome.wake_date)
            self.transition_step(
                step_id,
                outcome.status,
                wake_date=outcome.wake_date,
                detail=outcome.detail,
            )
            return False, ""
        except Exception as exc:
            detail = f"Step {step_id} failed: {exc}"
            current = self.database.get_step(step_id)
            if current is not None and current["status"] == "running":
                self.transition_step(step_id, "needs_human", detail=detail)
            return True, detail

    def _job_status(self, job_id: str, event_errors: tuple[str, ...]) -> str:
        steps = self.database.get_steps(job_id)
        if event_errors or any(step["status"] == "needs_human" for step in steps):
            return "needs_human"
        statuses = [str(step["status"]) for step in steps]
        if not statuses or all(status in {"done", "cancelled"} for status in statuses):
            return "cancelled" if statuses and all(status == "cancelled" for status in statuses) else "done"
        if any(status in {"ready", "running"} for status in statuses):
            return "running"
        return "waiting"

    def tick(self, job_id: str) -> TickResult:
        today = self.clock.today()
        owner = uuid.uuid4().hex
        acquired = self.database.acquire_job_lock(
            job_id,
            owner,
            today.isoformat(),
            (today + timedelta(days=1)).isoformat(),
        )
        if not acquired:
            raise JobLockedError(f"Job {job_id!r} is already locked")
        try:
            recovery_report = self.recovery.recover(job_id)
            events_processed, event_errors = self._process_events(job_id)
            steps_run = 0
            step_failures: list[str] = []
            while True:
                self._refresh_readiness(job_id)
                ready = next((step for step in self.database.get_steps(job_id) if step["status"] == "ready"), None)
                if ready is None:
                    break
                steps_run += 1
                failed, detail = self._run_step(ready)
                if failed:
                    step_failures.append(detail)
            status = self._job_status(job_id, event_errors)
            if status not in JOB_STATES:
                raise RuntimeError(f"Invalid job status {status!r}")
            self.database.set_job_status(job_id, status)
            return TickResult(job_id, status, steps_run, events_processed, event_errors, tuple(step_failures), recovery_report)
        finally:
            self.database.release_job_lock(job_id)
