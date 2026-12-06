"""Shared helpers for local, source-cited mock tools."""

from __future__ import annotations

import csv
from pathlib import Path


def default_data_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "data"


def read_source_rows(data_dir: Path, filename: str) -> list[tuple[int, dict[str, str]]]:
    """Return CSV rows paired with their physical source line numbers."""
    path = data_dir / filename
    with path.open("r", newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        return [(line_number, row) for line_number, row in enumerate(reader, start=2)]
