"""SQLite state store with explicit transactions and an append-only log."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


SCHEMA_PATH = Path(__file__).with_name("schema.sql")

_LOG_GUARD_SQL = """
CREATE TRIGGER IF NOT EXISTS log_no_update
BEFORE UPDATE ON log
BEGIN
    SELECT RAISE(ABORT, 'log is append-only');
END;
CREATE TRIGGER IF NOT EXISTS log_no_delete
BEFORE DELETE ON log
BEGIN
    SELECT RAISE(ABORT, 'log is append-only');
END;
"""


class Database:
    """Small write API around a SQLite connection.

    Mutating methods each run in an explicit transaction. They can also be
    grouped in ``with db.transaction():``; nested method transactions use
    savepoints, so an outer rollback still undoes all of the work.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self.path, isolation_level=None)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA busy_timeout = 5000")
        self._connection.execute("PRAGMA recursive_triggers = ON")
        mode = self._connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if str(mode).lower() != "wal":
            self._connection.close()
            raise RuntimeError(f"Could not enable SQLite WAL mode (got {mode!r})")
        self._transaction_depth = 0
        self._savepoint_counter = 0
        self._initialize_schema()

    def _initialize_schema(self) -> None:
        has_schema = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='job'"
        ).fetchone()
        schema_sql = "" if has_schema else SCHEMA_PATH.read_text(encoding="utf-8")
        try:
            self._connection.executescript(
                "BEGIN IMMEDIATE;\n" + schema_sql + _LOG_GUARD_SQL + "\nCOMMIT;"
            )
        except Exception:
            if self._connection.in_transaction:
                self._connection.execute("ROLLBACK")
            raise

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Start an explicit transaction, or a savepoint when nested."""
        nested = self._transaction_depth > 0
        savepoint = ""
        if nested:
            self._savepoint_counter += 1
            savepoint = f"amber_sp_{self._savepoint_counter}"
            self._connection.execute(f"SAVEPOINT {savepoint}")
        else:
            self._connection.execute("BEGIN IMMEDIATE")
        self._transaction_depth += 1
        try:
            yield
        except BaseException:
            if nested:
                self._connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                self._connection.execute(f"RELEASE SAVEPOINT {savepoint}")
            else:
                self._connection.execute("ROLLBACK")
            raise
        else:
            if nested:
                self._connection.execute(f"RELEASE SAVEPOINT {savepoint}")
            else:
                self._connection.execute("COMMIT")
        finally:
            self._transaction_depth -= 1

    def create_job(
        self,
        job_id: str,
        request: str,
        status: str = "planning",
        plan_version: int = 1,
        lock_owner: str | None = None,
        lock_until: str | None = None,
    ) -> None:
        with self.transaction():
            self._connection.execute(
                "INSERT INTO job(id, request, status, plan_version, lock_owner, lock_until) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (job_id, request, status, plan_version, lock_owner, lock_until),
            )

    def add_step(
        self,
        step_id: str,
        job_id: str,
        kind: str,
        record_id: str | None = None,
        depends_on: str | None = None,
        status: str = "pending",
        wake_date: str | None = None,
        attempts: int = 0,
    ) -> None:
        with self.transaction():
            self._connection.execute(
                "INSERT INTO step(id, job_id, kind, record_id, depends_on, status, wake_date, attempts) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (step_id, job_id, kind, record_id, depends_on, status, wake_date, attempts),
            )

    def add_event(
        self,
        event_id: str,
        job_id: str,
        event_type: str,
        source: str,
        body: str,
        occurred: str,
        processed: int = 0,
    ) -> None:
        with self.transaction():
            self._connection.execute(
                "INSERT INTO event(id, job_id, type, source, body, occurred, processed) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (event_id, job_id, event_type, source, body, occurred, processed),
            )

    def add_action(
        self,
        idem_key: str,
        job_id: str,
        step_id: str,
        tool: str,
        payload: str,
        payload_hash: str,
        status: str,
        result: str | None = None,
    ) -> None:
        with self.transaction():
            self._connection.execute(
                "INSERT INTO action(idem_key, job_id, step_id, tool, payload, payload_hash, status, result) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (idem_key, job_id, step_id, tool, payload, payload_hash, status, result),
            )

    def save_action(
        self,
        idem_key: str,
        job_id: str,
        step_id: str,
        tool: str,
        payload: str,
        payload_hash: str,
        status: str,
        result: str | None = None,
    ) -> None:
        """Insert or update an action record; ``idem_key`` remains unique."""
        with self.transaction():
            exists = self._connection.execute(
                "SELECT 1 FROM action WHERE idem_key = ?", (idem_key,)
            ).fetchone()
            if exists is None:
                self._connection.execute(
                    "INSERT INTO action(idem_key, job_id, step_id, tool, payload, payload_hash, status, result) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (idem_key, job_id, step_id, tool, payload, payload_hash, status, result),
                )
            else:
                self._connection.execute(
                    "UPDATE action SET job_id = ?, step_id = ?, tool = ?, payload = ?, "
                    "payload_hash = ?, status = ?, result = ? WHERE idem_key = ?",
                    (job_id, step_id, tool, payload, payload_hash, status, result, idem_key),
                )

    def get_action(self, idem_key: str) -> dict[str, object] | None:
        row = self._connection.execute(
            "SELECT * FROM action WHERE idem_key = ?", (idem_key,)
        ).fetchone()
        return dict(row) if row is not None else None

    def get_actions(
        self,
        statuses: tuple[str, ...] | None = None,
        job_id: str | None = None,
    ) -> list[dict[str, object]]:
        query = "SELECT * FROM action"
        clauses: list[str] = []
        values: list[object] = []
        if statuses:
            placeholders = ", ".join("?" for _ in statuses)
            clauses.append(f"status IN ({placeholders})")
            values.extend(statuses)
        if job_id is not None:
            clauses.append("job_id = ?")
            values.append(job_id)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY rowid"
        rows = self._connection.execute(query, values).fetchall()
        return [dict(row) for row in rows]

    def get_steps(self, job_id: str) -> list[dict[str, object]]:
        rows = self._connection.execute(
            "SELECT * FROM step WHERE job_id = ? ORDER BY rowid", (job_id,)
        ).fetchall()
        return [dict(row) for row in rows]

    def get_step(self, step_id: str) -> dict[str, object] | None:
        row = self._connection.execute("SELECT * FROM step WHERE id = ?", (step_id,)).fetchone()
        return dict(row) if row is not None else None

    def set_step_state(
        self,
        step_id: str,
        status: str,
        wake_date: str | None = None,
        increment_attempts: bool = False,
    ) -> None:
        with self.transaction():
            increment = 1 if increment_attempts else 0
            cursor = self._connection.execute(
                "UPDATE step SET status = ?, wake_date = ?, attempts = attempts + ? WHERE id = ?",
                (status, wake_date, increment, step_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"Unknown step id: {step_id}")

    def get_unprocessed_events(self, job_id: str) -> list[dict[str, object]]:
        rows = self._connection.execute(
            "SELECT * FROM event WHERE job_id = ? AND processed = 0 ORDER BY occurred, rowid",
            (job_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def mark_event_processed(self, event_id: str) -> None:
        with self.transaction():
            cursor = self._connection.execute(
                "UPDATE event SET processed = 1 WHERE id = ? AND processed = 0",
                (event_id,),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"Unprocessed event not found: {event_id}")

    def set_job_status(self, job_id: str, status: str) -> None:
        with self.transaction():
            cursor = self._connection.execute("UPDATE job SET status = ? WHERE id = ?", (status, job_id))
            if cursor.rowcount == 0:
                raise KeyError(f"Unknown job id: {job_id}")

    def acquire_job_lock(
        self,
        job_id: str,
        owner: str,
        current_date: str,
        lock_until: str,
    ) -> bool:
        """Atomically acquire a job lock; lock_until is an exclusive date."""
        with self.transaction():
            job = self.get_job(job_id)
            if job is None:
                raise KeyError(f"Unknown job id: {job_id}")
            lock_owner = job["lock_owner"]
            existing_until = job["lock_until"]
            if lock_owner is not None:
                if not isinstance(existing_until, str) or not existing_until:
                    return False
                try:
                    expiry_date = existing_until[:10]
                    if expiry_date > current_date:
                        return False
                except (TypeError, ValueError):
                    return False
            self._connection.execute(
                "UPDATE job SET lock_owner = ?, lock_until = ? WHERE id = ?",
                (owner, lock_until, job_id),
            )
            return True

    def set_action_status(self, idem_key: str, status: str, result: str | None = None) -> None:
        with self.transaction():
            cursor = self._connection.execute(
                "UPDATE action SET status = ?, result = ? WHERE idem_key = ?",
                (status, result, idem_key),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"Unknown action idempotency key: {idem_key}")

    def add_approval(
        self,
        approval_id: str,
        idem_key: str,
        payload_hash: str,
        status: str = "pending",
        approver: str | None = None,
        reason: str | None = None,
        expires: str | None = None,
    ) -> None:
        with self.transaction():
            self._connection.execute(
                "INSERT INTO approval(id, idem_key, payload_hash, status, approver, reason, expires) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (approval_id, idem_key, payload_hash, status, approver, reason, expires),
            )

    def get_approval(self, approval_id: str) -> dict[str, object] | None:
        row = self._connection.execute(
            "SELECT * FROM approval WHERE id = ?", (approval_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    def get_approvals(self, idem_key: str) -> list[dict[str, object]]:
        rows = self._connection.execute(
            "SELECT * FROM approval WHERE idem_key = ? ORDER BY rowid", (idem_key,)
        ).fetchall()
        return [dict(row) for row in rows]

    def update_approval(
        self,
        approval_id: str,
        status: str,
        approver: str | None = None,
        reason: str | None = None,
    ) -> None:
        with self.transaction():
            cursor = self._connection.execute(
                "UPDATE approval SET status = ?, approver = ?, reason = ? WHERE id = ?",
                (status, approver, reason, approval_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"Unknown approval id: {approval_id}")

    def expire_approvals_for_changed_payload(self, idem_key: str, current_payload_hash: str) -> int:
        """Expire open or approved decisions that no longer match the payload."""
        with self.transaction():
            cursor = self._connection.execute(
                "UPDATE approval SET status = 'expired' "
                "WHERE idem_key = ? AND payload_hash <> ? AND status IN ('pending', 'approved')",
                (idem_key, current_payload_hash),
            )
            return cursor.rowcount

    def expire_approvals_for_action(self, idem_key: str) -> int:
        """Expire all approvals when the action can no longer be safely sent."""
        with self.transaction():
            cursor = self._connection.execute(
                "UPDATE approval SET status = 'expired' "
                "WHERE idem_key = ? AND status IN ('pending', 'approved')",
                (idem_key,),
            )
            return cursor.rowcount

    def append_log(self, job_id: str, at: str, actor: str, what: str, detail: str) -> int:
        """Append one log entry and return its sequence number."""
        with self.transaction():
            cursor = self._connection.execute(
                "INSERT INTO log(job_id, at, actor, what, detail) VALUES (?, ?, ?, ?, ?)",
                (job_id, at, actor, what, detail),
            )
            return int(cursor.lastrowid)

    def get_job(self, job_id: str) -> dict[str, object] | None:
        row = self._connection.execute("SELECT * FROM job WHERE id = ?", (job_id,)).fetchone()
        return dict(row) if row is not None else None

    def get_locked_jobs(self) -> list[dict[str, object]]:
        rows = self._connection.execute(
            "SELECT id, lock_owner, lock_until FROM job "
            "WHERE lock_owner IS NOT NULL OR lock_until IS NOT NULL ORDER BY id"
        ).fetchall()
        return [dict(row) for row in rows]

    def release_job_lock(self, job_id: str) -> None:
        with self.transaction():
            self._connection.execute(
                "UPDATE job SET lock_owner = NULL, lock_until = NULL WHERE id = ?",
                (job_id,),
            )

    def get_log(self, job_id: str) -> list[dict[str, object]]:
        rows = self._connection.execute(
            "SELECT seq, job_id, at, actor, what, detail FROM log WHERE job_id = ? ORDER BY seq",
            (job_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()
