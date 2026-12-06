"""Recover actions left mid-flight and release expired simulated locks."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from typing import Any

from amber.sim.clock import SimulatedClock
from amber.store.db import Database
from amber.tools.registry import ToolRegistry


@dataclass(frozen=True)
class RecoveredAction:
    idem_key: str
    status: str
    needs_human: bool = False
    detail: str = ""


@dataclass(frozen=True)
class RecoveryReport:
    actions: tuple[RecoveredAction, ...]
    released_locks: tuple[str, ...]


class RecoveryManager:
    """Use tool idempotency lookups to resolve executing and unknown actions."""

    def __init__(self, database: Database, registry: ToolRegistry, clock: SimulatedClock):
        self.database = database
        self.registry = registry
        self.clock = clock

    def _log(self, job_id: str, what: str, detail: str) -> None:
        self.database.append_log(
            job_id,
            self.clock.today().isoformat(),
            "recovery",
            what,
            detail,
        )

    def _recover_action(self, action: dict[str, object]) -> RecoveredAction:
        key = str(action["idem_key"])
        job_id = str(action["job_id"])
        tool_name = str(action["tool"])
        try:
            tool = self.registry.get(tool_name)
            if tool.find_by_key is None:
                raise RuntimeError(f"Tool {tool_name!r} has no find_by_key lookup")
            found: Any = tool.find_by_key(key)
        except Exception as exc:
            detail = f"Could not determine tool outcome: {exc}"
            with self.database.transaction():
                self.database.set_action_status(key, "unknown", json.dumps({"reason": detail}))
                self._log(job_id, "recovery_needs_human", f"{key}: {detail}")
            return RecoveredAction(key, "unknown", True, detail)

        if found is not None:
            result_json = json.dumps(found, sort_keys=True, ensure_ascii=False)
            with self.database.transaction():
                self.database.set_action_status(key, "succeeded", result_json)
                self._log(job_id, "recovery_found_action", key)
            return RecoveredAction(key, "succeeded", False, "Found by tool idempotency key")

        with self.database.transaction():
            self.database.set_action_status(key, "approved", None)
            self._log(job_id, "recovery_confirmed_absent", key)
        return RecoveredAction(key, "approved", False, "Tool confirmed action absent; safe to retry")

    def _release_expired_locks(self, job_id: str | None = None) -> tuple[str, ...]:
        today = self.clock.today()
        released: list[str] = []
        for job in self.database.get_locked_jobs():
            current_id = str(job["id"])
            if job_id is not None and current_id != job_id:
                continue
            lock_until = job["lock_until"]
            if not isinstance(lock_until, str) or not lock_until:
                continue
            try:
                expiry = date.fromisoformat(lock_until[:10])
            except ValueError:
                continue
            if expiry <= today:
                with self.database.transaction():
                    self.database.release_job_lock(current_id)
                    self._log(current_id, "expired_lock_released", f"Expired at {lock_until}")
                released.append(current_id)
        return tuple(released)

    def recover(self, job_id: str | None = None) -> RecoveryReport:
        actions = self.database.get_actions(statuses=("executing", "unknown"), job_id=job_id)
        outcomes = tuple(self._recover_action(action) for action in actions)
        released = self._release_expired_locks(job_id)
        return RecoveryReport(outcomes, released)
