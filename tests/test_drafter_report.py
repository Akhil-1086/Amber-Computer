from amber.intelligence.drafter import draft_chaser
from amber.intelligence.report import REPORT_SECTIONS, build_report


def test_drafter_cites_every_fact_used_and_tone_steps_up():
    sources = {
        "item": "submittals.csv:2",
        "due_date": "submittals.csv:2",
        "days_late": "submittals.csv:2",
        "required_date": "schedule.csv:2",
        "previous_contact": "mailbox/MAIL-001.json:1",
    }
    first = draft_chaser(
        "mira@copperfinch.example.com", "SUB-001 package", "2026-11-10", 25,
        "2027-01-13", "emailed on 2026-12-01", fact_sources=sources,
    )
    second = draft_chaser(
        "mira@copperfinch.example.com", "SUB-001 package", "2026-11-10", 25,
        "2027-01-13", "emailed on 2026-12-01", follow_up_round=2, fact_sources=sources,
    )

    assert first.status == "drafted"
    assert first.tone == "courteous"
    assert second.tone == "direct"
    for fact in first.facts_used:
        assert str(fact.value) in first.body
        assert fact.source in first.body
    assert first.facts_used[-1].source == "mailbox/MAIL-001.json:1"


def test_escalation_round_hands_off_before_drafting():
    draft = draft_chaser(
        "mira@copperfinch.example.com", "SUB-001 package", "2026-11-10", 25,
        "2027-01-13", None, follow_up_round=3, fact_sources={},
    )

    assert draft.status == "needs_human"
    assert draft.needs_human
    assert draft.body == ""


def test_report_rows_match_state_exactly_and_text_has_sources_confidence():
    state_rows = [
        {"record_id": "SUB-1", "status": "waiting", "sources": ["submittals.csv:2"], "confidence": 0.9},
        {"record_id": "SUB-2", "status": "awaiting_approval", "sources": ["vendors.csv:3"], "confidence": 0.7},
        {"record_id": "SUB-3", "status": "done", "sources": ["log.csv:4"], "confidence": 1.0},
        {"record_id": "SUB-4", "status": "needs_human", "sources": [], "confidence": 0.3},
        {"record_id": "SUB-5", "status": "running", "risk_classification": "critical", "sources": ["schedule.csv:6"], "confidence": 0.8},
    ]
    summary_inputs = []

    def summarize(task, system, data, schema):
        summary_inputs.append(data)
        return {"summary": "Two items need attention; one item is complete."}

    report = build_report(state_rows, summarize)
    emitted_rows = [row for section in REPORT_SECTIONS for row in report.sections[section]]

    assert report.rows == state_rows
    assert sorted(emitted_rows, key=lambda row: row["record_id"]) == sorted(state_rows, key=lambda row: row["record_id"])
    assert len(summary_inputs) == 1
    assert sum(len(report.sections[section]) for section in REPORT_SECTIONS) == len(state_rows)
    assert "submittals.csv:2" in report.text
    assert "confidence: 0.90" in report.text
    assert report.summary == "Two items need attention; one item is complete."
    assert report.summary_status == "ok"
