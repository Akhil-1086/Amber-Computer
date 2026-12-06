"""Mock schedule query tool with source line references."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from amber.tools.common import default_data_dir, read_source_rows
from amber.tools.registry import Risk, StrictToolModel, ToolRegistry, ToolSpec


class ScheduleQueryInput(StrictToolModel):
    submittal_id: str | None = None
    activity_id: str | None = None


class ScheduleRow(StrictToolModel):
    source_ref: str
    values: dict[str, str]
    change_source_ref: str | None = None


class ScheduleQueryOutput(StrictToolModel):
    rows: list[ScheduleRow]


class ScheduleTools:
    def __init__(self, data_dir: str | Path | None = None):
        self.data_dir = default_data_dir() if data_dir is None else Path(data_dir)
        self._overrides: dict[str, tuple[str, str]] = {}

    def apply_simulated_change(self, activity_id: str, required_on_site_date: str, source_ref: str) -> None:
        """Apply a scripted schedule event in memory without changing fixture files."""
        try:
            parsed_date = date.fromisoformat(required_on_site_date)
        except ValueError as exc:
            raise ValueError("required_on_site_date must be an ISO date") from exc
        if parsed_date.isoformat() != required_on_site_date:
            raise ValueError("required_on_site_date must be an ISO date")
        if not any(row.get("activity_id") == activity_id for _, row in read_source_rows(self.data_dir, "schedule.csv")):
            raise KeyError(f"Unknown activity_id: {activity_id}")
        self._overrides[activity_id] = (required_on_site_date, source_ref)

    def query(self, args: ScheduleQueryInput) -> dict[str, Any]:
        rows = []
        for line_number, row in read_source_rows(self.data_dir, "schedule.csv"):
            if args.submittal_id is not None and row["submittal_id"] != args.submittal_id:
                continue
            if args.activity_id is not None and row["activity_id"] != args.activity_id:
                continue
            change = self._overrides.get(str(row["activity_id"]))
            values = dict(row)
            if change is not None:
                values["required_on_site_date"] = change[0]
            rows.append({
                "source_ref": f"schedule.csv:{line_number}",
                "values": values,
                "change_source_ref": change[1] if change is not None else None,
            })
        return {"rows": rows}

    def register(self, registry: ToolRegistry) -> None:
        registry.register(ToolSpec("schedule.query", "Query schedule rows with source line references.", ScheduleQueryInput, ScheduleQueryOutput, Risk.READ, self.query))
