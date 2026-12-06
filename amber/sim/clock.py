"""Persistent simulated project clock; it never consults the system clock."""

from __future__ import annotations

import json
from datetime import date, timedelta

from amber.store.db import Database


_CLOCK_RECORD_ID = "__simulation_clock__"
_DEFAULT_START_DATE = date(2026, 12, 5)


class SimulatedClock:
    """A date source persisted as append-only entries in the SQLite log.

    The start date is a deterministic project input. By default it matches the
    synthetic data snapshot; passing a date allows another simulation fixture.
    """

    def __init__(self, database: Database, start_date: date = _DEFAULT_START_DATE):
        self._database = database
        self._start_date = start_date

    def _read_or_initialize(self) -> date:
        entries = self._database.get_log(_CLOCK_RECORD_ID)
        if not entries:
            initial = self._start_date
            self._database.append_log(
                _CLOCK_RECORD_ID,
                initial.isoformat(),
                "simulated_clock",
                "clock_initialized",
                json.dumps({"current_date": initial.isoformat()}),
            )
            return initial
        try:
            state = json.loads(str(entries[-1]["detail"]))
            return date.fromisoformat(state["current_date"])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError("Stored simulated clock state is invalid") from exc

    def today(self) -> date:
        """Return the current simulated date, initializing it if needed."""
        with self._database.transaction():
            return self._read_or_initialize()

    def advance(self, days: int) -> date:
        """Advance the simulated date and append a log entry for the change."""
        if isinstance(days, bool) or not isinstance(days, int) or days < 1:
            raise ValueError("days must be a positive integer")
        with self._database.transaction():
            previous = self._read_or_initialize()
            current = previous + timedelta(days=days)
            self._database.append_log(
                _CLOCK_RECORD_ID,
                current.isoformat(),
                "simulated_clock",
                "clock_advanced",
                json.dumps({
                    "current_date": current.isoformat(),
                    "previous_date": previous.isoformat(),
                    "days_advanced": days,
                }),
            )
            return current
