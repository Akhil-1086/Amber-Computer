"""Plan plain-English work into a strict, data-grounded step graph."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from amber.config import AppConfig, load_config


class PlanValidationError(ValueError):
    """Raised when a model plan is invalid or refers to unsupported work."""


class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    tool_or_specialist: str = Field(min_length=1)
    depends_on: list[str]
    for_each: str | None
    done_when: str = Field(min_length=1)
    record_id: str | None = None


class PlanSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    goal: str = Field(min_length=1)
    success_criteria: list[str]
    assumptions: list[str]
    questions: list[str]
    missing_tools: list[str]
    steps: list[PlanStep] = Field(min_length=1)


class PlannerModelAdapter(Protocol):
    def complete(
        self,
        *,
        task: str,
        system: str,
        data: Mapping[str, Any],
        schema: Mapping[str, Any],
    ) -> Any: ...


DEFAULT_STUB_REPLY: dict[str, Any] = {
    "goal": "Inspect available submittal records for the requested work.",
    "success_criteria": ["Return a plan using registered tools and available records."],
    "assumptions": [],
    "questions": [],
    "missing_tools": [],
    "steps": [
        {
            "id": "s1",
            "kind": "inspect_submittals",
            "tool_or_specialist": "log.query",
            "depends_on": [],
            "for_each": None,
            "done_when": "The requested submittal records have been inspected.",
        }
    ],
}


class FixedReplyModelAdapter:
    """Temporary fixed model adapter; replace with the live adapter in Block 11."""

    def __init__(self, reply: Any | None = None):
        self.reply = DEFAULT_STUB_REPLY if reply is None else reply

    def complete(
        self,
        *,
        task: str,
        system: str,
        data: Mapping[str, Any],
        schema: Mapping[str, Any],
    ) -> Any:
        del task, system, data, schema
        return self.reply


class Planner:
    def __init__(
        self,
        model_adapter: PlannerModelAdapter | None = None,
        config: AppConfig | None = None,
    ):
        self.model_adapter = model_adapter or FixedReplyModelAdapter()
        self.config = config or load_config()

    @staticmethod
    def _tool_names(tool_list: Sequence[Any] | Any) -> set[str]:
        if hasattr(tool_list, "list_tools"):
            tool_list = tool_list.list_tools()
        if isinstance(tool_list, Mapping):
            tool_list = tool_list.get("tools", [])
        if isinstance(tool_list, str):
            tool_list = [tool_list]
        names: set[str] = set()
        for item in tool_list:
            name = item if isinstance(item, str) else item.get("name") if isinstance(item, Mapping) else None
            if isinstance(name, str) and name.strip():
                names.add(name)
        return names

    @staticmethod
    def _check_graph(steps: list[PlanStep]) -> None:
        ids = [step.id for step in steps]
        if len(set(ids)) != len(ids):
            raise PlanValidationError("Plan contains duplicate step ids")
        known = set(ids)
        graph: dict[str, list[str]] = {step.id: step.depends_on for step in steps}
        for step in steps:
            for dependency in step.depends_on:
                if dependency not in known:
                    raise PlanValidationError(
                        f"Step {step.id!r} depends on unknown step {dependency!r}"
                    )
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(step_id: str, path: list[str]) -> None:
            if step_id in visiting:
                cycle_start = path.index(step_id) if step_id in path else 0
                cycle = path[cycle_start:] + [step_id]
                raise PlanValidationError("Plan has a dependency cycle: " + " -> ".join(cycle))
            if step_id in visited:
                return
            visiting.add(step_id)
            path.append(step_id)
            for dependency in graph[step_id]:
                visit(dependency, path)
            path.pop()
            visiting.remove(step_id)
            visited.add(step_id)

        for step_id in ids:
            visit(step_id, [])

    @staticmethod
    def _row_id(row: Mapping[str, Any], selector: str, index: int) -> str:
        for key in ("record_id", "submittal_id", "activity_id", "po_id", "delivery_id", "vendor_id", "id"):
            value = row.get(key)
            if isinstance(value, str) and value.strip():
                return value
        raise PlanValidationError(
            f"for_each collection {selector!r} row {index} has no recognized record id"
        )

    def _expand_steps(
        self,
        steps: list[PlanStep],
        data_summary: Mapping[str, Any],
    ) -> list[PlanStep]:
        expanded_by_id: dict[str, list[PlanStep]] = {}
        for step in steps:
            if step.for_each is None:
                expanded_by_id[step.id] = [step.model_copy(update={"record_id": None})]
                continue
            selector = step.for_each
            collection = data_summary.get(selector)
            if isinstance(collection, Mapping) and "rows" in collection:
                collection = collection["rows"]
            if not isinstance(collection, list):
                raise PlanValidationError(
                    f"Step {step.id!r} for_each refers to unknown data collection {selector!r}"
                )
            generated: list[PlanStep] = []
            seen_record_ids: set[str] = set()
            for index, row in enumerate(collection, start=1):
                if not isinstance(row, Mapping):
                    raise PlanValidationError(
                        f"for_each collection {selector!r} row {index} is not a record"
                    )
                record_id = self._row_id(row, selector, index)
                if record_id in seen_record_ids:
                    raise PlanValidationError(
                        f"for_each collection {selector!r} repeats record id {record_id!r}"
                    )
                seen_record_ids.add(record_id)
                generated.append(step.model_copy(update={
                    "id": f"{step.id}[{record_id}]",
                    "for_each": None,
                    "record_id": record_id,
                }))
            expanded_by_id[step.id] = generated

        expanded: list[PlanStep] = []
        for step in steps:
            dependencies: list[str] = []
            for dependency in step.depends_on:
                dependencies.extend(child.id for child in expanded_by_id[dependency])
            for child in expanded_by_id[step.id]:
                expanded.append(child.model_copy(update={"depends_on": dependencies}))
        return expanded

    def plan(
        self,
        request: str,
        tool_list: Sequence[Any] | Any,
        data_summary: Mapping[str, Any],
        current_findings: Sequence[Any] = (),
    ) -> dict[str, Any]:
        if not request.strip():
            raise PlanValidationError("Request must not be empty")
        if hasattr(tool_list, "list_tools"):
            tool_definitions = list(tool_list.list_tools())
        elif isinstance(tool_list, Mapping):
            tool_definitions = list(tool_list.get("tools", []))
        elif isinstance(tool_list, str):
            tool_definitions = [tool_list]
        else:
            tool_definitions = list(tool_list)
        tool_names = self._tool_names(tool_definitions)
        if not tool_names:
            raise PlanValidationError("No registered tools were supplied to the planner")
        model_input = {
            "request": request,
            "tools": tool_definitions,
            "data_summary": data_summary,
            "current_findings": list(current_findings),
        }
        try:
            reply = self.model_adapter.complete(
                task="Create a step-by-step plan for the user's construction job.",
                system=(
                    "Return only a JSON object that matches the supplied plan schema. "
                    "Use only the listed tools. Use unknowns or questions when data is missing. "
                    "For for_each, name a collection in data_summary; never invent record ids."
                ),
                data=model_input,
                schema=PlanSchema.model_json_schema(),
            )
            if isinstance(reply, str):
                reply = json.loads(reply)
            plan = PlanSchema.model_validate(reply)
        except json.JSONDecodeError as exc:
            raise PlanValidationError(f"Model reply is not valid JSON: {exc.msg}") from exc
        except ValidationError as exc:
            raise PlanValidationError(f"Plan does not match the required schema: {exc}") from exc

        if len(plan.steps) > self.config.step_limit:
            raise PlanValidationError(
                f"Plan has {len(plan.steps)} steps; configured limit is {self.config.step_limit}"
            )
        for step in plan.steps:
            if step.tool_or_specialist not in tool_names:
                raise PlanValidationError(
                    f"Step {step.id!r} references unknown tool or specialist "
                    f"{step.tool_or_specialist!r}; registered names: {', '.join(sorted(tool_names))}"
                )
        self._check_graph(plan.steps)

        expanded_steps = self._expand_steps(plan.steps, data_summary)
        if len(expanded_steps) > self.config.step_limit:
            raise PlanValidationError(
                f"for_each expansion produced {len(expanded_steps)} steps; "
                f"configured limit is {self.config.step_limit}"
            )
        return plan.model_copy(update={"steps": expanded_steps}).model_dump(mode="json")
