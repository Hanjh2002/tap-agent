"""Tests for AgentHarness, which drives the Agent generator and runs the tools it requests.

Every test uses a real Agent, a scripted provider (the model's replies are fixed in
advance) and a fake tool executor, so no API key or real tool is needed.

Covered:
- the executor is called once per tool call, in order;
- an executor that raises an Exception becomes a failed ToolResult (ok=False);
- events unrelated to tools are forwarded to the caller;
- the executor can be wrapped (logging, confirmation) without touching the Agent;
- Ctrl+C (KeyboardInterrupt) while a tool runs still propagates, and the transcript
  is repaired so the next turn is valid.
"""

from __future__ import annotations

import pytest

from tap.agent import Agent
from tap.events import ToolCallEndEvent, ToolCallStartEvent
from tap.harness import AgentHarness
from tap.messages import AssistantMessage, ToolCall
from tap.tools.base import ToolResult


class FakeProvider:
    """Scripted model: each generate() call returns the next response, in order.

    Running out of responses raises IndexError, which usually means the test
    scripted fewer model turns than the scenario needs.
    """

    def __init__(self, responses):
        self._responses = list(responses)

    def generate(self, **kwargs):
        return self._responses.pop(0)


def test_harness_calls_executor_for_each_tool_call() -> None:
    """The executor is called once for every ToolCallStartEvent, in call order."""
    executor_calls = []

    def executor(name: str, args: dict) -> ToolResult:
        executor_calls.append((name, args))
        return ToolResult(output=f"result of {name}", ok=True)

    provider = FakeProvider([
        AssistantMessage(
            tool_calls=(
                ToolCall(id="c1", name="alpha", arguments={"x": 1}),
                ToolCall(id="c2", name="beta", arguments={"y": 2}),
            ),
            stop_reason="tool_use",
        ),
        AssistantMessage(text="done", stop_reason="end_turn"),
    ])
    agent = Agent(provider=provider, tools=[], system="test")
    harness = AgentHarness(agent=agent, tool_executor=executor)

    list(harness.chat("go"))

    assert executor_calls == [
        ("alpha", {"x": 1}),
        ("beta", {"y": 2}),
    ]


def test_harness_wraps_executor_exception_as_ok_false() -> None:
    """An Exception raised by the executor becomes a ToolResult with ok=False.

    Only Exception subclasses are caught; KeyboardInterrupt is a BaseException and
    propagates (see the Ctrl+C tests below).
    """
    def crashing_executor(name, args):
        raise RuntimeError("boom in executor")

    provider = FakeProvider([
        AssistantMessage(
            tool_calls=(ToolCall(id="c1", name="x", arguments={}),),
            stop_reason="tool_use",
        ),
        AssistantMessage(text="ok", stop_reason="end_turn"),
    ])
    agent = Agent(provider=provider, tools=[], system="test")
    harness = AgentHarness(agent=agent, tool_executor=crashing_executor)

    events = list(harness.chat("go"))

    tool_ends = [e for e in events if isinstance(e, ToolCallEndEvent)]
    assert len(tool_ends) == 1
    assert tool_ends[0].ok is False

    # The agent sees a tool_result with ok=False
    msgs = agent.messages
    tool_result_msg = next(m for m in msgs if m.role == "tool")
    assert tool_result_msg.ok is False
    assert "boom in executor" in tool_result_msg.content


def test_harness_forwards_all_events() -> None:
    """Events unrelated to tool calls are forwarded to the caller too, not dropped."""
    provider = FakeProvider([
        AssistantMessage(text="hi", stop_reason="end_turn"),
    ])
    agent = Agent(provider=provider, tools=[], system="test")
    harness = AgentHarness(
        agent=agent,
        tool_executor=lambda n, a: ToolResult(output="", ok=True),
    )

    events = list(harness.chat("hello"))
    types = [e.type for e in events]

    assert "loading" in types
    assert "assistant_text" in types
    assert "agent_finish" in types


def test_harness_can_wrap_executor_with_confirmation() -> None:
    """The executor can be wrapped to add behavior without changing the Agent.

    Here the wrapper logs each call; a confirmation prompt would wrap it the same
    way. This is the main reason Harness and Agent are separate.
    """
    inner_executor = lambda n, a: ToolResult(output="did it", ok=True)

    call_log = []

    def logging_executor(name: str, args: dict) -> ToolResult:
        call_log.append((name, args))
        return inner_executor(name, args)

    provider = FakeProvider([
        AssistantMessage(
            tool_calls=(ToolCall(id="c1", name="foo", arguments={"a": 1}),),
            stop_reason="tool_use",
        ),
        AssistantMessage(text="ok", stop_reason="end_turn"),
    ])
    agent = Agent(provider=provider, tools=[], system="test")
    harness = AgentHarness(agent=agent, tool_executor=logging_executor)

    list(harness.chat("go"))

    assert call_log == [("foo", {"a": 1})]


class _OneToolCallProvider:
    """Model that always replies with one `read` tool call (id "c1")."""
    def generate(self, *, system, messages, tools) -> AssistantMessage:
        return AssistantMessage(
            tool_calls=(ToolCall(id="c1", name="read", arguments={"path": "x"}),),
            stop_reason="tool_use",
        )


def test_keyboard_interrupt_mid_tool_leaves_no_orphans(assert_no_orphaned_tool_calls) -> None:
    """Ctrl+C during the only tool call of a turn: the interrupt propagates and
    the unanswered call gets a "cancelled" result."""
    agent = Agent(provider=_OneToolCallProvider(), tools=[], system="")

    def _interrupting_executor(name: str, arguments: dict) -> ToolResult:
        raise KeyboardInterrupt

    harness = AgentHarness(agent=agent, tool_executor=_interrupting_executor)

    # Ctrl+C must still propagate — the harness repairs the transcript but does not
    # swallow the interrupt.
    with pytest.raises(KeyboardInterrupt):
        list(harness.chat("read the file"))

    # ...and the transcript remains consistent so the next turn is still valid.
    assert_no_orphaned_tool_calls(agent.messages)


def test_keyboard_interrupt_with_reused_call_id_leaves_no_orphans(assert_no_orphaned_tool_calls) -> None:
    """Ctrl+C in turn 2 on a call whose id was already answered in turn 1.

    Before the provider fix, ids were built from the part index and tool name, so
    the same id ("call_0_read") could appear in two assistant messages; session
    files written then still contain such ids, and /resume loads them.

    Turn 1: read -> result -> final text.  Turn 2: read again (same id) -> Ctrl+C.
    The turn-2 call must still get a "cancelled" result. A repair step that only
    checks whether the id was answered anywhere in the transcript finds the
    turn-1 result and leaves the turn-2 call unanswered (bug #1).
    """
    provider = FakeProvider([
        AssistantMessage(
            tool_calls=(ToolCall(id="call_0_read", name="read", arguments={"path": "x"}),),
            stop_reason="tool_use", 
        ),
        AssistantMessage(
            text="done",
            stop_reason="end_turn",
        ),
        AssistantMessage(
            tool_calls=(ToolCall(id="call_0_read", name="read", arguments={"path": "y"}),),
            stop_reason="tool_use",
        ),
    ])

    agent = Agent(provider=provider, tools=[], system="test")

    executor_calls = []
    def ok_executor(name: str, args: dict) -> ToolResult:
        executor_calls.append((name, args))
        return ToolResult(output=f"result of {name}", ok=True)

    def interrupting_executor(name: str, args: dict) -> ToolResult:
        raise KeyboardInterrupt
    
    harness_ok = AgentHarness(agent=agent, tool_executor=ok_executor)
    list(harness_ok.chat("read this file"))
    assert executor_calls == [("read", {"path": "x"})]

    harness_interrupt = AgentHarness(agent=agent, tool_executor=interrupting_executor)
    with pytest.raises(KeyboardInterrupt):
        list(harness_interrupt.chat("read this file"))

    assert_no_orphaned_tool_calls(agent.messages)
