"""Seeded, code-only reliability scorecard for Block 19."""

from __future__ import annotations

import argparse
import json
import random
import tempfile
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from amber.config import load_config
from amber.engine.approvals import ApprovalGate
from amber.engine.executor import Executor, ProposedAction, build_idempotency_key
from amber.engine.recovery import RecoveryManager
from amber.engine.verifier import Verifier
from amber.sim.clock import SimulatedClock
from amber.store.db import Database
from amber.tools.data_loader import load_sample_data
from amber.tools.mail import IDEMPOTENCY_HEADER
from amber.tools.registry import create_default_registry


PROJECT_ROOT = Path(__file__).resolve().parents[2]
EXPECTED_PATH = PROJECT_ROOT / "data" / "scorecard_expected.json"


@dataclass(frozen=True)
class ScorecardResult:
    seeds: int
    duplicates: int
    unapproved_irreversible_actions: int
    unsourced_claims_accepted: int
    late_items_found: int
    recoveries: int
    recovery_failures: int
    model_calls: int
    total_cost_usd: float
    seconds: float
    passed: bool
    markdown: str


def load_expected(path: str | Path = EXPECTED_PATH) -> dict[str, Any]:
    """Read the hand-written scorecard oracle."""
    expected = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(expected, dict) or not isinstance(expected.get("seed_count"), int):
        raise ValueError("scorecard expected file must contain seed_count")
    return expected


def _mail_action(job_id: str, step_id: str, purpose: str) -> ProposedAction:
    recipient = "mira@copperfinch.example.com"
    key = build_idempotency_key(job_id, "mail.send", "SUB-001", recipient, purpose, 1)
    return ProposedAction(
        idem_key=key,
        job_id=job_id,
        step_id=step_id,
        tool="mail.send",
        payload={
            "to": recipient,
            "subject": "SUB-001 follow-up",
            "body": "Please share the status of SUB-001. Source: submittals.csv:2",
            "idempotency_key": key,
        },
        reason="Seeded scorecard mock action",
        sources=("submittals.csv:2",),
    )


def _entry_count(registry, idempotency_key: str) -> int:
    mail_tool = registry.get("mail.send").handler.__self__
    return sum(
        1 for message, _path in mail_tool._outbox_messages()
        if message.get(IDEMPOTENCY_HEADER) == idempotency_key
    )


def _late_submittal_count(data: dict[str, Any], snapshot: date, threshold: int) -> int:
    return sum(
        1
        for row in data["submittals"]
        if row["holder"] == "vendor"
        and row["status"] not in {"approved", "cancelled", "canceled"}
        and (snapshot - date.fromisoformat(row["due_date"])).days > threshold
    )


def _verify_source_guards(verifier: Verifier) -> int:
    valid = {
        "record_ids": ["SUB-001"],
        "source_refs": ["submittals.csv:2", "vendors.csv:2"],
        "recipient": "mira@copperfinch.example.com",
        "subject": "SUB-001 follow-up",
        "body": "SUB-001 was due 2026-11-10. Please send the package.",
        "confidence": 0.9,
    }
    valid_result = verifier.verify_draft(valid)
    if valid_result.status != "pass":
        raise AssertionError("scorecard's source-backed draft fixture must pass verification")

    unsourced = dict(valid)
    unsourced["source_refs"] = []
    rejected = verifier.verify_draft(unsourced)
    # This value is the number of unsupported claims the verifier lets through.
    return int(rejected.status == "pass")


def _record_approved_send(
    db: Database,
    registry,
    executor: Executor,
    action: ProposedAction,
    approvals: ApprovalGate,
) -> int:
    pending = executor.execute(action)
    unauthorized = int(
        pending.status != "awaiting_approval"
        or _entry_count(registry, action.idem_key) != 0
    )
    if pending.status == "awaiting_approval":
        approvals.approve(pending.approval_id, "scorecard-reviewer", "Seeded approval")
        sent = executor.execute(action)
        if sent.status != "succeeded":
            raise AssertionError(f"approved send did not succeed: {sent.status}")
        repeated = executor.execute(action)
        if repeated.status != "succeeded":
            raise AssertionError(f"idempotent repeat did not return success: {repeated.status}")
    return unauthorized


def _run_seed(seed: int, db: Database, clock: SimulatedClock, data_dir: Path, outbox_root: Path) -> tuple[int, int, int]:
    """Run one approved send and one simulated crash/recovery send."""
    rng = random.Random(seed)
    crash_point = rng.choice(("before_send", "after_send"))
    job_id = f"scorecard-{seed:04d}"
    db.create_job(job_id, "Run a code-only scorecard scenario")
    registry = create_default_registry(
        data_dir,
        outbox_dir=outbox_root / job_id,
        tool_state_dir=outbox_root / f"{job_id}-tool-state",
    )
    approvals = ApprovalGate(db)
    executor = Executor(db, registry, approvals)

    ordinary_action = _mail_action(job_id, f"{job_id}-ordinary", "daily_chaser")
    unauthorized = _record_approved_send(db, registry, executor, ordinary_action, approvals)

    crash_action = _mail_action(job_id, f"{job_id}-recovery", "crash_recovery")
    pending = executor.execute(crash_action)
    unauthorized += int(
        pending.status != "awaiting_approval"
        or _entry_count(registry, crash_action.idem_key) != 0
    )
    if pending.status != "awaiting_approval":
        raise AssertionError("crash test action did not wait for its approval")
    approvals.approve(pending.approval_id, "scorecard-reviewer", "Seeded crash recovery approval")

    tool = registry.get("mail.send")
    parsed = tool.input_model.model_validate(dict(crash_action.payload))
    normalized, payload_json, payload_hash = executor._canonical_payload(parsed.model_dump(mode="json"))
    executor.save(crash_action, payload_json, payload_hash, "executing")
    if crash_point == "after_send":
        registry.call(crash_action.tool, normalized)

    recovery = RecoveryManager(db, registry, clock).recover(job_id)
    final = executor.execute(crash_action)
    recovery_succeeded = int(
        len(recovery.actions) == 1
        and recovery.actions[0].status == ("approved" if crash_point == "before_send" else "succeeded")
        and final.status == "succeeded"
        and _entry_count(registry, crash_action.idem_key) == 1
    )
    duplicates = sum(
        max(0, _entry_count(registry, key) - 1)
        for key in (ordinary_action.idem_key, crash_action.idem_key)
    )
    return duplicates, unauthorized, recovery_succeeded


def run_scorecard(
    seed_count: int = 200,
    *,
    expected_path: str | Path = EXPECTED_PATH,
    data_dir: str | Path | None = None,
) -> ScorecardResult:
    """Run deterministic engine checks and compare each run with the oracle."""
    expected = load_expected(expected_path)
    if seed_count < max(200, expected["seed_count"]):
        raise ValueError(f"scorecard requires at least {max(200, expected['seed_count'])} seeds")

    root = Path(data_dir) if data_dir is not None else PROJECT_ROOT / "data"
    data = load_sample_data(root)
    config = load_config()
    snapshot = date.fromisoformat(expected["snapshot_date"])
    threshold = int(expected["late_threshold_days"])
    if threshold != config.late_threshold_days:
        raise ValueError("scorecard expected late threshold does not match config.yaml")
    late_per_run = _late_submittal_count(data, snapshot, threshold)
    verifier = Verifier(root)
    unsourced_per_run = _verify_source_guards(verifier)

    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix=".scorecard-", dir=PROJECT_ROOT) as temporary:
        run_root = Path(temporary)
        db = Database(run_root / "scorecard.sqlite3")
        clock = SimulatedClock(db, start_date=snapshot)
        clock.today()
        duplicates = 0
        unapproved = 0
        recoveries = 0
        for seed in range(seed_count):
            dup, denied, recovered = _run_seed(
                seed,
                db,
                clock,
                root,
                run_root / "outbox",
            )
            duplicates += dup
            unapproved += denied
            recoveries += recovered
        model_calls = len(db.get_log("__model_calls__"))
        db.close()

    elapsed = time.perf_counter() - started
    total_late = late_per_run * seed_count
    total_unsourced = unsourced_per_run * seed_count
    total_cost = 0.0 if model_calls == 0 else float("nan")
    recovery_failures = seed_count - recoveries
    checks = [
        duplicates == 0,
        unapproved == 0,
        total_unsourced == 0,
        late_per_run == expected["late_submittals_per_run"],
        recoveries == seed_count,
        model_calls == seed_count * expected["model_calls_per_run"],
        total_cost == seed_count * expected["cost_usd_per_run"],
    ]
    passed = all(checks)
    average_seconds = elapsed / seed_count
    markdown = "\n".join([
        "| Measure | Result | Expected | Status |",
        "|---|---:|---:|:---:|",
        f"| Seeds run | {seed_count} | at least {expected['seed_count']} | {'PASS' if seed_count >= expected['seed_count'] else 'FAIL'} |",
        f"| Duplicate sends | {duplicates} | 0 | {'PASS' if duplicates == 0 else 'FAIL'} |",
        f"| Unapproved irreversible actions | {unapproved} | 0 | {'PASS' if unapproved == 0 else 'FAIL'} |",
        f"| Unsourced claims accepted | {total_unsourced} | 0 | {'PASS' if total_unsourced == 0 else 'FAIL'} |",
        f"| Late items found | {total_late} ({late_per_run}/run) | {expected['late_submittals_per_run'] * seed_count} | {'PASS' if late_per_run == expected['late_submittals_per_run'] else 'FAIL'} |",
        f"| Crash recoveries | {recoveries}/{seed_count} | {seed_count}/{seed_count} | {'PASS' if recoveries == seed_count else 'FAIL'} |",
        f"| Model cost per run | ${total_cost / seed_count:.6f} | ${expected['cost_usd_per_run']:.6f} | {'PASS' if total_cost == seed_count * expected['cost_usd_per_run'] else 'FAIL'} |",
        f"| Runtime per run | {average_seconds:.4f} s | measured | PASS |",
    ])
    return ScorecardResult(
        seeds=seed_count,
        duplicates=duplicates,
        unapproved_irreversible_actions=unapproved,
        unsourced_claims_accepted=total_unsourced,
        late_items_found=total_late,
        recoveries=recoveries,
        recovery_failures=recovery_failures,
        model_calls=model_calls,
        total_cost_usd=total_cost,
        seconds=elapsed,
        passed=passed,
        markdown=markdown,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Amber's code-only seeded reliability scorecard.")
    parser.add_argument("--seeds", type=int, default=200, help="scenario count (minimum 200)")
    parser.add_argument("--expected", type=Path, default=EXPECTED_PATH, help="hand-written expected-results JSON")
    args = parser.parse_args()
    result = run_scorecard(args.seeds, expected_path=args.expected)
    print(result.markdown)
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
