"""Schema-backed registry for the job engine's tools."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import Any, Callable, TypeVar

from pydantic import BaseModel, ConfigDict


class StrictToolModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Risk(str, Enum):
    READ = "read"
    REVERSIBLE = "reversible"
    IRREVERSIBLE = "irreversible"


InputModel = TypeVar("InputModel", bound=BaseModel)
OutputModel = TypeVar("OutputModel", bound=BaseModel)
ToolHandler = Callable[[BaseModel], Any]
FindByKey = Callable[[str], Any | None]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    risk: Risk
    handler: ToolHandler
    find_by_key: FindByKey | None = None

    @property
    def input_schema(self) -> dict[str, Any]:
        return self.input_model.model_json_schema()

    @property
    def output_schema(self) -> dict[str, Any]:
        return self.output_model.model_json_schema()

    def call(self, payload: dict[str, Any]) -> dict[str, Any]:
        parsed = self.input_model.model_validate(payload)
        result = self.handler(parsed)
        validated = self.output_model.model_validate(result)
        return validated.model_dump(mode="json")

    def manifest(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
            "output_schema": self.output_schema,
            "risk": self.risk.value,
            "supports_find_by_key": self.find_by_key is not None,
        }


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, tool: ToolSpec) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Tool {tool.name!r} is already registered")
        if tool.risk is not Risk.READ and tool.find_by_key is None:
            raise ValueError(f"Changing tool {tool.name!r} must provide find_by_key")
        self._tools[tool.name] = tool

    def get(self, name: str) -> ToolSpec:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise KeyError(f"Unknown tool: {name}") from exc

    def wrap_handler(self, name: str, wrapper: Callable[[ToolHandler], ToolHandler]) -> None:
        """Wrap one registered handler while preserving its declared schemas and risk."""
        tool = self.get(name)
        self._tools[name] = replace(tool, handler=wrapper(tool.handler))

    def list_tools(self) -> list[dict[str, Any]]:
        return [self._tools[name].manifest() for name in sorted(self._tools)]

    def call(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self.get(name).call(payload)


def create_default_registry(
    data_dir: str | Path | None = None,
    outbox_dir: str | Path | None = None,
    tool_state_dir: str | Path | None = None,
) -> ToolRegistry:
    """Build the local mock tools used in the first workflow demo."""
    from amber.tools.files import FilesTools
    from amber.tools.log import LogTools
    from amber.tools.mail import MailTools
    from amber.tools.purchasing import PurchasingTools
    from amber.tools.schedule import ScheduleTools

    default_data_dir = Path(__file__).resolve().parents[2] / "data"
    root = Path(data_dir) if data_dir is not None else default_data_dir
    registry = ToolRegistry()
    MailTools(root, outbox_dir=outbox_dir).register(registry)
    LogTools(root, state_dir=tool_state_dir).register(registry)
    ScheduleTools(root).register(registry)
    PurchasingTools(root).register(registry)
    FilesTools(root).register(registry)
    return registry
