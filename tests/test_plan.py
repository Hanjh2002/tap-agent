"""Tests for the plan tool (update_plan) and the schema cleaner it depends on.

Four groups:
1. PlanTool.execute: valid arguments replace the plan and return the rendered
   checklist; invalid arguments return ToolResult(ok=False) instead of raising;
   each call replaces the whole list (re-planning).
2. PlanState: render shows the empty plan and one glyph per status; clear
   empties the plan in place, so the tool and the CLI still share one object.
3. _clean_schema_for_gemini: the plan tool's schema nests a model (PlanStep), so
   pydantic emits $ref/$defs, which Gemini rejects. After cleaning, none may be
   left. This locks in a bug fixed in Phase 1.
4. plan_steps_from_messages: rebuilds the plan from a transcript, so /resume
   can show the plan of the session it loads.
   - Invariant: for a transcript produced by a real run, the result equals the
     PlanState at the end of that run.
   - PlanState changes only when update_plan succeeds, so the result is the
     steps of the last update_plan call whose result (found by position, right
     after its assistant message) has ok=True; none gives an empty plan.
   - Each test is a transcript where a simpler rule returns the wrong plan:
     taking the last call whatever its result, matching results by id (older
     session files reuse ids), pairing the n-th update_plan call with the n-th
     update_plan result (a call without a result shifts later pairs), numbering
     calls after filtering out other tools, reading only the first call of a
     message, or raising on arguments that no longer validate.
"""

from __future__ import annotations

import json
import pytest

from tap.messages import AssistantMessage, UserMessage, ToolCall, ToolResultMessage
from tap.providers.gemini import _clean_schema_for_gemini
from tap.tools.plan import PlanState, PlanStep, PlanTool, plan_steps_from_messages


# ---------------------------------------------------------------------------
# 1. PlanTool.execute
# ---------------------------------------------------------------------------

def test_execute_valid_writes_state_and_returns_checklist() -> None:
    """Valid arguments are written to the shared PlanState, steps and statuses
    in order, and the rendered checklist is returned to the model."""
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


def test_execute_defaults_status_to_pending() -> None:
    """A step sent without a status is accepted as pending, not rejected."""
    state = PlanState()
    tool = PlanTool(state)

    result = tool.execute({"steps": [{"content": "Step with no status"}]})

    assert result.ok is True
    assert state.steps[0].status == "pending"


def test_execute_invalid_status_returns_error_not_raise() -> None:
    """An unknown status gives ToolResult(ok=False) instead of an exception, so
    the model reads the error and can retry, and the plan stays unchanged."""
    state = PlanState()
    tool = PlanTool(state)

    result = tool.execute({"steps": [{"content": "x", "status": "WRONG"}]})

    assert result.ok is False
    assert "Invalid arguments" in result.output
    assert state.steps == []


def test_execute_missing_steps_returns_error() -> None:
    """Arguments without `steps` are rejected with ok=False; an empty call must
    not be read as "clear the plan"."""
    state = PlanState()
    tool = PlanTool(state)

    result = tool.execute({})

    assert result.ok is False
    assert state.steps == []


def test_re_plan_overwrites_whole_list() -> None:
    """Each call replaces the whole list: steps missing from the new call are
    dropped, not kept or merged."""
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

def test_render_empty() -> None:
    """A plan with no steps renders a placeholder, not an empty string."""
    assert PlanState().render() == "(empty plan)"


def test_render_glyphs_match_status() -> None:
    """Each status has its own glyph, and steps are numbered from 1 in order."""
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


def test_plan_state_clear_empties_steps() -> None:
    """clear() empties the plan, and the tool still writes to the same state
    afterwards: a clear that replaced the object instead of emptying it would
    leave the tool and the CLI on different objects.

    The steps are written through the tool, as the model writes them.
    """
    p1, p2 = step_plan()
    state = PlanState()
    tool = PlanTool(state)

    tool.execute({"steps": p1})
    state.clear()

    assert state.steps == []
    assert state.render() == "(empty plan)"

    tool.execute({"steps": p2})
    assert state.steps == [PlanStep(**d) for d in p2]


# ---------------------------------------------------------------------------
# 3. Schema cleaner: no $ref/$defs left from the nested model
# ---------------------------------------------------------------------------

def test_plan_schema_has_no_ref_after_cleaning() -> None:
    """The nested PlanStep schema is inlined: no $ref/$defs left, and the item
    schema still describes content and status."""
    tool = PlanTool(PlanState())
    cleaned = _clean_schema_for_gemini(tool.input_schema)
    blob = json.dumps(cleaned)

    assert "$ref" not in blob
    assert "$defs" not in blob
    items = cleaned["properties"]["steps"]["items"]
    assert items["type"] == "object"
    assert "content" in items["properties"]
    assert "status" in items["properties"]


def test_cleaner_still_strips_flat_keys() -> None:
    """On a schema without nesting, the cleaner still removes the keys Gemini
    rejects (title, additionalProperties) at every level and keeps the types."""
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


# ---------------------------------------------------------------------------
# 4. plan_steps_from_messages: rebuild the plan from a transcript
# ---------------------------------------------------------------------------
# Transcripts are built by hand: U_* is a user turn, A one assistant message,
# T the result of one call. Each result follows its call with the same id and
# tool name, as in a real run; a transcript a real run cannot produce would test
# the wrong thing.

def U_fix():
    return UserMessage(content="fix the bug")


def U_read():
    return UserMessage(content="read 2 files")


def A(tool_name, *ids, step=None):
    """Assistant message calling `tool_name` once per id.

    For update_plan every call gets the same `step` list; build the message by
    hand when calls in one message need different plans.
    """
    tool_calls = tuple(
        ToolCall(
            id=x,
            name=tool_name,
            arguments={"steps": step} if tool_name=="update_plan" else {})
        for x in ids
    )
    return AssistantMessage(
        tool_calls=tool_calls,
        stop_reason="tool_use"
        )


def T(tool_name, call_id, ok=True, content=""):
    """Result of one call; `ok` says whether the tool actually ran."""
    return ToolResultMessage(
        tool_call_id=call_id,
        name=tool_name,
        content=content,
        ok=ok)


def step_plan():
    """Two different plans, as raw argument dicts (what the model sends).

    New lists on every call, so tests never share mutable data. Compare results
    with [PlanStep(**d) for d in p]: a PlanStep never equals a dict.
    """
    steps_p1 = [
        {"content": "Read storage.py", "status": "done"},
        {"content": "Fix load", "status": "pending"}
    ]

    steps_p2 = [
        {"content": "Read README.md", "status": "done"},
        {"content": "Read CHANGELOG.md", "status": "pending"}
    ]
    return steps_p1, steps_p2


def test_plan_steps_from_messages_empty_transcript_is_empty() -> None:
    """No messages, no plan: the loop body never runs and the result is []."""
    transcript = []

    steps = plan_steps_from_messages(transcript)

    assert steps == []


def test_plan_steps_from_messages_ignores_other_tools() -> None:
    """A successful call to another tool is not a plan: the result stays empty."""
    transcript = [U_read(), A("read", "c1"), T("read", "c1")]

    steps = plan_steps_from_messages(transcript)

    assert steps == []


def test_plan_steps_from_messages_returns_single_plan() -> None:
    """One successful update_plan call: its steps are the plan, statuses kept."""
    p1, _ = step_plan()
    transcript = [U_fix(), A("update_plan", "c1", step=p1), T("update_plan", "c1")]

    steps = plan_steps_from_messages(transcript)

    assert steps == [PlanStep(**d) for d in p1]


def test_plan_steps_from_messages_returns_last_of_several_plans() -> None:
    """Two successful calls in two turns: the later one wins, as each set_steps
    replaces the whole list. Taking the first call would return p1."""
    p1, p2 = step_plan()
    transcript = [U_fix(), A("update_plan", "c1", step=p1), T("update_plan", "c1"),
                  U_read(), A("update_plan", "c2", step=p2), T("update_plan", "c2")]

    steps = plan_steps_from_messages(transcript)

    assert steps == [PlanStep(**d) for d in p2]


@pytest.mark.parametrize("content", ["Invalid arguments: ...", "cancelled by user"])
def test_plan_steps_from_messages_skips_unsuccessful_call(content) -> None:
    """A failed call (invalid arguments, or cancelled when an interrupted turn
    was repaired) never reached set_steps, so the previous plan stays. Only `ok`
    decides; the two contents are the two ways a real run produces ok=False."""
    p1, p2 = step_plan()
    transcript = [U_fix(), A("update_plan", "c1", step=p1), T("update_plan", "c1"),
                  U_read(), A("update_plan", "c2", step=p2), T("update_plan", "c2", ok=False, content=content)]

    steps = plan_steps_from_messages(transcript)

    assert steps == [PlanStep(**d) for d in p1]


def test_plan_steps_from_messages_skips_call_without_result() -> None:
    """tap stopped after the model sent the call but before the tool ran: the
    file ends with the call and no result, so the plan is unchanged."""
    p1, p2 = step_plan()
    transcript = [U_fix(), A("update_plan", "c1", step=p1), T("update_plan", "c1"),
                  U_read(), A("update_plan", "c2", step=p2)]

    steps = plan_steps_from_messages(transcript)

    assert steps == [PlanStep(**d) for d in p1]


@pytest.mark.parametrize("ok1, ok2, expected_idx", [(True, False, 0), (False, True, 1)])
def test_plan_steps_from_messages_pairs_results_by_position_not_id(ok1, ok2, expected_idx) -> None:
    """Older session files reuse ids across turns. Both calls here have id "c",
    so a lookup by id gives both calls the same ok value. Case 1 catches it
    whichever value the lookup keeps (first: returns p2; last: returns []);
    case 2 also catches keeping the first.

    The two calls carry different plans; with the same plan in both, the test
    could not tell which call was chosen and would pass a wrong implementation.
    """
    plans = step_plan()
    p1, p2 = plans
    expected = plans[expected_idx]
    transcript = [U_fix(), A("update_plan", "c", step=p1), T("update_plan", "c", ok=ok1),
                  U_read(), A("update_plan", "c", step=p2), T("update_plan", "c", ok=ok2)]

    steps = plan_steps_from_messages(transcript)

    assert steps == [PlanStep(**d) for d in expected]


def test_plan_steps_from_messages_last_call_in_one_message_wins() -> None:
    """Calls in one message run in order, so the later plan overwrites the
    earlier one. Built by hand because A gives every call the same plan."""
    p1, p2 = step_plan()
    transcript = [
        U_fix(),
        AssistantMessage(tool_calls=(ToolCall(id="c1", name="update_plan", arguments={"steps": p1}),
                                    ToolCall(id="c2", name="update_plan", arguments={"steps": p2}))),
        T("update_plan", "c1"), T("update_plan", "c2"),
    ]

    steps = plan_steps_from_messages(transcript)

    assert steps == [PlanStep(**d) for d in p2]


@pytest.mark.parametrize("bad_args", [
    pytest.param([{"content": "x", "status": "blocked"}], id="wrong-status"),
    pytest.param([{"status": "done"}], id="lack-of-content"),
    pytest.param("not a list", id="incorrect-format"),
])
def test_plan_steps_from_messages_skips_args_that_no_longer_validate(bad_args) -> None:
    """ok=True but the arguments fail validation today (the schema changed
    after the file was written): skip that call and keep the previous plan,
    instead of raising, so /resume never fails because of a plan."""
    p1, p2 = step_plan()
    transcript = [U_fix(), A("update_plan", "c1", step=p1), T("update_plan", "c1"),
                  U_read(), A("update_plan", "c2", step=bad_args), T("update_plan", "c2")]

    steps = plan_steps_from_messages(transcript)

    assert steps == [PlanStep(**d) for d in p1]


def test_plan_steps_from_messages_matches_live_plan_state() -> None:
    """The other tests set ok by hand, assuming ok=True exactly when set_steps
    ran. Here ok comes from the real tool, so the invariant is checked directly.

    The last call fails, so the answer is not simply the last call. The second
    assert pins the expected plan: without it, the test would also pass if both
    sides were empty.
    """
    state = PlanState()
    tool = PlanTool(state)
    p1, p2 = step_plan()
    args = [{"steps": p1},
            {"steps": [{"content": "x", "status": "WRONG"}]},
            {"steps": p2},
            {"steps": "oops"}]

    # Build one flat list of messages across the loop: extend, not append (that
    # would nest [A, T] as one element) and not `transcript = [...]` (that
    # would keep only the last pair).
    transcript = []
    for i, arg in enumerate(args):
        result = tool.execute(arg)
        transcript.extend(
            [A("update_plan", f"c{i+1}", step=arg["steps"]),
             T("update_plan", f"c{i+1}", ok=result.ok)]
        )

    steps = plan_steps_from_messages(transcript)

    assert steps == state.steps
    assert state.steps == [PlanStep(**d) for d in p2]


def test_plan_steps_from_messages_call_without_result_mid_transcript_does_not_shift_pairing() -> None:
    """c2 has no result and a user turn follows it: a session file resumed by
    an older tap (before /resume repaired files) and then continued.

    Pairing the n-th update_plan call with the n-th update_plan result shifts
    every later pair by one: c2 takes c3's result and the answer becomes p2.
    By position, the message after c2 is not a result, so c2 is skipped and c3
    keeps its own result.
    """
    p1, p3 = step_plan()
    p2 = [
        {"content": "Read x.md", "status": "done"},
        {"content": "Read y.md", "status": "pending"}
    ]
    transcript = [
        U_fix(), A("update_plan", "c1", step=p1), T("update_plan", "c1"),
        U_read(), A("update_plan", "c2", step=p2),
        U_read(), A("update_plan", "c3", step=p3), T("update_plan", "c3"),
    ]

    steps = plan_steps_from_messages(transcript)

    assert steps == [PlanStep(**d) for d in p3]


def test_plan_steps_from_messages_counts_other_calls_in_same_message() -> None:
    """The position k of a call counts every call in its message, not only
    update_plan ones. Here update_plan is call 1, so its result is 2 messages
    after the assistant message.

    Filtering out other tools before numbering would give update_plan k=0 and
    read the failed `read` result instead, returning an empty plan.
    """
    p1, _ = step_plan()
    transcript = [
        U_read(),
        AssistantMessage(tool_calls=(ToolCall(id="c1", name="read", arguments={"path": "x.py"}),
                                     ToolCall(id="c2", name="update_plan", arguments={"steps": p1}))),
        T("read", "c1", ok=False),
        T("update_plan", "c2", ok=True),
    ]

    steps = plan_steps_from_messages(transcript)

    assert steps == [PlanStep(**d) for d in p1]


def test_plan_steps_from_messages_skips_unanswered_calls_after_other_tool_at_end() -> None:
    """The session stopped right after an assistant message with two calls,
    `read` then `update_plan`, and neither has a result.

    The result of call k would be at index i + 1 + k, which is past the end for
    both calls. The `read` call is skipped by name before any end-of-list check,
    so the end check must hold for every index past the end, not only the first
    one; otherwise the `update_plan` call reads beyond the list. The plan never
    ran, so the rebuilt plan is empty.
    """
    p1, _ = step_plan()
    transcript = [
        U_read(),
        AssistantMessage(tool_calls=(
            ToolCall(id="c1", name="read", arguments={"path": "x.py"}),
            ToolCall(id="c2", name="update_plan", arguments={"steps": p1})
        )),
    ]

    steps = plan_steps_from_messages(transcript)

    assert steps == []