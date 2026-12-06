"""Read and validate the synthetic project data files."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any


class DataValidationError(ValueError):
    """Raised when a sample data file is incomplete or inconsistent."""


CSV_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "vendors.csv": ("vendor_id", "name", "contact", "email"),
    "submittals.csv": ("submittal_id", "vendor_id", "status", "holder", "due_date"),
    "schedule.csv": ("activity_id", "submittal_id", "required_on_site_date", "lead_time_days", "review_days"),
    "purchase_orders.csv": ("po_id", "vendor_id", "status"),
    "deliveries.csv": ("delivery_id", "po_id", "expected_date", "status"),
}
MAIL_REQUIREMENTS = ("id", "thread", "sender", "date", "subject", "body", "attachments")


def _read_csv(path: Path, required: tuple[str, ...]) -> list[dict[str, str]]:
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        headers = reader.fieldnames or []
        missing_columns = [key for key in required if key not in headers]
        if missing_columns:
            raise DataValidationError(f"{path.name}: missing required column(s): {', '.join(missing_columns)}")
        rows = []
        for line_number, row in enumerate(reader, start=2):
            if None in row:
                raise DataValidationError(f"{path.name}:{line_number}: row has more values than columns")
            missing_values = [key for key in required if row.get(key) is None or not row[key].strip()]
            if missing_values:
                raise DataValidationError(f"{path.name}:{line_number}: missing required value(s): {', '.join(missing_values)}")
            rows.append(row)
        return rows


def _read_mailbox(mailbox_dir: Path) -> list[dict[str, Any]]:
    paths = sorted(mailbox_dir.glob("*.json"))
    if not paths:
        raise DataValidationError(f"{mailbox_dir}: no .json mailbox messages found")
    messages = []
    for path in paths:
        try:
            message = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise DataValidationError(f"{path.name}: invalid JSON: {exc.msg}") from exc
        if not isinstance(message, dict):
            raise DataValidationError(f"{path.name}: message must be a JSON object")
        missing = [key for key in MAIL_REQUIREMENTS if key not in message or message[key] is None or message[key] == ""]
        if missing:
            raise DataValidationError(f"{path.name}: missing required key(s): {', '.join(missing)}")
        if not isinstance(message["attachments"], list):
            raise DataValidationError(f"{path.name}: attachments must be a list")
        messages.append(message)
    return messages


def load_sample_data(data_dir: str | Path) -> dict[str, Any]:
    """Load every sample CSV and JSON email, rejecting missing required values."""
    root = Path(data_dir)
    if not root.is_dir():
        raise DataValidationError(f"Data directory does not exist: {root}")
    result: dict[str, Any] = {
        name.removesuffix(".csv"): _read_csv(root / name, required)
        for name, required in CSV_REQUIREMENTS.items()
    }
    result["mailbox"] = _read_mailbox(root / "mailbox")

    vendor_ids = {row["vendor_id"] for row in result["vendors"]}
    submittal_ids = {row["submittal_id"] for row in result["submittals"]}
    po_ids = {row["po_id"] for row in result["purchase_orders"]}
    for row in result["submittals"] + result["purchase_orders"]:
        if row["vendor_id"] not in vendor_ids:
            raise DataValidationError(f"Unknown vendor_id {row['vendor_id']!r}")
    for row in result["schedule"]:
        if row["submittal_id"] not in submittal_ids:
            raise DataValidationError(f"Unknown scheduled submittal_id {row['submittal_id']!r}")
    for row in result["deliveries"]:
        if row["po_id"] not in po_ids:
            raise DataValidationError(f"Unknown delivery po_id {row['po_id']!r}")
    return result
