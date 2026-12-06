"""Run deterministic, scripted project days and simulated failures."""

from __future__ import annotations

import json
import os
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from amber.engine.orchestrator import Orchestrator, TickResult
from amber.sim.clock import SimulatedClock
from amber.store.db import Database
from amber.tools.registry import ToolRegistry, create_default_registry


class ScriptEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    type: Literal["email", "schedule_change", "tool_failure"]
    message_id: str | None = None
    step_id: str | None = None
    activity_id: str | None = None
    required_on_site_date: str | None = None
    tool: str | None = None
    times: int | None = Field(default=None, ge=1)


class ScriptDay(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    day: int = Field(ge=1)
    events: list[ScriptEvent]


class EventScript(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    days: list[ScriptDay]


@dataclass(frozen=True)
class AppliedEvent:
    day: int
    event_type: str
    source_ref: str
    result: Any


@dataclass(frozen=True)
class SimulationResult:
    start_date: str
    end_date: str
    events: tuple[AppliedEvent, ...]
    ticks: tuple[TickResult, ...]
    actions: tuple[dict[str, object], ...]


def load_event_script(path: str | Path | None = None) -> EventScript:
    """Load the checked-in week of events or a caller-supplied YAML script."""
    event_path = Path(path) if path is not None else Path(__file__).with_name("events.yaml")
    raw = yaml.safe_load(event_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("days"), list):
        raise ValueError("events YAML must contain a days list")
    script = EventScript.model_validate(raw)
    day_numbers = [item.day for item in script.days]
    if len(day_numbers) != len(set(day_numbers)):
        raise ValueError("event script must not repeat a day")
    for day in script.days:
        for event in day.events:
            if event.type == "email" and not event.message_id:
                raise ValueError(f"day {day.day}: email event requires message_id")
            if event.type == "schedule_change" and not (event.activity_id and event.required_on_site_date):
                raise ValueError(f"day {day.day}: schedule_change requires activity_id and required_on_site_date")
            if event.type == "tool_failure" and not (event.tool and event.times is not None):
                raise ValueError(f"day {day.day}: tool_failure requires tool and times")
    return script


class FailureInjector:
    """Inject a finite number of tool failures and optional mail-send crashes."""

    def __init__(self, registry: ToolRegistry, crash_at: str | None = None):
        self.registry = registry
        self.remaining: dict[str, int] = defaultdict(int)
        self.crash_at = (crash_at if crash_at is not None else os.getenv("CRASH_AT", "")).strip().lower()
        if self.crash_at not in {"", "before_send", "after_send"}:
            raise ValueError("CRASH_AT must be before_send or after_send")
        self._wrapped: set[str] = set()

    def install(self, tool_name: str) -> None:
        if tool_name in self._wrapped:
            return
        self.registry.get(tool_name)

        def wrapper(original: Callable[[Any], Any]) -> Callable[[Any], Any]:
            def injected(args: Any) -> Any:
                if self.remaining[tool_name] > 0:
                    self.remaining[tool_name] -= 1
                    raise RuntimeError(f"Simulated failure for {tool_name}; {self.remaining[tool_name]} failure(s) remain")
                if tool_name == "mail.send" and self.crash_at == "before_send":
                    os._exit(86)
                result = original(args)
                if tool_name == "mail.send" and self.crash_at == "after_send":
                    os._exit(87)
                return result
            return injected

        self.registry.wrap_handler(tool_name, wrapper)
        self._wrapped.add(tool_name)

    def fail_next(self, tool_name: str, times: int) -> None:
        if isinstance(times, bool) or not isinstance(times, int) or times < 1:
            raise ValueError("times must be a positive integer")
        self.install(tool_name)
        self.remaining[tool_name] += times


class Simulator:
    """Apply scripted events through registered tools and the simulated clock."""

    def __init__(
        self,
        clock: SimulatedClock,
        registry: ToolRegistry,
        *,
        database: Database | None = None,
        orchestrator: Orchestrator | None = None,
        job_id: str | None = None,
        crash_at: str | None = None,
    ):
        if (orchestrator is None) != (job_id is None):
            raise ValueError("orchestrator and job_id must be supplied together")
        self.clock = clock
        self.registry = registry
        self.database = database
        self.orchestrator = orchestrator
        self.job_id = job_id
        self.failures = FailureInjector(registry, crash_at)
        if self.failures.crash_at:
            self.failures.install("mail.send")

    @staticmethod
    def _event_ref(script_path: Path, day: int, event_index: int) -> str:
        return f"{script_path.name}:{day + event_index + 1}"

    def _apply(self, day: int, event: ScriptEvent, source_ref: str) -> Any:
        if event.type == "email":
            result = self.registry.call("mail.read", {"message_id": event.message_id})
            if event.step_id is not None:
                if self.database is None or self.job_id is None:
                    raise ValueError("email event with step_id requires a database and job")
                message = result["message"]
                event_id = f"sim-day-{day}-{event.message_id}"
                self.database.add_event(
                    event_id,
                    self.job_id,
                    "reply",
                    message["source_ref"],
                    json.dumps({"step_id": event.step_id, "message": message}, sort_keys=True),
                    self.clock.today().isoformat(),
                )
            return result

        if event.type == "schedule_change":
            tool = self.registry.get("schedule.query").handler.__self__
            if not hasattr(tool, "apply_simulated_change"):
                raise RuntimeError("registered schedule.query tool cannot apply simulated changes")
            tool.apply_simulated_change(event.activity_id, event.required_on_site_date, source_ref)
            return self.registry.call("schedule.query", {"activity_id": event.activity_id})

        self.failures.fail_next(event.tool, event.times)
        return {"tool": event.tool, "failures_armed": event.times}

    def run(self, events_path: str | Path | None = None) -> SimulationResult:
        script_path = Path(events_path) if events_path is not None else Path(__file__).with_name("events.yaml")
        script = load_event_script(script_path)
        start = self.clock.today()
        applied: list[AppliedEvent] = []
        ticks: list[TickResult] = []
        days = {item.day: item for item in script.days}
        for day_number in range(1, max(days, default=1) + 1):
            if day_number > 1:
                self.clock.advance(1)
            day = days.get(day_number)
            if day is not None:
                for event_index, event in enumerate(day.events):
                    source_ref = self._event_ref(script_path, day_number, event_index)
                    result = self._apply(day_number, event, source_ref)
                    applied.append(AppliedEvent(day_number, event.type, source_ref, result))
                if self.orchestrator is not None and self.job_id is not None:
                    ticks.append(self.orchestrator.tick(self.job_id))
        actions = tuple(self.database.get_actions(job_id=self.job_id)) if self.database is not None and self.job_id else ()
        return SimulationResult(start.isoformat(), self.clock.today().isoformat(), tuple(applied), tuple(ticks), actions)


def run_simulation(
    events_path: str | Path | None = None,
    *,
    clock: SimulatedClock,
    registry: ToolRegistry,
    database: Database | None = None,
    orchestrator: Orchestrator | None = None,
    job_id: str | None = None,
    crash_at: str | None = None,
) -> SimulationResult:
    """Convenience function for a scripted simulation run."""
    return Simulator(
        clock,
        registry,
        database=database,
        orchestrator=orchestrator,
        job_id=job_id,
        crash_at=crash_at,
    ).run(events_path)


def main() -> None:
    from amber.store.db import Database

    root = Path(__file__).resolve().parents[2]
    database = Database(os.getenv("AMBER_DB_PATH", str(root / "data" / "simulation.sqlite3")))
    clock = SimulatedClock(database)
    registry = create_default_registry(root / "data")
    result = run_simulation(clock=clock, registry=registry, database=database)
    print(json.dumps({
        "start_date": result.start_date,
        "end_date": result.end_date,
        "events_applied": len(result.events),
        "event_types": [event.event_type for event in result.events],
        "actions": list(result.actions),
    }, indent=2))
    database.close()


if __name__ == "__main__":
    main()
