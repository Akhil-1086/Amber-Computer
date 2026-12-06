"""Strict loader for the project's shared operating thresholds."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


PositiveInt = Annotated[int, Field(gt=0)]
Confidence = Annotated[float, Field(ge=0.0, le=1.0)]


class AppConfig(BaseModel):
    """Configuration values shared by the planner and job engine."""

    model_config = ConfigDict(extra="forbid", strict=True)

    late_threshold_days: PositiveInt
    at_risk_threshold_days: PositiveInt
    max_retries: PositiveInt
    step_limit: PositiveInt
    confidence_threshold_high: Confidence
    confidence_threshold_low: Confidence
    model_name: Annotated[str, Field(min_length=1)]

    @model_validator(mode="after")
    def confidence_thresholds_are_ordered(self) -> "AppConfig":
        if self.confidence_threshold_high <= self.confidence_threshold_low:
            raise ValueError("confidence_threshold_high must be greater than confidence_threshold_low")
        return self


def load_config(path: str | Path | None = None) -> AppConfig:
    """Load YAML and validate every key and value with Pydantic.

    By default, reads the repository's root ``config.yaml``. Missing and
    unknown keys are rejected because the model has no defaults and forbids
    extra fields.
    """
    config_path = Path(path) if path is not None else Path(__file__).resolve().parents[1] / "config.yaml"
    with config_path.open("r", encoding="utf-8") as stream:
        raw: Any = yaml.safe_load(stream)
    if not isinstance(raw, dict):
        raise ValueError(f"Configuration at {config_path} must be a YAML mapping")
    return AppConfig.model_validate(raw)
