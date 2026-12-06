"""State-built project reports with a model-written summary only."""

from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from amber.intelligence.model import NeedsHuman, complete


REPORT_SECTIONS = (
    "at_risk",
    "waiting_for_reply",
    "needs_your_decision",
    "done",
    "unknown",
)


class SummaryOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    summary: str = Field(min_length=1)

    @field_validator("summary")
    @classmethod
    def one_paragraph(cls, value: str) -> str:
        if "\n" in value or "\r" in value:
            raise ValueError("summary must be one paragraph")
        return value


class ProjectReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    summary_status: Literal["ok", "needs_human"]
    summary_reason: str = ""
    rows: list[dict[str, Any]]
    sections: dict[str, list[dict[str, Any]]]
    text: str

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def _section_for(row: Mapping[str, Any]) -> str:
    risk = str(row.get("risk_classification", row.get("classification", ""))).lower()
    if risk in {"critical", "at_risk", "at risk"}:
        return "at_risk"

    status = str(row.get("status", "unknown")).lower().replace(" ", "_")
    if status in {"waiting", "waiting_for_reply", "awaiting_reply"}:
        return "waiting_for_reply"
    if status in {"awaiting_approval", "needs_decision", "needs_your_decision", "approval_pending"}:
        return "needs_your_decision"
    if status in {"done", "succeeded", "complete", "completed"}:
        return "done"
    if status in {"unknown", "needs_human", "failed", "cancelled", "canceled"}:
        return "unknown"
    return "unknown"


def _source_text(sources: Any) -> str:
    if isinstance(sources, str):
        return sources or "none"
    if isinstance(sources, Iterable) and not isinstance(sources, (bytes, Mapping)):
        values: list[str] = []
        for source in sources:
            if isinstance(source, Mapping):
                values.append(str(source.get("ref") or source.get("source") or json.dumps(source, sort_keys=True)))
            else:
                values.append(str(source))
        return ", ".join(values) or "none"
    return "none"


class ReportBuilder:
    """Build fixed report rows from state and ask the model only for summary."""

    TASK = "Write one concise summary paragraph for this project status report."
    SYSTEM = (
        "Summarize only the supplied state rows. Do not add, remove, recategorize, "
        "or alter report rows. Do not invent facts, dates, or numbers. Return only "
        "a single paragraph in the requested JSON schema."
    )

    def __init__(self, model_adapter: Any | None = None):
        adapter = model_adapter or complete
        self._complete: Callable[[str, str, Any, Any], Any] = (
            adapter.complete if hasattr(adapter, "complete") else adapter
        )

    def build(self, state_rows: Iterable[Mapping[str, Any]]) -> ProjectReport:
        """Group immutable copies of state rows and render source/confidence lines."""
        rows = [dict(row) for row in state_rows]
        for index, row in enumerate(rows):
            if "sources" not in row or "confidence" not in row:
                raise ValueError(f"state row {index} must contain sources and confidence")
            confidence = row["confidence"]
            if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
                raise ValueError(f"state row {index} has invalid confidence")

        sections: OrderedDict[str, list[dict[str, Any]]] = OrderedDict(
            (section, []) for section in REPORT_SECTIONS
        )
        for row in rows:
            sections[_section_for(row)].append(row)

        text_lines = ["Project status"]
        for section, section_rows in sections.items():
            text_lines.append(f"\n{section.replace('_', ' ').title()}")
            if not section_rows:
                text_lines.append("- None")
                continue
            for row in section_rows:
                label = str(row.get("record_id") or row.get("submittal_id") or row.get("id") or row.get("claim") or "State row")
                status = str(row.get("status", row.get("risk_classification", row.get("classification", "unknown"))))
                text_lines.append(
                    f"- {label}: {status}; sources: {_source_text(row['sources'])}; "
                    f"confidence: {float(row['confidence']):.2f}"
                )

        payload = {"sections": sections, "row_count": len(rows)}
        summary_response = self._complete(self.TASK, self.SYSTEM, payload, SummaryOutput)
        if isinstance(summary_response, NeedsHuman):
            summary = ""
            summary_status = "needs_human"
            summary_reason = summary_response.reason
        else:
            try:
                output = SummaryOutput.model_validate(summary_response)
                summary = output.summary
                summary_status = "ok"
                summary_reason = ""
            except Exception as exc:
                summary = ""
                summary_status = "needs_human"
                summary_reason = f"Model summary failed validation: {exc}"

        return ProjectReport(
            summary=summary,
            summary_status=summary_status,
            summary_reason=summary_reason,
            rows=rows,
            sections=dict(sections),
            text="\n".join(text_lines),
        )


def build_report(
    state_rows: Iterable[Mapping[str, Any]],
    model_adapter: Any | None = None,
) -> ProjectReport:
    """Convenience entry point for building a report from persisted state rows."""
    return ReportBuilder(model_adapter).build(state_rows)
