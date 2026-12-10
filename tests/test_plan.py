"""Tests for the plan tool (update_plan) and the schema cleaner it depends on.

Three groups:
1. PlanTool.execute: valid arguments replace the plan and return the rendered
   checklist; invalid arguments return ToolResult(ok=False) instead of raising;
   each call replaces the whole list (re-planning).
2. PlanState.render: the empty plan, and one glyph per status.
3. _clean_schema_for_gemini: the plan tool's schema nests a model (PlanStep), so
   pydantic emits $ref/$defs, which Gemini rejects. After cleaning, none may be
   left. This locks in a bug fixed in Phase 1.
"""

from __future__ import annotations

import json

from tap.providers.gemini import _clean_schema_for_gemini
from tap.tools.plan import PlanState, PlanStep, PlanTool


# ---------------------------------------------------------------------------
# 1. PlanTool.execute
# ---------------------------------------------------------------------------

def test_execute_valid_writes_state_and_returns_checklist():
    state = PlanState()
    tool = PlanTool(state)

    result = tool.execute({
        "steps": [
            {"content": "Read the project layout", "status": "done"},
            {"content": "Write the plan tool", "status": "in_progress"},
            {"content": "Wire it into the CLI", "status": "pending"},
        ]
    })

    assert result.ok is True
    assert len(state.steps) == 3
    assert state.steps[0].content == "Read the project layout"
    assert state.steps[1].status == "in_progress"
    assert "📋 Plan:" in result.output
    assert "Wire it into the CLI" in result.output


def test_execute_defaults_status_to_pending():
    state = PlanState()
    tool = PlanTool(state)

    result = tool.execute({"steps": [{"content": "Step with no status"}]})

    assert result.ok is True
    assert state.steps[0].status == "pending"


def test_execute_invalid_status_returns_error_not_raise():
    state = PlanState()
    tool = PlanTool(state)

    result = tool.execute({"steps": [{"content": "x", "status": "WRONG"}]})

    assert result.ok is False
    assert "Invalid arguments" in result.output
    assert state.steps == []


def test_execute_missing_steps_returns_error():
    state = PlanState()
    tool = PlanTool(state)

    result = tool.execute({})

    assert result.ok is False
    assert state.steps == []


def test_re_plan_overwrites_whole_list():
    state = PlanState()
    tool = PlanTool(state)

    tool.execute({"steps": [
        {"content": "A", "status": "pending"},
        {"content": "B", "status": "pending"},
    ]})
    tool.execute({"steps": [{"content": "C", "status": "in_progress"}]})

    assert len(state.steps) == 1
    assert state.steps[0].content == "C"


# ---------------------------------------------------------------------------
# 2. PlanState.render
# ---------------------------------------------------------------------------

def test_render_empty():
    assert PlanState().render() == "(empty plan)"


def test_render_glyphs_match_status():
    state = PlanState()
    state.set_steps([
        PlanStep(content="finished step", status="done"),
        PlanStep(content="current step", status="in_progress"),
        PlanStep(content="waiting step", status="pending"),
    ])
    out = state.render()

    assert "✓ 1. finished step" in out
    assert "▶ 2. current step" in out
    assert "☐ 3. waiting step" in out


# ---------------------------------------------------------------------------
# 3. Schema cleaner: no $ref/$defs left from the nested model
# ---------------------------------------------------------------------------

def test_plan_schema_has_no_ref_after_cleaning():
    tool = PlanTool(PlanState())
    cleaned = _clean_schema_for_gemini(tool.input_schema)
    blob = json.dumps(cleaned)

    assert "$ref" not in blob
    assert "$defs" not in blob
    items = cleaned["properties"]["steps"]["items"]
    assert items["type"] == "object"
    assert "content" in items["properties"]
    assert "status" in items["properties"]


def test_cleaner_still_strips_flat_keys():
    schema = {
        "title": "Foo",
        "type": "object",
        "additionalProperties": False,
        "properties": {"x": {"title": "X", "type": "string"}},
    }
    cleaned = _clean_schema_for_gemini(schema)

    assert "title" not in cleaned
    assert "additionalProperties" not in cleaned
    assert "title" not in cleaned["properties"]["x"]
    assert cleaned["properties"]["x"]["type"] == "string"
