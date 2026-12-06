"""Deterministic construction schedule-risk calculations."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, timedelta
from typing import Any, Iterable, Mapping


@dataclass(frozen=True)
class RiskRow:
    """One submittal's safe-submit calculation and its source rows."""

    submittal_id: str
    latest_safe_submit_date: str | None
    float_days: int | None
    classification: str
    dependent_activity_count: int
    rows_used: tuple[str, ...]
    missing_inputs: tuple[str, ...]


@dataclass(frozen=True)
class ScheduleRiskReport:
    """Ranked risk rows and inputs that prevented a calculation."""

    rows: tuple[RiskRow, ...]
    missing_inputs: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "rows": [asdict(row) for row in self.rows],
            "missing_inputs": list(self.missing_inputs),
        }


_COMPLETED_LEAD_STATUSES = {"submitted", "under_review", "approved"}
_COMPLETED_REVIEW_STATUSES = {"approved"}


def _parse_date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == value else None


def _nonnegative_days(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        days = int(value)
    except (TypeError, ValueError):
        return None
    if str(days) != str(value).strip() or days < 0:
        return None
    return days


def assess_schedule_risk(
    submittals: Iterable[Mapping[str, Any]],
    schedule_rows: Iterable[Mapping[str, Any]],
    today: date | str,
    *,
    at_risk_threshold_days: int = 14,
    dependent_activity_counts: Mapping[str, int] | None = None,
) -> ScheduleRiskReport:
    """Calculate and rank safe-submit dates without consulting the system clock.

    The base formula is required-on-site minus lead time, review time and
    resubmittal buffer. For a submitted/in-review item, lead time is complete;
    for an approved item, lead, review and resubmittal stages are complete.
    Missing or invalid inputs produce ``unknown`` rather than an estimate.
    ``schedule_rows`` should retain a ``_row_ref`` (for example
    ``schedule.csv:14``); otherwise a reference is derived from its position.
    """
    if isinstance(today, str):
        current_day = _parse_date(today)
        if current_day is None:
            raise ValueError("today must be a valid ISO date")
    elif isinstance(today, date):
        current_day = today
    else:
        raise TypeError("today must be a date or ISO date string")
    if isinstance(at_risk_threshold_days, bool) or at_risk_threshold_days < 0:
        raise ValueError("at_risk_threshold_days must be a non-negative integer")

    submittal_by_id: dict[str, Mapping[str, Any]] = {}
    for row in submittals:
        record_id = str(row.get("submittal_id", "")).strip()
        if record_id:
            submittal_by_id[record_id] = row

    dependencies = dependent_activity_counts or {}
    risks: list[RiskRow] = []
    all_missing: list[str] = []
    for position, schedule in enumerate(schedule_rows, start=2):
        record_id = str(schedule.get("submittal_id", "")).strip()
        ref = str(schedule.get("_row_ref") or f"schedule.csv:{position}")
        source_refs = [ref]
        missing: list[str] = []
        submittal = submittal_by_id.get(record_id)
        if submittal is None:
            missing.append(f"{record_id or ref}: matching submittal record is missing")
        else:
            submittal_ref = submittal.get("_row_ref")
            if submittal_ref:
                source_refs.append(str(submittal_ref))

        required_on_site = _parse_date(schedule.get("required_on_site_date"))
        if required_on_site is None:
            missing.append(f"{record_id or ref}: required_on_site_date is missing or invalid")

        status = str((submittal or {}).get("status", "")).strip().lower()
        if submittal is not None and not status:
            missing.append(f"{record_id or ref}: status is missing")

        lead = _nonnegative_days(schedule.get("lead_time_days"))
        review = _nonnegative_days(schedule.get("review_days"))
        buffer = _nonnegative_days(schedule.get("resubmittal_buffer_days"))
        for field, value in (
            ("lead_time_days", lead),
            ("review_days", review),
            ("resubmittal_buffer_days", buffer),
        ):
            if value is None:
                missing.append(f"{record_id or ref}: {field} is missing or invalid")

        safe_submit: date | None = None
        float_days: int | None = None
        classification = "unknown"
        if not missing and required_on_site is not None and lead is not None and review is not None and buffer is not None:
            remaining_lead = 0 if status in _COMPLETED_LEAD_STATUSES else lead
            remaining_review = 0 if status in _COMPLETED_REVIEW_STATUSES else review
            remaining_buffer = 0 if status in _COMPLETED_REVIEW_STATUSES else buffer
            safe_submit = required_on_site - timedelta(days=remaining_lead + remaining_review + remaining_buffer)
            float_days = (safe_submit - current_day).days
            if float_days < 0:
                classification = "critical"
            elif float_days < at_risk_threshold_days:
                classification = "at_risk"
            else:
                classification = "watch"

        if missing:
            all_missing.extend(missing)
        dependent_count = dependencies.get(record_id, 0)
        risks.append(RiskRow(
            submittal_id=record_id,
            latest_safe_submit_date=safe_submit.isoformat() if safe_submit else None,
            float_days=float_days,
            classification=classification,
            dependent_activity_count=dependent_count,
            rows_used=tuple(source_refs),
            missing_inputs=tuple(missing),
        ))

    risks.sort(key=lambda item: (
        item.float_days is None,
        item.float_days if item.float_days is not None else 0,
        -item.dependent_activity_count,
        item.submittal_id,
    ))
    return ScheduleRiskReport(rows=tuple(risks), missing_inputs=tuple(all_missing))
