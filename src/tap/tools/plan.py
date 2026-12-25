"""Plan tool — lets the agent break a multi-step task into a checklist itself.

Design (like other agents' TodoWrite):
- On every call, the model resends the ENTIRE step list with the current statuses.
  There's no separate "add a step" / "mark step 3 done" — the model rewrites the whole list.
  This makes re-planning natural: to change the plan, send a new list, done.
- `PlanState` is the source of truth shared between the tool and the CLI: the tool writes to it,
  the CLI reads from it to render. Just as other tools take `project_root` —
  here PlanTool takes `PlanState`.
- The tool does NOT touch the filesystem and runs NOTHING dangerous → always safe,
  no need to go through the permission layer.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from tap.messages import Message, AssistantMessage, ToolResultMessage, ToolCall
from tap.tools.base import BaseTool, ToolResult

Status = Literal["pending", "in_progress", "done"]

_GLYPH: dict[str, str] = {
    "pending": "☐",
    "in_progress": "▶",
    "done": "✓",
}


class PlanStep(BaseModel):
    content: str = Field(..., description="The step's content, concise (one line).")
    status: Status = Field(
        default="pending",
        description="Step status: pending | in_progress | done.",
    )


class UpdatePlanArgs(BaseModel):
    steps: list[PlanStep] = Field(
        ...,
        description=(
            "The ENTIRE step list with current statuses. Resend the whole list on every "
            "update (including unchanged steps). There should be at most one "
            "'in_progress' step at a time."
        ),
    )


class PlanState:
    """Current plan — a single instance shared between PlanTool and the CLI."""

    def __init__(self) -> None:
        self.steps: list[PlanStep] = []

    def set_steps(self, steps: list[PlanStep]) -> None:
        self.steps = list(steps)

    def clear(self) -> None:
        """Empty the plan in place.

        PlanTool and the CLI hold this same object, so it must be changed, not
        replaced: `plan_state = PlanState()` in the CLI would only move the CLI's
        name to a new object, and the tool would keep writing to the old one.
        """
        self.steps = []

    def render(self) -> str:
        """Render the checklist for the user to see in the CLI."""
        if not self.steps:
            return "(empty plan)"
        lines = ["📋 Plan:"]
        for i, step in enumerate(self.steps, start=1):
            glyph = _GLYPH.get(step.status, "☐")
            lines.append(f"  {glyph} {i}. {step.content}")
        return "\n".join(lines)


class PlanTool(BaseTool):
    name = "update_plan"
    description = (
        "Write or update a checklist-style work plan for a multi-step task. "
        "Call it as soon as you start a complex task to break it into small steps, "
        "then call it again to mark progress (in_progress/done) as you go. "
        "Every call must RESEND the entire step list with updated statuses. "
        "Don't use it for simple one-step tasks."
    )
    args_model = UpdatePlanArgs

    def __init__(self, state: PlanState):
        self._state = state

    def _run(self, args: UpdatePlanArgs) -> ToolResult:
        self._state.set_steps(args.steps)
        # Return the rendered checklist to the model so it can confirm the current state.
        return ToolResult(output=self._state.render(), ok=True)


def plan_steps_from_messages(messages: Sequence[Message]) -> list[PlanStep]:
    """Rebuild the plan from a transcript: the steps PlanState held at its end.

    PlanState lives only in memory and is not saved with the session, so /resume
    rebuilds it from the loaded messages. PlanState changes only when update_plan
    succeeds, and each success replaces the whole list, so the plan is the steps
    of the last successful update_plan call, or empty if there is none.

    A call counts only if its result exists and has ok=True. Results are found by
    position, not by id: the results of an assistant message with k calls are the
    k messages right after it, in call order, and older session files reuse ids.
    Arguments that no longer validate are skipped, so a session file written
    under an older schema cannot make /resume fail.
    """
    # Successful update_plan calls, in transcript order.
    calls: list[ToolCall] = []

    for i, msg in enumerate(messages):
        if isinstance(msg, AssistantMessage) and msg.tool_calls:
            # Number the calls over the whole tuple, before filtering by name:
            # a call to another tool still takes its place among the results.
            for k, tc in enumerate(msg.tool_calls):
                # The result of call k is k messages after the first result.
                j = i + 1 + k
                if tc.name != "update_plan":
                    continue
                if j >= len(messages):
                    break
                result = messages[j]
                # Not a result (for example a user turn): the session file was
                # cut off before this call ran and was continued later.
                if not isinstance(result, ToolResultMessage):
                    continue
                if not result.ok:
                    continue

                calls.append(tc)

    # Validate with the same model the tool uses, so exactly the arguments the
    # tool accepted count. Each success replaces the plan, as set_steps does.
    current_steps: list[PlanStep] = []
    for call in calls:
        try:
            parsed = UpdatePlanArgs.model_validate(call.arguments)
            current_steps = parsed.steps
        except ValidationError:
            continue

    return current_steps
