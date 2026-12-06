from pathlib import Path

import pytest
from pydantic import ValidationError

from amber.config import AppConfig, load_config


ROOT = Path(__file__).resolve().parents[1]


def test_loads_project_config():
    config = load_config(ROOT / "config.yaml")

    assert config.late_threshold_days == 7
    assert config.at_risk_threshold_days == 14
    assert config.max_retries == 3
    assert config.step_limit == 50
    assert config.confidence_threshold_high == 0.8
    assert config.confidence_threshold_low == 0.5


def test_rejects_missing_config_key():
    with pytest.raises(ValidationError, match="step_limit"):
        AppConfig.model_validate({
            "late_threshold_days": 7,
            "at_risk_threshold_days": 14,
            "max_retries": 3,
            "confidence_threshold_high": 0.8,
            "confidence_threshold_low": 0.5,
        })


def test_rejects_unknown_config_key():
    with pytest.raises(ValidationError, match="unexpected_setting"):
        AppConfig.model_validate({
            "late_threshold_days": 7,
            "at_risk_threshold_days": 14,
            "max_retries": 3,
            "step_limit": 50,
            "confidence_threshold_high": 0.8,
            "confidence_threshold_low": 0.5,
            "unexpected_setting": True,
        })
