import json
import tempfile
from datetime import date
from pathlib import Path

from amber.sim.clock import SimulatedClock
from amber.store.db import Database


ROOT = Path(__file__).resolve().parents[1]


def make_db():
    temporary = tempfile.TemporaryDirectory(prefix=".test-clock-", dir=ROOT)
    return temporary, Database(Path(temporary.name) / "state.sqlite3")


def test_clock_stays_fixed_until_advanced():
    temporary, db = make_db()
    try:
        clock = SimulatedClock(db, start_date=date(2026, 12, 5))
        assert clock.today() == date(2026, 12, 5)
        assert clock.today() == date(2026, 12, 5)
        assert [entry["what"] for entry in db.get_log("__simulation_clock__")] == ["clock_initialized"]

        assert clock.advance(3) == date(2026, 12, 8)
        assert clock.today() == date(2026, 12, 8)
        entries = db.get_log("__simulation_clock__")
        assert [entry["what"] for entry in entries] == ["clock_initialized", "clock_advanced"]
        assert json.loads(str(entries[-1]["detail"])) == {
            "current_date": "2026-12-08",
            "previous_date": "2026-12-05",
            "days_advanced": 3,
        }
    finally:
        db.close()
        temporary.cleanup()


def test_clock_date_survives_database_restart():
    temporary, db = make_db()
    db_path = db.path
    try:
        SimulatedClock(db, start_date=date(2026, 12, 5)).advance(2)
        db.close()
        db = Database(db_path)
        restarted = SimulatedClock(db, start_date=date(2030, 1, 1))
        assert restarted.today() == date(2026, 12, 7)
    finally:
        db.close()
        temporary.cleanup()
