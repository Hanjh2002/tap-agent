"""Tests for Agent, using fake providers and tools (no API key, no network).

Agent.chat() is a generator that follows the .send() protocol. Most tests drive it
through AgentHarness (the natural path).

Sections:
- chat loop: text replies, tool calls, unknown tools, max_iterations, provider errors;
- provider errors and the transcript: an error is reported but never added, and a
  turn whose first model call fails leaves no trace in memory or in the file;
- transcript management: reset, load_messages, the on_message callback;
- cancel_pending_tool_calls: repairing the transcript after an interrupted turn.
"""

from __future__ import annotations

from collections.abc import Callable
import pytest
from pydantic import BaseModel

from tap.agent import Agent
from tap.events import (
    AgentErrorEvent,
    AssistantTextEvent,
    ToolCallEndEvent,
    ToolCallStartEvent,
)
from tap.harness import AgentHarness
from tap.messages import (
    AssistantMessage,
    Message,
    ToolCall,
    ToolResultMessage,
    UserMessage,
)
from tap.tools.base import BaseTool, ToolResult
from tap.tools.registry import ToolRegistry

from .test_transcript_oracle import A, T, U


# ---------- Fakes ----------

class FakeProvider:
    """A fake provider that returns scripted responses in order.

    Call n gets the n-th item of the script, whichever chat() turn makes it. An
    Exception in the script is raised instead of returned, to fake a failed call.
    """

    def __init__(self, scripted_responses: list[AssistantMessage | Exception]):
        self._responses: list[AssistantMessage | Exception] = list(scripted_responses)
        self.call_count = 0
        self.received_messages: list[list[Message]] = []

    def generate(self, *, system, messages, tools) -> AssistantMessage:
        self.call_count += 1
        self.received_messages.append(list(messages))
        if not self._responses:
            raise RuntimeError("FakeProvider ran out of scripted responses")

        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _StubProvider:
    """The agent keeps a provider, but these tests do not call generate()."""

    def generate(self, *, system, messages, tools):  # pragma: no cover
        raise AssertionError("generate should not be called in this test")


class EchoArgs(BaseModel):
    text: str


class EchoTool(BaseTool):
    name = "echo"
    description = "Echo input"
    args_model = EchoArgs

    def _run(self, args: EchoArgs) -> ToolResult:
        return ToolResult(output=f"ECHO: {args.text}")


# ---------- Helpers ----------

def _make_agent() -> Agent:
    """Agent whose provider must never be called (for transcript-only tests)."""
    return Agent(provider=_StubProvider(), tools=[], system="")


def _make_agent_harness(
    responses: list[AssistantMessage],
    tools: list[BaseTool] | None = None,
    on_message: Callable[[Message], None] | None = None,
) -> tuple[Agent, AgentHarness, FakeProvider]:
    provider = FakeProvider(responses)
    tools = tools or []
    registry = ToolRegistry(tools)
    agent = Agent(
        provider=provider,
        tools=tools,
        system="test",
        max_iterations=10,
        on_message=on_message
    )
    harness = AgentHarness(agent=agent, tool_executor=registry.execute)
    return agent, harness, provider


def _run(harness: AgentHarness, user_input: str):
    events = list(harness.chat(user_input))
    text_events = [e for e in events if isinstance(e, AssistantTextEvent)]
    final_text = text_events[-1].text if text_events else ""
    return events, final_text


# ---------- Chat loop ----------

def test_agent_yields_text_when_no_tool_call() -> None:
    agent, harness, provider = _make_agent_harness([
        AssistantMessage(text="Hello!", stop_reason="end_turn"),
    ])

    events, final_text = _run(harness, "hi")

    assert final_text == "Hello!"
    assert provider.call_count == 1
    types = [e.type for e in events]
    assert types == ["loading", "assistant_text", "agent_finish"]


def test_agent_executes_tool_and_continues() -> None:
    agent, harness, provider = _make_agent_harness(
        responses=[
            AssistantMessage(
                text="Let me echo that.",
                tool_calls=(ToolCall(id="c1", name="echo", arguments={"text": "hi"}),),
                stop_reason="tool_use",
            ),
            AssistantMessage(text="Done!", stop_reason="end_turn"),
        ],
        tools=[EchoTool()],
    )

    events, final_text = _run(harness, "echo hi please")

    assert final_text == "Done!"
    assert provider.call_count == 2

    tool_starts = [e for e in events if isinstance(e, ToolCallStartEvent)]
    tool_ends = [e for e in events if isinstance(e, ToolCallEndEvent)]
    assert len(tool_starts) == 1
    assert tool_starts[0].tool_name == "echo"
    assert tool_starts[0].arguments == {"text": "hi"}
    assert len(tool_ends) == 1
    assert tool_ends[0].ok is True

    messages = agent.messages
    assert len(messages) == 4  # user, assistant, tool_result, assistant
    assert messages[0].content == "echo hi please"
    assert messages[1].tool_calls[0].name == "echo"
    assert "ECHO: hi" in messages[2].content
    assert messages[3].text == "Done!"


def test_agent_yields_intermediate_text_before_tool_call() -> None:
    _, harness, _ = _make_agent_harness(
        responses=[
            AssistantMessage(
                text="Let me check...",
                tool_calls=(ToolCall(id="c1", name="echo", arguments={"text": "x"}),),
                stop_reason="tool_use",
            ),
            AssistantMessage(text="Result: x", stop_reason="end_turn"),
        ],
        tools=[EchoTool()],
    )

    events = list(harness.chat("go"))
    types = [e.type for e in events]

    assert types == [
        "loading",
        "assistant_text",
        "tool_call_start",
        "tool_call_end",
        "loading",
        "assistant_text",
        "agent_finish",
    ]


def test_agent_handles_unknown_tool_gracefully() -> None:
    """The model calls a tool that does not exist -> ok=False -> the model handles it."""
    agent, harness, provider = _make_agent_harness(
        responses=[
            AssistantMessage(
                text="",
                tool_calls=(ToolCall(id="c1", name="ghost", arguments={}),),
                stop_reason="tool_use",
            ),
            AssistantMessage(text="Tool not found, sorry.", stop_reason="end_turn"),
        ],
        tools=[EchoTool()],
    )

    events, final_text = _run(harness, "use ghost tool")

    assert final_text == "Tool not found, sorry."

    tool_ends = [e for e in events if isinstance(e, ToolCallEndEvent)]
    assert len(tool_ends) == 1
    assert tool_ends[0].ok is False

    last_call_messages = provider.received_messages[-1]
    tool_results = [m for m in last_call_messages if getattr(m, "role", None) == "tool"]
    assert len(tool_results) == 1
    assert tool_results[0].ok is False


def test_agent_stops_at_max_iterations() -> None:
    infinite_calls = [
        AssistantMessage(
            tool_calls=(ToolCall(id=f"c{i}", name="echo", arguments={"text": "x"}),),
            stop_reason="tool_use",
        )
        for i in range(100)
    ]
    _, harness, provider = _make_agent_harness(infinite_calls, tools=[EchoTool()])

    events = list(harness.chat("go"))

    assert provider.call_count == 10
    error_events = [e for e in events if isinstance(e, AgentErrorEvent)]
    assert len(error_events) == 1
    assert "max_iterations" in error_events[0].message


def test_agent_provider_exception_yields_error_event() -> None:
    class BrokenProvider:
        def generate(self, **kwargs):
            raise RuntimeError("network down")

    agent = Agent(provider=BrokenProvider(), tools=[], system="test")
    harness = AgentHarness(agent=agent, tool_executor=ToolRegistry([]).execute)

    events = list(harness.chat("hi"))
    error_events = [e for e in events if isinstance(e, AgentErrorEvent)]
    assert len(error_events) == 1
    assert "network down" in error_events[0].message
    assert "Provider error" in error_events[0].message


# ---------- Provider errors and the transcript ----------
ERROR_DESC = "[fake provider error]"

# The two ways a model call can fail: the provider raises, or it returns an
# error message. Tests parametrized over FAILURES must hold for both.
FAILURES = [
    pytest.param(RuntimeError("provider down"), id="exception"),
    pytest.param(AssistantMessage(stop_reason="error", error=ERROR_DESC), id="error_response"),
]


def test_agent_error_response_not_sent_to_provider_next_turn() -> None:
    agent, harness, provider = _make_agent_harness(
        responses=[
            AssistantMessage(stop_reason="error", error=ERROR_DESC),
            AssistantMessage(text="ok"),
        ],
    )

    _run(harness, "q1")
    _run(harness, "q2")

    assert provider.call_count == 2
    seen_in_turn_2 = provider.received_messages[1]
    assert not any(
        isinstance(m, AssistantMessage) and m.stop_reason == "error"
        for m in seen_in_turn_2
    )


@pytest.mark.parametrize("failure", FAILURES)
def test_agent_transcript_matches_on_message_log_after_provider_error(failure) -> None:
    captured: list[Message] = []
    agent, harness, provider = _make_agent_harness(
        [failure, AssistantMessage(text="ok")],
        on_message=captured.append,
    )

    _run(harness, "q1")
    assert list(agent.messages) == captured

    _run(harness, "q2")
    assert list(agent.messages) == captured
    assert provider.call_count == 2


@pytest.mark.parametrize("failure", FAILURES)
def test_agent_error_after_tool_call_keeps_tool_results(failure, assert_no_orphaned_tool_calls) -> None:
    captured: list[Message] = []
    tool_call = AssistantMessage(
        tool_calls=(ToolCall(id="c1", name="echo", arguments={"text": "hi"}),),
        stop_reason="tool_use",
    )

    agent, harness, provider = _make_agent_harness(
        responses=[tool_call, failure],
        tools=[EchoTool()],
        on_message=captured.append,
    )

    _run(harness, "echo hi")

    assert provider.call_count == 2
    assert list(agent.messages) == captured
    assert [type(m) for m in agent.messages] == [UserMessage, AssistantMessage, ToolResultMessage]
    assert_no_orphaned_tool_calls(agent.messages)


@pytest.mark.parametrize("failure", FAILURES)
def test_agent_failed_first_call_adds_nothing_to_transcript(failure) -> None:
    captured: list[Message] = []
    agent, harness, provider = _make_agent_harness(
        responses=[failure, AssistantMessage(text="ok")],
        on_message=captured.append,
    )

    _run(harness, "q1")
    assert list(agent.messages) == []
    assert captured == []

    _run(harness, "q2")
    assert provider.received_messages[1] == [UserMessage(content="q2")]
    assert list(agent.messages) == [UserMessage(content="q2"), AssistantMessage(text="ok")]


def test_agent_error_response_reports_error_once_not_as_text() -> None:
    agent, harness, provider = _make_agent_harness(
        responses=[AssistantMessage(stop_reason="error", error=ERROR_DESC),]
    )

    events, _ = _run(harness, "q1")

    assert [e.type for e in events] == ["loading", "agent_error"]
    errors = [e for e in events if isinstance(e, AgentErrorEvent)]
    assert len(errors) == 1
    assert errors[0].message == ERROR_DESC


def test_agent_error_response_with_partial_text_shows_text_then_error() -> None:
    agent, harness, provider = _make_agent_harness(
        responses=[AssistantMessage(text="partial answer", stop_reason="error", error=ERROR_DESC),]
    )

    events, final_text = _run(harness, "q1")

    assert [e.type for e in events] == ["loading", "assistant_text", "agent_error"]
    assert final_text == "partial answer"
    errors = [e for e in events if isinstance(e, AgentErrorEvent)]
    assert len(errors) == 1
    assert errors[0].message == ERROR_DESC
    assert list(agent.messages) == []


def test_agent_error_response_tool_calls_are_not_executed() -> None:
    agent, harness, provider = _make_agent_harness(
        responses=[AssistantMessage(stop_reason="error",
                                    error=ERROR_DESC,
                                    tool_calls=(ToolCall(id="c1", name="echo", arguments={"text": "x"}),),
        )],
        tools=[EchoTool()],
    )

    events, _ = _run(harness, "q1")

    assert not any(isinstance(e, ToolCallStartEvent) for e in events)
    assert provider.call_count == 1


# ---------- Transcript management: reset, load_messages, on_message ----------

def test_agent_reset_clears_transcript() -> None:
    agent, harness, _ = _make_agent_harness([
        AssistantMessage(text="hi", stop_reason="end_turn"),
    ])
    list(harness.chat("first"))
    assert len(agent.messages) == 2

    agent.reset()
    assert len(agent.messages) == 0


def test_agent_on_message_callback_fires_for_each_message() -> None:
    """on_message is called for the user message, each assistant message and each tool result."""
    captured: list[Message] = []

    provider = FakeProvider([
        AssistantMessage(
            text="",
            tool_calls=(ToolCall(id="c1", name="echo", arguments={"text": "hi"}),),
            stop_reason="tool_use",
        ),
        AssistantMessage(text="Done", stop_reason="end_turn"),
    ])
    tools = [EchoTool()]
    registry = ToolRegistry(tools)

    agent = Agent(
        provider=provider,
        tools=tools,
        system="test",
        on_message=captured.append,
    )
    harness = AgentHarness(agent=agent, tool_executor=registry.execute)

    list(harness.chat("go"))

    # 1 user + 2 assistant + 1 tool_result = 4
    assert len(captured) == 4
    assert captured[0].role == "user"
    assert captured[1].role == "assistant"
    assert captured[2].role == "tool"
    assert captured[3].role == "assistant"


def test_agent_load_messages_does_not_trigger_callback() -> None:
    """load_messages() must not fire on_message: the messages are already in the file."""
    captured: list[Message] = []

    provider = FakeProvider([])
    agent = Agent(
        provider=provider,
        tools=[],
        system="test",
        on_message=captured.append,
    )

    agent.load_messages([UserMessage(content="old message")])

    assert captured == []
    assert len(agent.messages) == 1


# ---------- cancel_pending_tool_calls ----------
#
# Spec: when this runs, only the LAST assistant message with tool_calls can be
# incomplete (every earlier block was completed before the next model call), so
# the repair looks only at that block and pairs results with calls BY POSITION.
# Ids are not guaranteed unique (session files written before the provider fix
# reuse "call_<i>_<name>"), so an id-based check misses an orphan whose id was
# answered earlier (bug #1).

def test_cancel_pending_fills_orphaned_tool_calls(assert_no_orphaned_tool_calls) -> None:
    agent = _make_agent()
    agent.load_messages([
        UserMessage(content="do two things"),
        AssistantMessage(
            tool_calls=(
                ToolCall(id="c1", name="read", arguments={}),
                ToolCall(id="c2", name="bash", arguments={}),
            ),
            stop_reason="tool_use",
        ),
        ToolResultMessage(tool_call_id="c1", name="read", content="ok"),
        # c2 has no result yet -> orphaned call (simulating Ctrl+C mid-turn)
    ])

    agent.cancel_pending_tool_calls()

    assert_no_orphaned_tool_calls(agent.messages)
    c2_result = next(
        m for m in agent.messages
        if isinstance(m, ToolResultMessage) and m.tool_call_id == "c2"
    )
    assert c2_result.ok is False
    assert c2_result.content == "cancelled by user"


def test_cancel_pending_is_noop_when_nothing_orphaned(assert_no_orphaned_tool_calls) -> None:
    agent = _make_agent()
    agent.load_messages([
        UserMessage(content="one thing"),
        AssistantMessage(
            tool_calls=(ToolCall(id="c1", name="read", arguments={}),),
            stop_reason="tool_use",
        ),
        ToolResultMessage(tool_call_id="c1", name="read", content="ok"),
    ])
    before = len(agent.messages)

    agent.cancel_pending_tool_calls()

    assert len(agent.messages) == before  # nothing appended
    assert_no_orphaned_tool_calls(agent.messages)


@pytest.mark.parametrize("messages, expected_ids", [
    pytest.param([U(), A("c1")], ["c1"], id="single_call_unanswered"),
    pytest.param([U(), A("c1", "c2"), T("c1")], ["c2"], id="second_of_two_missing"),
    pytest.param([U(), A("c1"), T("c1"), A(), U(), A("c1")], ["c1"], id="id_reused_across_turns"),
    pytest.param([U(), A("c1", "c1"), T("c1")], ["c1"], id="id_reused_within_block"),
    pytest.param([U(), A("c1"), T("c1"), A()], [], id="last_block_complete_then_text"),
    pytest.param([], [], id="empty_transcript"),
    pytest.param([U(), A()], [], id="no_tool_calls"),
    pytest.param([U(), A("c1", "c2")], ["c1", "c2"], id="both_calls_unanswered_in_order"),
])
def test_cancel_pending_appends_only_missing_results(
    messages, expected_ids, assert_no_orphaned_tool_calls
) -> None:
    agent = _make_agent()
    agent.load_messages(messages)
    before = len(agent.messages)

    agent.cancel_pending_tool_calls()

    added = agent.messages[before:]
    assert [m.tool_call_id for m in added] == expected_ids
    for m in added:
        assert isinstance(m, ToolResultMessage)
        assert m.ok is False
        assert m.content == "cancelled by user"
    assert_no_orphaned_tool_calls(agent.messages)


def test_cancel_pending_is_idempotent() -> None:
    """A second call adds nothing.

    The Harness calls this in `finally` on every turn, including turns with
    nothing to repair. The first assert rules out a function that does nothing.
    """
    agent = _make_agent()
    agent.load_messages([U(), A("c1", "c2")])
    before = len(agent.messages)

    agent.cancel_pending_tool_calls()
    after_first = len(agent.messages)

    assert after_first == before + 2

    agent.cancel_pending_tool_calls()
    after_second = len(agent.messages)

    assert after_second == after_first


def test_cancel_pending_reports_each_result_via_on_message() -> None:
    """Each cancelled result goes through on_message, in order.

    on_message writes the session file. A result that skips it is repaired in
    memory but not on disk, so a later /resume would load the orphan (bug #7).
    load_messages() does not fire on_message, so `log` holds only the repair.
    """
    log: list[Message] = []
    agent = Agent(
        provider=_StubProvider(),
        tools=[],
        system="",
        on_message=log.append
    )

    agent.load_messages([U(), A("c1", "c2")])
    before = len(agent.messages)

    agent.cancel_pending_tool_calls()

    assert [m.tool_call_id for m in log] == ["c1", "c2"]
    assert list(agent.messages[before:]) == log
    assert all(isinstance(m, ToolResultMessage) for m in log)


def test_cancel_pending_leaves_non_tail_gap_untouched() -> None:
    """An incomplete block that is not at the end of the transcript is left as is.

    Design choice: a normal turn never produces this, and /resume now repairs a
    file cut off mid-turn before anything is appended (bug #7). Only a session
    file resumed by an older tap and then continued can contain it. Appending a
    result at the end would put it in the wrong position, so it is left as is.
    The transcript is still invalid afterwards, so the oracle is not called.
    """
    agent = _make_agent()
    agent.load_messages([U(), A("c1"), U()])
    before = len(agent.messages)

    agent.cancel_pending_tool_calls()
    after = len(agent.messages)

    assert after == before
    assert list(agent.messages) == [U(), A("c1"), U()]
