from datetime import date

from amber.intelligence.risk import assess_schedule_risk


def test_hand_calculated_safe_submit_date_and_float():
    report = assess_schedule_risk(
        [{"submittal_id": "SUB-EXAMPLE", "status": "not_submitted", "_row_ref": "submittals.csv:2"}],
        [{
            "submittal_id": "SUB-EXAMPLE",
            "required_on_site_date": "2027-02-01",
            "lead_time_days": "21",
            "review_days": "10",
            "resubmittal_buffer_days": "5",
            "_row_ref": "schedule.csv:2",
        }],
        date(2026, 12, 5),
    )

    risk = report.rows[0]
    # Feb 1 minus 21, 10 and 5 days = Dec 27; Dec 27 is 22 days after Dec 5.
    assert risk.latest_safe_submit_date == "2026-12-27"
    assert risk.float_days == 22
    assert risk.classification == "watch"
    assert risk.rows_used == ("schedule.csv:2", "submittals.csv:2")


def test_missing_lead_time_returns_unknown_with_reason():
    report = assess_schedule_risk(
        [{"submittal_id": "SUB-EXAMPLE", "status": "not_submitted"}],
        [{
            "submittal_id": "SUB-EXAMPLE",
            "required_on_site_date": "2027-02-01",
            "review_days": "10",
            "resubmittal_buffer_days": "5",
        }],
        date(2026, 12, 5),
    )

    risk = report.rows[0]
    assert risk.latest_safe_submit_date is None
    assert risk.float_days is None
    assert risk.classification == "unknown"
    assert any("lead_time_days" in reason for reason in risk.missing_inputs)
