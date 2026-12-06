import csv
import shutil
import tempfile
from datetime import date
from pathlib import Path

import pytest

from amber.tools.data_loader import DataValidationError, load_sample_data


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"


def copied_data_dir():
    """Create an isolated data copy inside the writable project directory."""
    temporary = tempfile.TemporaryDirectory(prefix=".test-data-", dir=PROJECT_ROOT)
    fixture_dir = Path(temporary.name) / "data"
    shutil.copytree(DATA_DIR, fixture_dir)
    return temporary, fixture_dir


def test_loads_all_sample_files():
    data = load_sample_data(DATA_DIR)

    assert len(data["submittals"]) == 30
    assert len(data["schedule"]) == 30
    assert len(data["vendors"]) == 6
    assert len(data["mailbox"]) == 20
    assert len(data["purchase_orders"]) == 5
    assert len(data["deliveries"]) == 6
    snapshot = date.fromisoformat("2026-12-05")
    late = [
        row for row in data["submittals"]
        if row["holder"] == "vendor"
        and (snapshot - date.fromisoformat(row["due_date"])).days > 7
    ]
    assert len(late) == 8
    scenarios = {message["scenario"] for message in data["mailbox"]}
    assert {"promise", "out_of_office", "bounce", "unknown_sender", "missing_attachment", "schedule_change"} <= scenarios


def test_rejects_csv_row_with_missing_key():
    temporary, fixture_dir = copied_data_dir()
    try:
        path = fixture_dir / "submittals.csv"
        with path.open("r", newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
            headers = list(rows[0])
        rows[0]["submittal_id"] = ""
        with path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            writer.writeheader()
            writer.writerows(rows)

        with pytest.raises(DataValidationError, match=r"submittals\.csv:2: missing required value.*submittal_id"):
            load_sample_data(fixture_dir)
    finally:
        temporary.cleanup()


def test_rejects_mailbox_message_with_missing_key():
    temporary, fixture_dir = copied_data_dir()
    try:
        message_path = fixture_dir / "mailbox" / "MAIL-001.json"
        message_path.write_text('{"id":"MAIL-001"}', encoding="utf-8")

        with pytest.raises(DataValidationError, match="missing required key"):
            load_sample_data(fixture_dir)
    finally:
        temporary.cleanup()
