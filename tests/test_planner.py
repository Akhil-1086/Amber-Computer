from amber.config import AppConfig
from amber.engine.planner import FixedReplyModelAdapter, PlanValidationError, Planner


TOOLS = ["log.query", "schedule.query", "mail.send"]
DATA = {
    "late_submittals": [
        {"submittal_id": "SUB-002", "source_ref": "submittals.csv:3"},
        {"submittal_id": "SUB-007", "source_ref": "submittals.csv:8"},
    ]
}


def plan_with(*steps):
    return {
        "goal": "Chase verified late submittals",
        "success_criteria": ["Each real late row is handled once"],
        "assumptions": [],
        "questions": [],
        "missing_tools": [],
        "steps": list(steps),
    }


def step(step_id, tool="log.query", depends_on=None, for_each=None):
    return {
        "id": step_id,
        "kind": "query",
        "tool_or_specialist": tool,
        "depends_on": [] if depends_on is None else depends_on,
        "for_each": for_each,
        "done_when": "The registered query completed.",
    }


def planner(reply=None, step_limit=50):
    config = AppConfig(
        late_threshold_days=7,
        at_risk_threshold_days=14,
        max_retries=3,
        step_limit=step_limit,
        confidence_threshold_high=0.8,
        confidence_threshold_low=0.5,
        model_name="claude-sonnet-5-5",
    )
    return Planner(FixedReplyModelAdapter(reply), config)


def test_fixed_stub_produces_valid_plan():
    result = planner().plan("Review late submittals", TOOLS, DATA)
    assert result["goal"]
    assert result["steps"][0]["tool_or_specialist"] == "log.query"


def test_for_each_expands_only_real_rows():
    reply = plan_with(step("chase", tool="mail.send", for_each="late_submittals"))
    result = planner(reply).plan("Chase late records", TOOLS, DATA)

    assert [item["record_id"] for item in result["steps"]] == ["SUB-002", "SUB-007"]
    assert [item["id"] for item in result["steps"]] == ["chase[SUB-002]", "chase[SUB-007]"]
    assert all(item["for_each"] is None for item in result["steps"])


def test_unknown_tool_is_rejected_with_clear_message():
    reply = plan_with(step("s1", tool="mail.magic"))
    try:
        planner(reply).plan("Do work", TOOLS, DATA)
    except PlanValidationError as exc:
        assert "unknown tool" in str(exc).lower()
        assert "mail.magic" in str(exc)
    else:
        raise AssertionError("Unknown tool plan was accepted")


def test_dependency_cycle_is_rejected_with_clear_message():
    reply = plan_with(
        step("s1", depends_on=["s2"]),
        step("s2", depends_on=["s1"]),
    )
    try:
        planner(reply).plan("Do work", TOOLS, DATA)
    except PlanValidationError as exc:
        assert "cycle" in str(exc).lower()
        assert "s1" in str(exc) and "s2" in str(exc)
    else:
        raise AssertionError("Cyclic plan was accepted")


def test_expansion_cannot_exceed_step_limit():
    reply = plan_with(step("chase", tool="mail.send", for_each="late_submittals"))
    try:
        planner(reply, step_limit=1).plan("Chase late records", TOOLS, DATA)
    except PlanValidationError as exc:
        assert "expansion produced 2 steps" in str(exc)
    else:
        raise AssertionError("Expanded plan over the limit was accepted")
