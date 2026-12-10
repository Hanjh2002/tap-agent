"""Agent — orchestrates the loop between the Provider and tool execution.

v2 changes:
- Agent NO LONGER holds a ToolRegistry. It only knows list[BaseTool], which it
  passes to the Provider (to build function declarations). Tool execution is
  handed off to AgentHarness via the generator .send() protocol.
- chat() yields a ToolCallStartEvent, then receives a ToolResult via .send().
  This is control-flow inversion: the Agent requests, someone else executes.
- Adds an `on_message` callback to hook session persistence (whenever a new
  message appears, the session is written to JSONL). No-op if None.

The Agent only knows about:
- BaseProvider (interface)
- list[BaseTool] (to send to the provider)
- system prompt (str)
- transcript (list[Message])
- on_message callback (optional)

Agent DOESN'T know about:
- Gemini SDK or any other provider SDK
- How tools are executed (that's the Harness's work)
- Filesystem, subprocess
- input(), print()
- .env, config file
- Session storage (it only knows about the callback)
"""

from __future__ import annotations

from collections.abc import Callable, Generator

from tap.events import (
    AgentErrorEvent,
    AgentEvent,
    AgentFinishEvent,
    AssistantTextEvent,
    ThoughtEvent,
    LoadingEvent,
    ToolCallEndEvent,
    ToolCallStartEvent,
)
from tap.messages import (
    Message,
    AssistantMessage,
    ToolResultMessage,
    UserMessage,
)
from tap.providers.base import BaseProvider
from tap.tools.base import BaseTool, ToolResult


# Callback type: receives the Message that was just appended to the transcript
OnMessage = Callable[[Message], None]


class Agent:
    def __init__(
        self,
        *,
        provider: BaseProvider,
        tools: list[BaseTool],
        system: str,
        max_iterations: int = 10,
        on_message: OnMessage | None = None,
    ):
        self._provider = provider
        self._tools = tools
        self._system = system
        self._max_iter = max_iterations
        self._messages: list[Message] = []
        self._on_message: OnMessage = on_message or (lambda _m: None)

    @property
    def messages(self) -> tuple[Message, ...]:
        """Immutable snapshot of the transcript."""
        return tuple(self._messages)

    def reset(self) -> None:
        """Clear the transcript to start a new conversation."""
        self._messages = []

    def load_messages(self, messages: list[Message]) -> None:
        """Load a past session into the transcript. Used by /resume.

        Note: does NOT trigger on_message for reloaded messages — they
        are already in the file.
        """
        self._messages = list(messages)

    def set_on_message(self, callback: OnMessage | None) -> None:
        """Swap the callback — used when rotating sessions (one file per session)."""
        self._on_message = callback or (lambda _m: None)

    def cancel_pending_tool_calls(self) -> None:
        """Answer the unanswered tool calls of the last tool-call block with "cancelled".

        Used when a turn is interrupted (for example by Ctrl+C) after an assistant
        message with tool_calls was appended but before all its results arrived.
        An unanswered function call makes the next provider request fail (Gemini:
        INVALID_ARGUMENT), so the transcript is repaired here.

        Only the LAST assistant message with tool_calls is checked: in a normal
        turn every earlier block is complete before the next model call, so only
        the last one can be cut off. Results are paired with calls BY POSITION,
        not by id, because ids are not guaranteed unique: session files written
        before the provider fix reuse "call_<i>_<name>", and an id check would
        treat a reused id as answered (bug #1).

        If that block is incomplete but other messages follow it, nothing is done:
        appending at the end would put the results in the wrong place. Only a
        session file resumed by an older tap (before /resume repaired it, bug #7)
        and then continued can contain this.

        Idempotent: if nothing is missing, nothing is added, so it is safe to call
        this on every exit path of a turn.
        """
        # Find the last assistant message with tool_calls.
        j = None
        for i in range(len(self._messages)-1, -1, -1):
            m = self._messages[i]
            if isinstance(m, AssistantMessage) and m.tool_calls:
                j = i
                k = len(m.tool_calls)
                break

        if j is None:
            return

        # Count the results that already follow it (r of k).
        r = 0
        while (
            (j+1+r) < len(self._messages)
            and r < k
            and isinstance(self._messages[j+1+r], ToolResultMessage)
        ):
            r += 1

        # Incomplete block with other messages after it: leave it.
        if r < k and self._messages[j+1+r:]:
            return

        # Answer the missing calls, in order.
        for call in self._messages[j].tool_calls[r:]:
            cancelled = ToolResultMessage(
                tool_call_id=call.id,
                name=call.name,
                content="cancelled by user",
                ok=False,
            )
            self._messages.append(cancelled)
            self._on_message(cancelled)

    def chat(
        self, user_input: str
    ) -> Generator[AgentEvent, ToolResult | None, None]:
        """Take user input, run the loop, and yield events step by step.

        Protocol with the Harness:
        - Yield LoadingEvent / AssistantTextEvent / AgentFinishEvent /
          AgentErrorEvent / ToolCallEndEvent: the Harness just forwards them,
          gen.send(None).
        - Yield ToolCallStartEvent: the Harness MUST execute the tool and
          gen.send(ToolResult(...)). If it sends None → the Agent yields
          AgentErrorEvent and stops.

        Typical event sequence:
            LoadingEvent
            -> AssistantTextEvent (if the assistant has text)
            -> ToolCallStartEvent (waits for the Harness to send a ToolResult)
            -> ToolCallEndEvent
            -> (repeat)
            -> AgentFinishEvent (normal termination)
            OR AgentErrorEvent (error)

        Loop stops when:
        - Assistant stops calling tools (end_turn) -> AgentFinishEvent
        - Reached max_iterations -> AgentErrorEvent
        - Provider raises an exception -> AgentErrorEvent
        - stop_reason == "error" -> AgentErrorEvent
        - Harness fails to send a ToolResult back -> AgentErrorEvent
        """
        user_msg = UserMessage(content=user_input)
        self._messages.append(user_msg)
        self._on_message(user_msg)

        for _ in range(self._max_iter):
            yield LoadingEvent()

            try:
                assistant = self._provider.generate(
                    system=self._system,
                    messages=self._messages,
                    tools=self._tools,
                )
            except Exception as e:
                yield AgentErrorEvent(
                    message=f"Provider error: {type(e).__name__}: {e}"
                )
                return

            self._messages.append(assistant)
            self._on_message(assistant)

            # Reasoning (if any) is shown BEFORE the answer/action.
            if assistant.thinking:
                yield ThoughtEvent(text=assistant.thinking)

            if assistant.text:
                yield AssistantTextEvent(text=assistant.text)

            if assistant.stop_reason == "error":
                yield AgentErrorEvent(
                    message=assistant.text or "Provider returned error"
                )
                return

            if not assistant.tool_calls:
                yield AgentFinishEvent()
                return

            for call in assistant.tool_calls:
                # Yield ToolCallStart, wait for the Harness to send a ToolResult back
                result = yield ToolCallStartEvent(
                    tool_name=call.name,
                    arguments=call.arguments,
                )

                if result is None:
                    # Harness violated the protocol — a bug or a bad test setup
                    yield AgentErrorEvent(
                        message=(
                            f"Harness did not return a ToolResult for "
                            f"tool call '{call.name}'. Protocol violation."
                        )
                    )
                    return

                tool_result_msg = ToolResultMessage(
                    tool_call_id=call.id,
                    name=call.name,
                    content=result.output,
                    ok=result.ok,
                )
                self._messages.append(tool_result_msg)
                self._on_message(tool_result_msg)

                yield ToolCallEndEvent(tool_name=call.name, ok=result.ok)

        yield AgentErrorEvent(
            message=f"Reached max_iterations={self._max_iter}, stopping the loop"
        )
