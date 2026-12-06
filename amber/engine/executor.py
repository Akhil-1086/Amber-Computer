"""Execute validated proposals with approval and duplicate-action guards."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from amber.engine.approvals import ApprovalGate
from amber.store.db import Database
from amber.tools.registry import Risk, ToolRegistry


@dataclass(frozen=True)
class ProposedAction:
    idem_key: str
    job_id: str
    step_id: str
    tool: str
    payload: Mapping[str, Any]
    reason: str = ""
    sources: tuple[str, ...] = ()
    consequence: str = ""


@dataclass(frozen=True)
class ExecutionResult:
    status: str
    result: Any = None
    approval_id: str | None = None
    payload_hash: str | None = None


def build_idempotency_key(
    job_id: str,
    action_type: str,
    record_id: str,
    recipient: str,
    purpose: str,
    follow_up_round: int,
) -> str:
    """Build a wording-independent key from the design's stable action fields."""
    raw_parts = (job_id, action_type, record_id, recipient, purpose)
    if any(not isinstance(part, str) or not part.strip() for part in raw_parts):
        raise ValueError("job, action type, record, recipient and purpose are required")
    if isinstance(follow_up_round, bool) or not isinstance(follow_up_round, int) or follow_up_round < 1:
        raise ValueError("follow_up_round must be a positive integer")
    parts = (job_id.strip(), action_type.strip(), record_id.strip(), recipient.strip().casefold(), purpose.strip())
    return ":".join(parts) + f":{follow_up_round}"


class Executor:
    """The only component allowed to call registered tools that change state."""

    def __init__(
        self,
        database: Database,
        registry: ToolRegistry,
        approvals: ApprovalGate | None = None,
        precondition_check: Callable[[ProposedAction, dict[str, Any]], bool] | None = None,
    ):
        self.database = database
        self.registry = registry
        self.approvals = approvals or ApprovalGate(database)
        self.precondition_check = precondition_check or (lambda _action, _payload: True)

    @staticmethod
    def _canonical_payload(payload: Mapping[str, Any]) -> tuple[dict[str, Any], str, str]:
        serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        normalized = json.loads(serialized)
        canonical = json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        payload_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        return normalized, canonical, payload_hash

    def status_of(self, idem_key: str) -> str:
        action = self.database.get_action(idem_key)
        return str(action["status"]) if action is not None else "proposed"

    def save(
        self,
        action: ProposedAction,
        payload_json: str,
        payload_hash: str,
        status: str,
        result: Any = None,
    ) -> None:
        result_json = None if result is None else json.dumps(result, sort_keys=True, ensure_ascii=False)
        self.database.save_action(
            action.idem_key,
            action.job_id,
            action.step_id,
            action.tool,
            payload_json,
            payload_hash,
            status,
            result_json,
        )

    def valid_approval(self, action: ProposedAction, payload_hash: str) -> bool:
        return self.approvals.valid_approval(action.idem_key, payload_hash)

    def preconditions_still_true(self, action: ProposedAction, payload: dict[str, Any]) -> bool:
        return bool(self.precondition_check(action, payload))

    def request_approval(
        self,
        action: ProposedAction,
        payload_json: str,
        payload_hash: str,
    ) -> ExecutionResult:
        approval_id = self.approvals.request(
            idem_key=action.idem_key,
            payload_hash=payload_hash,
            job_id=action.job_id,
            step_id=action.step_id,
            tool=action.tool,
            payload_json=payload_json,
            reason=action.reason,
            sources=action.sources,
            consequence=action.consequence,
        )
        review = {
            "tool": action.tool,
            "payload": json.loads(payload_json),
            "payload_hash": payload_hash,
            "reason": action.reason,
            "sources": list(action.sources),
            "consequence": action.consequence,
        }
        return ExecutionResult("awaiting_approval", review, approval_id, payload_hash)

    def withdraw(
        self,
        action: ProposedAction,
        payload_json: str,
        payload_hash: str,
        reason: str,
    ) -> ExecutionResult:
        self.database.expire_approvals_for_action(action.idem_key)
        result = {"status": "withdrawn", "reason": reason}
        self.save(action, payload_json, payload_hash, "failed", result)
        return ExecutionResult("withdrawn", result, payload_hash=payload_hash)

    def execute(self, action: ProposedAction) -> ExecutionResult:
        """Run the Block 7 execute loop using only a registered tool."""
        tool = self.registry.get(action.tool)
        parsed_payload = tool.input_model.model_validate(dict(action.payload))
        payload, payload_json, payload_hash = self._canonical_payload(
            parsed_payload.model_dump(mode="json")
        )

        stored = self.database.get_action(action.idem_key)
        if stored is not None and stored["status"] == "succeeded":
            if stored["payload_hash"] != payload_hash:
                return ExecutionResult(
                    "blocked",
                    {"reason": "idempotency key already succeeded with a different payload"},
                    payload_hash=payload_hash,
                )
            result = json.loads(stored["result"]) if stored["result"] else None
            return ExecutionResult("succeeded", result, payload_hash=payload_hash)

        self.database.expire_approvals_for_changed_payload(action.idem_key, payload_hash)
        if self.approvals.rejected_for_payload(action.idem_key, payload_hash):
            return ExecutionResult(
                "blocked",
                {"reason": "this exact payload was rejected and must not be re-proposed"},
                payload_hash=payload_hash,
            )
        if tool.risk is Risk.IRREVERSIBLE and not self.valid_approval(action, payload_hash):
            return self.request_approval(action, payload_json, payload_hash)
        if not self.preconditions_still_true(action, payload):
            return self.withdraw(action, payload_json, payload_hash, "preconditions no longer hold")

        self.save(action, payload_json, payload_hash, "executing")
        try:
            result = self.registry.call(action.tool, payload)
        except TimeoutError as exc:
            unknown = {"reason": "tool outcome is unknown after timeout", "detail": str(exc)}
            self.save(action, payload_json, payload_hash, "unknown", unknown)
            return ExecutionResult("unknown", unknown, payload_hash=payload_hash)
        except Exception as exc:
            failure = {"reason": "tool call failed", "detail": str(exc)}
            self.save(action, payload_json, payload_hash, "failed", failure)
            return ExecutionResult("failed", failure, payload_hash=payload_hash)
        self.save(action, payload_json, payload_hash, "succeeded", result)
        return ExecutionResult("succeeded", result, payload_hash=payload_hash)
