import pytest

from tap.messages import AssistantMessage, ToolResultMessage


@pytest.fixture
def assert_no_orphaned_tool_calls():
    """Check that a transcript pairs every tool call with its result *by position*.

    Invariant (checked left to right):
    - an AssistantMessage with k tool calls is followed immediately by exactly k
      ToolResultMessages, whose `tool_call_id`s equal the call ids *in order*;
    - every ToolResultMessage belongs to such a block (no stray or duplicate result).

    An orphaned call (present in a request but missing its result) causes the next
    provider request to be rejected.

    Why by position, not by id: tool call ids are not guaranteed unique across a
    transcript (session files written before the provider fix reuse
    "call_<i>_<name>"), so an id-set check accepts an orphan whose id was resolved
    in an earlier block. The oracle must not share that assumption with
    `Agent.cancel_pending_tool_calls`.

    Why in order: tools run one at a time, so results are appended in call order.
    Relax to a match by id only if tools run in parallel and results may arrive
    out of order.
    """

    def _check(messages) -> None:
        i = 0
        while i < len(messages):
            m = messages[i]
            if isinstance(m, AssistantMessage) and m.tool_calls:
                k = len(m.tool_calls)
                block = messages[i+1 : i+1+k]
                assert len(block) == k, f"index {i}: assistant has {k} tool call(s) but only {len(block)} message(s) follow"
                assert all(isinstance(x, ToolResultMessage) for x in block), f"index {i}: expected {k} ToolResultMessage(s) after assistant, got {[type(x).__name__ for x in block]}"
                call_ids = [c.id for c in m.tool_calls]
                result_ids = [r.tool_call_id for r in block]
                
                assert call_ids == result_ids, f"index {i}: call ids {call_ids!r} do not match result ids {result_ids!r} in order"
                i += 1 + k

            elif isinstance(m, ToolResultMessage):
                assert False, f"index {i}: ToolResultMessage for {m.tool_call_id!r} does not follow an assistant tool call (stray or duplicate result)"     

            else:
                i += 1
    

    return _check
