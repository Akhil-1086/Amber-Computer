import shutil
import json
from email import policy
from email.parser import BytesParser
from pathlib import Path

from amber.engine.service import JobService
from amber.sim.run import Simulator
from amber.store.db import Database
from amber.tools.registry import create_default_registry


ROOT = Path(__file__).resolve().parents[1]


def test_delivery_follow_up_runs_in_simulator_and_requires_exact_approval(tmp_path):
    data_dir = tmp_path / "data"
    shutil.copytree(ROOT / "data", data_dir)
    database = Database(tmp_path / "state.sqlite3")
    outbox = tmp_path / "outbox"
    registry = create_default_registry(data_dir, outbox, tmp_path / "tool_state")
    service = JobService(database, registry, data_dir=data_dir)
    try:
        started = service.start_job("Find and follow up on short or late deliveries")
        job_id = started["job_id"]
        assert started["status"] == "waiting", service.get_status(job_id)
        steps = service.get_status(job_id)["steps"]
        assert [(step["kind"], step["record_id"], step["status"]) for step in steps] == [
            ("po.query", None, "done"),
            ("delivery.query", None, "done"),
            ("mail.send", "DEL-003", "awaiting_approval"),
        ]
        assert not list(outbox.glob("*.eml"))

        pending = service.list_approvals(job_id)["approvals"]
        assert len(pending) == 1
        approval = pending[0]
        action = database.get_action(str(approval["idem_key"]))
        assert action is not None
        assert action["status"] == "awaiting_approval"
        assert "deliveries.csv:4" in action["payload"]
        approval_context = json.loads(str(approval["reason"]))
        assert set(approval_context["sources"]) == {
            "purchase_orders.csv:4", "deliveries.csv:4", "vendors.csv:4"
        }

        events = tmp_path / "one_day.yaml"
        events.write_text("days:\n  - day: 1\n    events: []\n", encoding="utf-8")
        simulated = Simulator(
            service.clock,
            registry,
            database=database,
            orchestrator=service.orchestrator,
            job_id=job_id,
        ).run(events)
        assert simulated.ticks[-1].status == "waiting"
        assert not list(outbox.glob("*.eml"))

        decision = service.approve(str(approval["id"]), "Demo approver", "Reviewed cited delivery facts")
        assert decision == {"approval_id": approval["id"], "status": "approved", "changed": True}
        assert service.get_status(job_id)["job"]["status"] == "done"
        messages = list(outbox.glob("*.eml"))
        assert len(messages) == 1
        message = BytesParser(policy=policy.default).parsebytes(messages[0].read_bytes())
        assert message["To"] == "ari@blueheron.example.com"
        assert message["X-Amber-Idempotency-Key"] == approval["idem_key"]
        assert "4 of 6 units" in message.get_content()

        second_click = service.approve(str(approval["id"]), "Another reviewer", "Second click")
        assert second_click["changed"] is False
        assert len(list(outbox.glob("*.eml"))) == 1
    finally:
        service.close()
