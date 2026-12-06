"""Mock submittal log query and reversible local update tools."""

from __future__ import annotations

import csv
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from pydantic import Field, model_validator

from amber.tools.common import default_data_dir, read_source_rows
from amber.tools.registry import Risk, StrictToolModel, ToolRegistry, ToolSpec


class LogQueryInput(StrictToolModel):
    submittal_id: str | None = None
    status: str | None = None
    holder: str | None = None


class LogRow(StrictToolModel):
    source_ref: str
    values: dict[str, str]


class LogQueryOutput(StrictToolModel):
    rows: list[LogRow]


class LogUpdateInput(StrictToolModel):
    submittal_id: str
    field: str
    new_value: str
    idempotency_key: str = Field(min_length=1)

    @model_validator(mode="after")
    def only_allow_editable_fields(self) -> "LogUpdateInput":
        if self.field not in {"status", "holder", "due_date", "revision"}:
            raise ValueError("field must be one of status, holder, due_date, revision")
        return self


class LogUpdateOutput(StrictToolModel):
    status: str
    submittal_id: str
    field: str
    old_value: str
    new_value: str
    source_ref: str
    idempotency_key: str


class LogTools:
    def __init__(self, data_dir: str | Path | None = None, state_dir: str | Path | None = None):
        self.data_dir = Path(data_dir) if data_dir is not None else default_data_dir()
        self.state_dir = Path(state_dir) if state_dir is not None else self.data_dir / "tool_state"
        self.journal_path = self.state_dir / "log_updates.jsonl"

    def query(self, args: LogQueryInput) -> dict[str, Any]:
        rows = []
        for line_number, row in read_source_rows(self.data_dir, "submittals.csv"):
            if args.submittal_id is not None and row["submittal_id"] != args.submittal_id:
                continue
            if args.status is not None and row["status"] != args.status:
                continue
            if args.holder is not None and row["holder"] != args.holder:
                continue
            rows.append({"source_ref": f"submittals.csv:{line_number}", "values": row})
        return {"rows": rows}

    def find_by_key(self, idempotency_key: str) -> dict[str, Any] | None:
        if not self.journal_path.exists():
            return None
        for line in self.journal_path.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            if entry.get("idempotency_key") == idempotency_key:
                return entry["result"]
        return None

    def update(self, args: LogUpdateInput) -> dict[str, Any]:
        previous_result = self.find_by_key(args.idempotency_key)
        if previous_result is not None:
            return previous_result
        path = self.data_dir / "submittals.csv"
        with path.open("r", newline="", encoding="utf-8-sig") as stream:
            reader = csv.DictReader(stream)
            headers = reader.fieldnames or []
            rows = list(reader)
        if args.field not in headers:
            raise ValueError(f"Editable field {args.field!r} is not present in the submittal log")
        row_index = next((i for i, row in enumerate(rows) if row.get("submittal_id") == args.submittal_id), None)
        if row_index is None:
            raise KeyError(f"Unknown submittal_id: {args.submittal_id}")
        old_value = rows[row_index][args.field]
        rows[row_index][args.field] = args.new_value
        source_ref = f"submittals.csv:{row_index + 2}"
        result = {
            "status": "updated",
            "submittal_id": args.submittal_id,
            "field": args.field,
            "old_value": old_value,
            "new_value": args.new_value,
            "source_ref": source_ref,
            "idempotency_key": args.idempotency_key,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary_name = tempfile.mkstemp(prefix="submittals-", suffix=".csv", dir=path.parent)
        try:
            with os.fdopen(handle, "w", newline="", encoding="utf-8") as stream:
                writer = csv.DictWriter(stream, fieldnames=headers)
                writer.writeheader()
                writer.writerows(rows)
            os.replace(temporary_name, path)
        finally:
            if os.path.exists(temporary_name):
                os.unlink(temporary_name)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with self.journal_path.open("a", encoding="utf-8") as journal:
            journal.write(json.dumps({"idempotency_key": args.idempotency_key, "result": result}) + "\n")
        return result

    def register(self, registry: ToolRegistry) -> None:
        registry.register(ToolSpec("log.query", "Query synthetic submittal log rows with source line references.", LogQueryInput, LogQueryOutput, Risk.READ, self.query))
        registry.register(ToolSpec("log.update", "Update an allowed submittal log field and return its prior value.", LogUpdateInput, LogUpdateOutput, Risk.REVERSIBLE, self.update, self.find_by_key))
