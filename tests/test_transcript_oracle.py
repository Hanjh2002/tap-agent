"""Tests for the `assert_no_orphaned_tool_calls` fixture itself (tests/conftest.py).

The fixture is the oracle other tests rely on to judge transcripts, so it must be
verified on its own. These tests feed it hand-built transcripts; Agent, Harness and
providers are not involved.

- Invariant: every AssistantMessage with k tool calls is followed immediately by k
  ToolResultMessages whose ids match its calls in order, and every
  ToolResultMessage belongs to such a block. Order matters because tools run one
  at a time, so results are appended in call order.
- `test_oracle_rejects`: invalid transcripts must raise AssertionError, i.e. the
  oracle is not too loose (the old id-set fixture let several of these through).
- `test_oracle_accepts`: valid transcripts must pass, i.e. the oracle is not too
  strict, including ids reused across blocks and within one block.
"""

from __future__ import annotations

import pytest

from tap.messages import UserMessage, AssistantMessage, ToolCall, ToolResultMessage


# -------------HELPER----------------
def U():
    return UserMessage(content="hello")

def A(*ids):
    tool_calls = tuple(
        ToolCall(id=x, name="read", arguments={}) for x in ids
        )
    return AssistantMessage(
        tool_calls=tool_calls, 
        stop_reason="tool_use" if ids else "end_turn"
        )

def T(call_id):
    return ToolResultMessage(
        tool_call_id=call_id,
        name="read",
        content="",
        ok=True
    )

# ------------TESTING-----------------
@pytest.mark.parametrize("messages", [
    pytest.param([U(), A("c1"), T("c1"), A("c1")], id="dup_id_orphan"),
    pytest.param([U(), A("c1", "c2"), T("c1")], id="missing_one_of_two"),
    pytest.param([U(), A("c1"), T("c2")], id="wrong_id"),
    pytest.param([U(), T("c1")], id="stray_result"),
    pytest.param([U(), A("c1"), U(), T("c1")], id="result_not_adjacent"),
    pytest.param([U(), A("c1"), T("c1"), T("c1")], id="duplicate_result"),
    pytest.param([U(), A("c1", "c1"), T("c1")], id="dup_id_in_block_missing_one"),
    pytest.param([U(), A("c1", "c2"), T("c2"), T("c1")], id="results_reordered"),
])
def test_oracle_rejects(messages, assert_no_orphaned_tool_calls):
    with pytest.raises(AssertionError):
        assert_no_orphaned_tool_calls(messages)


@pytest.mark.parametrize("messages", [
    pytest.param([], id="empty"),
    pytest.param([U(), A()], id="text_only"), 
    pytest.param([U(), A("c1"), T("c1"), A(), U(), A("c2"), T("c2"), A()], id="normal_two_turns"),
    pytest.param([U(), A("c1", "c2"), T("c1"), T("c2"), A()], id="two_calls_one_block"),
    pytest.param([U(), A("c1"), T("c1"), A("c1"), T("c1")], id="same_id_reused_correctly"),
    pytest.param([U(), A("c1", "c1"), T("c1"), T("c1")], id="dup_id_in_block_complete"),
])
def test_oracle_accepts(messages, assert_no_orphaned_tool_calls):
    assert_no_orphaned_tool_calls(messages)
    