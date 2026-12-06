"""Application-facing engine operations shared by MCP and the CLI."""

from __future__ import annotations

import json
import os
import uuid
from datetime import date
from pathlib import Path
from typing import Any, Callable

import yaml

from amber.engine.approvals import ApprovalGate
from amber.engine.executor import Executor, ProposedAction, build_idempotency_key
from amber.engine.orchestrator import Orchestrator, StepOutcome
from amber.engine.planner import FixedReplyModelAdapter, Planner
from amber.engine.recovery import RecoveryManager
from amber.intelligence.model import complete
from amber.intelligence.report import ReportBuilder
from amber.engine.verifier import Verifier
from amber.sim.clock import SimulatedClock
from amber.store.db import Database
from amber.tools.common import default_data_dir
from amber.tools.common import read_source_rows
from amber.tools.data_loader import load_sample_data
from amber.tools.registry import Risk, ToolRegistry, create_default_registry


class JobService:
    """Engine facade; protocol and command-line layers only delegate here."""

    def __init__(
        self,
        database: Database,
        registry: ToolRegistry,
        *,
        data_dir: str | Path | None = None,
        planner: Planner | None = None,
        summary_adapter: Any | None = None,
    ):
        self.database = database
        self.registry = registry
        self.data_dir = Path(data_dir) if data_dir is not None else default_data_dir()
        self.clock = SimulatedClock(database)
        self.approvals = ApprovalGate(database)
        self.recovery = RecoveryManager(database, registry, self.clock)
        self.planner = planner or Planner()
        self._custom_planner = planner is not None
        self.report_builder = ReportBuilder(summary_adapter or complete)
        self.orchestrator = Orchestrator(
            database,
            self.clock,
            self.recovery,
            self._run_read_step,
        )

    @classmethod
    def from_environment(cls) -> "JobService":
        root = Path(__file__).resolve().parents[2]
        data_dir = Path(os.getenv("AMBER_DATA_DIR", str(root / "data")))
        database = Database(os.getenv("AMBER_DB_PATH", str(data_dir / "amber.sqlite3")))
        registry = create_default_registry(
            data_dir,
            outbox_dir=os.getenv("AMBER_OUTBOX_DIR"),
            tool_state_dir=os.getenv("AMBER_TOOL_STATE_DIR"),
        )
        return cls(database, registry, data_dir=data_dir)

    def close(self) -> None:
        self.database.close()

    def _data_summary(self) -> dict[str, Any]:
        data = load_sample_data(self.data_dir)
        purchase_orders = {row["po_id"]: row for row in data["purchase_orders"]}
        today = self.clock.today()
        follow_up_deliveries = []
        for row in data["deliveries"]:
            if row["po_id"] not in purchase_orders or not self._delivery_is_actionable(row, today):
                continue
            follow_up_deliveries.append({"delivery_id": row["delivery_id"]})
        return {
            "submittals": data["submittals"],
            "schedule": data["schedule"],
            "vendors": data["vendors"],
            "purchase_orders": data["purchase_orders"],
            "deliveries": data["deliveries"],
            "follow_up_deliveries": follow_up_deliveries,
            "mailbox_message_count": len(data["mailbox"]),
        }

    @staticmethod
    def _delivery_is_actionable(delivery: dict[str, Any], today: date) -> bool:
        expected = date.fromisoformat(str(delivery["expected_date"]))
        delivered_date = str(delivery.get("delivered_date", "")).strip()
        ordered = int(delivery["quantity_ordered"])
        received = int(delivery["quantity_received"])
        status = str(delivery.get("status", "")).casefold()
        short = received < ordered and (
            status == "short_delivery" or bool(delivered_date and received > 0)
        )
        if delivered_date:
            late = date.fromisoformat(delivered_date) > expected
        else:
            late = expected < today and status not in {"complete", "closed"}
        return short or late

    def _plan_for_request(self, request: str, summary: dict[str, Any]) -> dict[str, Any]:
        delivery_request = any(token in request.casefold() for token in (
            "delivery", "deliveries", "purchase order", "purchase orders", "short shipment"
        ))
        if not self._custom_planner and delivery_request:
            template_path = self.data_dir / "plan_templates" / "delivery_follow_up.yaml"
            if not template_path.is_file():
                raise FileNotFoundError(f"Delivery follow-up plan template is missing: {template_path}")
            reply = yaml.safe_load(template_path.read_text(encoding="utf-8"))
            template_planner = Planner(
                FixedReplyModelAdapter(reply),
                config=self.planner.config,
            )
            return template_planner.plan(request, self.registry, summary)
        return self.planner.plan(request, self.registry, summary)

    def _source_for(self, record_id: str | None) -> list[str]:
        if not record_id:
            return []
        for filename, column in (
            ("submittals.csv", "submittal_id"),
            ("schedule.csv", "activity_id"),
            ("purchase_orders.csv", "po_id"),
            ("deliveries.csv", "delivery_id"),
            ("vendors.csv", "vendor_id"),
        ):
            try:
                with (self.data_dir / filename).open("r", encoding="utf-8-sig", newline="") as stream:
                    import csv
                    for line_number, row in enumerate(csv.DictReader(stream), start=2):
                        if row.get(column) == record_id:
                            return [f"{filename}:{line_number}"]
            except OSError:
                continue
        return []

    def _run_read_step(self, step: dict[str, object]) -> StepOutcome:
        tool_name = str(step["kind"])
        tool = self.registry.get(tool_name)
        if tool.risk is not Risk.READ:
            if tool_name == "mail.send" and str(step.get("record_id") or "").startswith("DEL-"):
                return self._run_delivery_send_step(step)
            return StepOutcome("needs_human", detail=f"Step {step['id']} requires an action-specific executor")
        payload: dict[str, Any] = {}
        record_id = step.get("record_id")
        if record_id:
            if tool_name == "log.query":
                payload["submittal_id"] = str(record_id)
            elif tool_name == "schedule.query":
                payload["submittal_id"] = str(record_id)
            elif tool_name == "mail.read":
                payload["message_id"] = str(record_id)
        result = self.registry.call(tool_name, payload)
        return StepOutcome("done", detail=json.dumps(result, ensure_ascii=False, sort_keys=True))

    def _delivery_action(self, step: dict[str, object]) -> ProposedAction:
        delivery_id = str(step.get("record_id") or "")
        data = load_sample_data(self.data_dir)
        delivery = next((row for row in data["deliveries"] if row["delivery_id"] == delivery_id), None)
        if delivery is None:
            raise KeyError(f"Unknown delivery_id: {delivery_id}")
        if not self._delivery_is_actionable(delivery, self.clock.today()):
            raise ValueError(f"Delivery {delivery_id} is no longer short or late")
        purchase_order = next((row for row in data["purchase_orders"] if row["po_id"] == delivery["po_id"]), None)
        if purchase_order is None:
            raise ValueError(f"Delivery {delivery_id} has no matching purchase order")
        vendor = next((row for row in data["vendors"] if row["vendor_id"] == purchase_order["vendor_id"]), None)
        if vendor is None:
            raise ValueError(f"Purchase order {purchase_order['po_id']} has no matching vendor")

        source_for = {
            "purchase_orders.csv": "po_id",
            "deliveries.csv": "delivery_id",
            "vendors.csv": "vendor_id",
        }
        source_rows: dict[str, str] = {}
        for filename, key in source_for.items():
            record_id = str({
                "purchase_orders.csv": purchase_order["po_id"],
                "deliveries.csv": delivery_id,
                "vendors.csv": vendor["vendor_id"],
            }[filename])
            line = next(
                line_number for line_number, row in read_source_rows(self.data_dir, filename)
                if row[key] == record_id
            )
            source_rows[filename] = f"{filename}:{line}"

        payload = {
            "to": vendor["email"],
            "subject": f"Delivery follow-up: {delivery_id}",
            "body": (
                f"Our record shows {delivery['quantity_received']} of {delivery['quantity_ordered']} units received "
                f"for {delivery_id} against {purchase_order['po_id']}. "
                f"(Source: {source_rows['deliveries.csv']})\n\n"
                f"The expected date was {delivery['expected_date']} and the recorded delivery date was "
                f"{delivery['delivered_date'] or 'not yet recorded'}. (Source: {source_rows['deliveries.csv']})\n\n"
                "Could you please confirm the status of the outstanding quantity?"
            ),
            "idempotency_key": build_idempotency_key(
                str(step["job_id"]), "mail.send", delivery_id, vendor["email"], "delivery_follow_up", 1
            ),
        }
        source_refs = tuple(source_rows[name] for name in (
            "purchase_orders.csv", "deliveries.csv", "vendors.csv"
        ))
        verification = Verifier(self.data_dir).verify_draft({
            "record_ids": [delivery_id, purchase_order["po_id"]],
            "source_refs": list(source_refs),
            "recipient": vendor["email"],
            "subject": payload["subject"],
            "body": payload["body"],
            "confidence": 1.0,
        })
        if verification.status != "pass":
            reasons = "; ".join(check.reason for check in verification.checks if check.status == "fail")
            raise ValueError(f"Delivery follow-up draft failed verification: {reasons}")
        return ProposedAction(
            idem_key=str(payload["idempotency_key"]),
            job_id=str(step["job_id"]),
            step_id=str(step["id"]),
            tool="mail.send",
            payload=payload,
            reason=f"Follow up on short or late delivery {delivery_id} against {purchase_order['po_id']}.",
            sources=source_refs,
            consequence="The remaining quantity may affect the project delivery plan.",
        )

    def _run_delivery_send_step(self, step: dict[str, object]) -> StepOutcome:
        action = self._delivery_action(step)
        executor = Executor(
            self.database,
            self.registry,
            self.approvals,
            precondition_check=lambda current, payload: (
                current.payload == self._delivery_action(step).payload
                and payload == self._delivery_action(step).payload
            ),
        )
        result = executor.execute(action)
        detail = json.dumps({
            "status": result.status,
            "approval_id": result.approval_id,
            "payload_hash": result.payload_hash,
            "result": result.result,
        }, ensure_ascii=False, sort_keys=True)
        if result.status == "awaiting_approval":
            return StepOutcome("awaiting_approval", detail=detail)
        if result.status == "succeeded":
            return StepOutcome("done", detail=detail)
        return StepOutcome("needs_human", detail=detail)

    def start_job(self, request: str) -> dict[str, Any]:
        if not isinstance(request, str) or not request.strip():
            raise ValueError("request must not be empty")
        plan = self._plan_for_request(request, self._data_summary())
        job_id = f"job-{uuid.uuid4().hex}"
        step_id_map = {str(step["id"]): f"{job_id}:{step['id']}" for step in plan["steps"]}
        with self.database.transaction():
            self.database.create_job(job_id, request, status="planning", plan_version=1)
            for step in plan["steps"]:
                self.database.add_step(
                    step_id_map[str(step["id"])],
                    job_id,
                    str(step["tool_or_specialist"]),
                    record_id=step.get("record_id"),
                    depends_on=json.dumps([step_id_map[item] for item in step["depends_on"]]),
                )
        persisted_plan = dict(plan)
        for step in persisted_plan["steps"]:
            step["id"] = step_id_map[str(step["id"])]
            step["depends_on"] = [step_id_map[item] for item in step["depends_on"]]
        tick = self.orchestrator.tick(job_id)
        return {
            "job_id": job_id,
            "plan": persisted_plan,
            "questions": plan["questions"],
            "status": tick.status,
            "steps_run": tick.steps_run,
        }

    def get_status(self, job_id: str) -> dict[str, Any]:
        job = self.database.get_job(job_id)
        if job is None:
            raise KeyError(f"Unknown job id: {job_id}")
        steps = self.database.get_steps(job_id)
        blockers = [
            {"step_id": row["id"], "status": row["status"]}
            for row in steps
            if row["status"] in {"needs_human", "awaiting_approval"}
        ]
        return {"job": job, "steps": steps, "blockers": blockers}

    def list_approvals(self, job_id: str) -> dict[str, Any]:
        if self.database.get_job(job_id) is None:
            raise KeyError(f"Unknown job id: {job_id}")
        approvals: list[dict[str, object]] = []
        for action in self.database.get_actions(job_id=job_id):
            approvals.extend(
                item for item in self.database.get_approvals(str(action["idem_key"]))
                if item["status"] == "pending"
            )
        return {"job_id": job_id, "approvals": approvals}

    def _approval_event(self, approval_id: str, job_id: str, decision: str) -> None:
        self.database.add_event(
            f"approval-event-{approval_id}",
            job_id,
            "approval",
            "human",
            json.dumps({"approval_id": approval_id, "decision": decision}),
            self.clock.today().isoformat(),
        )
        self.orchestrator.tick(job_id)

    def approve(self, approval_id: str, approver: str, reason: str = "") -> dict[str, Any]:
        if not approver or not approver.strip():
            raise ValueError("approver is required")
        approval = self.database.get_approval(approval_id)
        if approval is None:
            raise KeyError(f"Unknown approval id: {approval_id}")
        result = self.approvals.approve(approval_id, approver, reason)
        action = self.database.get_action(str(approval["idem_key"]))
        if action is not None and result.changed:
            self._approval_event(approval_id, str(action["job_id"]), "approved")
        return {"approval_id": result.approval_id, "status": result.status, "changed": result.changed}

    def reject(self, approval_id: str, approver: str, reason: str) -> dict[str, Any]:
        if not approver or not approver.strip():
            raise ValueError("approver is required")
        if not reason or not reason.strip():
            raise ValueError("reason is required")
        approval = self.database.get_approval(approval_id)
        if approval is None:
            raise KeyError(f"Unknown approval id: {approval_id}")
        result = self.approvals.reject(approval_id, approver, reason)
        action = self.database.get_action(str(approval["idem_key"]))
        if action is not None and result.changed:
            self._approval_event(approval_id, str(action["job_id"]), "rejected")
        return {"approval_id": result.approval_id, "status": result.status, "changed": result.changed}

    def advance_day(self, job_id: str, days: int = 1) -> dict[str, Any]:
        if self.database.get_job(job_id) is None:
            raise KeyError(f"Unknown job id: {job_id}")
        current = self.clock.advance(days)
        event_id = f"clock-{job_id}-{current.isoformat()}"
        try:
            self.database.add_event(event_id, job_id, "clock_advanced", "simulated_clock", "{}", current.isoformat())
        except Exception as exc:
            if "UNIQUE constraint failed" not in str(exc):
                raise
        tick = self.orchestrator.tick(job_id)
        return {"job_id": job_id, "date": current.isoformat(), "status": tick.status, "events_processed": tick.events_processed}

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        if self.database.get_job(job_id) is None:
            raise KeyError(f"Unknown job id: {job_id}")
        event_id = f"cancel-{job_id}-{uuid.uuid4().hex}"
        self.database.add_event(event_id, job_id, "cancel", "user", "{}", self.clock.today().isoformat())
        tick = self.orchestrator.tick(job_id)
        return {"job_id": job_id, "status": tick.status, "steps_stopped": [
            row["id"] for row in self.database.get_steps(job_id) if row["status"] == "cancelled"
        ]}

    def _report_rows(self, job_id: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for step in self.database.get_steps(job_id):
            rows.append({
                "id": str(step["id"]),
                "record_id": step["record_id"],
                "status": str(step["status"]),
                "kind": str(step["kind"]),
                "wake_date": step["wake_date"],
                "attempts": int(step["attempts"]),
                "sources": self._source_for(str(step["record_id"]) if step["record_id"] else None),
                "confidence": 0.0,
            })
        for action in self.database.get_actions(job_id=job_id):
            sources: list[str] = []
            for approval in self.database.get_approvals(str(action["idem_key"])):
                try:
                    sources.extend(json.loads(str(approval["reason"])).get("sources", []))
                except (json.JSONDecodeError, AttributeError, TypeError):
                    pass
            rows.append({
                "id": str(action["idem_key"]),
                "record_id": None,
                "status": str(action["status"]),
                "kind": str(action["tool"]),
                "wake_date": None,
                "attempts": 0,
                "sources": list(dict.fromkeys(sources)),
                "confidence": 0.0,
            })
        return rows

    def get_report(self, job_id: str) -> dict[str, Any]:
        if self.database.get_job(job_id) is None:
            raise KeyError(f"Unknown job id: {job_id}")
        return self.report_builder.build(self._report_rows(job_id)).to_dict()

    def get_log(self, job_id: str) -> dict[str, Any]:
        if self.database.get_job(job_id) is None:
            raise KeyError(f"Unknown job id: {job_id}")
        return {"job_id": job_id, "entries": self.database.get_log(job_id)}
