"""Payload-bound approval handling for actions that need human sign-off."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any, Iterable

from amber.store.db import Database


@dataclass(frozen=True)
class ApprovalDecision:
    approval_id: str
    status: str
    changed: bool


class ApprovalGate:
    """Create and resolve approvals bound to one exact payload hash."""

    def __init__(self, database: Database):
        self.database = database

    def request(
        self,
        *,
        idem_key: str,
        payload_hash: str,
        job_id: str,
        step_id: str,
        tool: str,
        payload_json: str,
        reason: str = "",
        sources: Iterable[str] = (),
        consequence: str = "",
    ) -> str:
        """Persist an approval request, reusing an existing matching request."""
        context = json.dumps({
            "reason": reason,
            "sources": list(sources),
            "consequence": consequence,
        }, ensure_ascii=False, sort_keys=True)
        with self.database.transaction():
            self.database.expire_approvals_for_changed_payload(idem_key, payload_hash)
            for approval in self.database.get_approvals(idem_key):
                if approval["payload_hash"] == payload_hash and approval["status"] == "pending":
                    self.database.save_action(
                        idem_key, job_id, step_id, tool, payload_json, payload_hash,
                        "awaiting_approval", None,
                    )
                    return str(approval["id"])
            self.database.save_action(
                idem_key, job_id, step_id, tool, payload_json, payload_hash,
                "awaiting_approval", None,
            )
            approval_id = uuid.uuid4().hex
            self.database.add_approval(
                approval_id=approval_id,
                idem_key=idem_key,
                payload_hash=payload_hash,
                status="pending",
                reason=context,
            )
            return approval_id

    def valid_approval(self, idem_key: str, payload_hash: str) -> bool:
        self.database.expire_approvals_for_changed_payload(idem_key, payload_hash)
        action = self.database.get_action(idem_key)
        if action is None or action["payload_hash"] != payload_hash:
            return False
        return any(
            approval["payload_hash"] == payload_hash and approval["status"] == "approved"
            for approval in self.database.get_approvals(idem_key)
        )

    def rejected_for_payload(self, idem_key: str, payload_hash: str) -> bool:
        return any(
            approval["payload_hash"] == payload_hash and approval["status"] == "rejected"
            for approval in self.database.get_approvals(idem_key)
        )

    def approve(self, approval_id: str, approver: str, reason: str = "") -> ApprovalDecision:
        if not approver.strip():
            raise ValueError("approver is required")
        with self.database.transaction():
            approval = self.database.get_approval(approval_id)
            if approval is None:
                raise KeyError(f"Unknown approval id: {approval_id}")
            if approval["status"] != "pending":
                return ApprovalDecision(approval_id, str(approval["status"]), False)
            action = self.database.get_action(str(approval["idem_key"]))
            if action is None or action["payload_hash"] != approval["payload_hash"]:
                self.database.update_approval(approval_id, "expired", approver, "Payload changed")
                return ApprovalDecision(approval_id, "expired", True)
            self.database.update_approval(approval_id, "approved", approver, reason)
            self.database.set_action_status(str(approval["idem_key"]), "approved", action["result"])
            return ApprovalDecision(approval_id, "approved", True)

    def reject(self, approval_id: str, approver: str, reason: str) -> ApprovalDecision:
        if not approver.strip():
            raise ValueError("approver is required")
        if not reason.strip():
            raise ValueError("rejection reason is required")
        with self.database.transaction():
            approval = self.database.get_approval(approval_id)
            if approval is None:
                raise KeyError(f"Unknown approval id: {approval_id}")
            if approval["status"] != "pending":
                return ApprovalDecision(approval_id, str(approval["status"]), False)
            action = self.database.get_action(str(approval["idem_key"]))
            if action is None or action["payload_hash"] != approval["payload_hash"]:
                self.database.update_approval(approval_id, "expired", approver, "Payload changed")
                return ApprovalDecision(approval_id, "expired", True)
            self.database.update_approval(approval_id, "rejected", approver, reason)
            rejection = json.dumps({"reason": reason}, ensure_ascii=False)
            self.database.set_action_status(str(approval["idem_key"]), "failed", rejection)
            return ApprovalDecision(approval_id, "rejected", True)
