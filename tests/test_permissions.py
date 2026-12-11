"""Tests for the permission layer in front of the bash tool (tap.permissions).

Design (PR 3, part B): blocklist + allowlist + ask.
- A command the blocklist matches is blocked, without asking.
- A command on the allowlist runs without asking.
- Anything else asks the user first.

Sections:
- `classify` tables: `classify` is a pure `str -> "block" | "allow" | "ask"`
  function, so every case calls it directly and nothing is executed. The
  tables check every direction: AUTO_RUN catches safe commands that would be
  asked about for nothing, MUST_ASK catches commands that would slip through
  without asking, and the block tables catch dangerous commands. A trivial
  `return "ask"` satisfies MUST_ASK alone, which is why all tables are needed.
- Wrapper with a fake `ask` and a fake `inner` executor: `asked` records every
  command the user was asked about, `ran` every call that reached the tool.
  No Agent is involved.
- Wrapper inside a real Harness + Agent (scripted provider): Ctrl+C at the
  prompt keeps the PR 1 invariant (k tool calls -> k results), and a declined
  command reaches the model as a failed result.
- `ask_in_terminal`: the real prompt used by the REPL. It has to call `input()`
  itself, so these tests replace `builtins.input` with monkeypatch.
"""

from __future__ import annotations

import pytest

from tap.permissions import classify, make_permission_executor, ask_in_terminal
from tap.harness import AgentHarness
from tap.agent import Agent
from tap.messages import AssistantMessage, ToolCall
from tap.tools.base import ToolResult
from .test_harness import FakeProvider
from .test_bash_tool import MUST_BLOCK


# ---------- classify: tables ----------

# Read-only commands: run without asking.
AUTO_RUN = ["ls", "ls -la src", "dir", "pwd", "git status", "git diff", "git log --oneline -5"]


@pytest.mark.parametrize("cmd", AUTO_RUN)
def test_classify_auto_runs(cmd: str) -> None:
    """Allowlisted commands are not asked about (no needless prompts)."""
    assert classify(cmd) == "allow"


# Every case is a counterexample to a too-loose allowlist rule.
MUST_ASK = [
    # Empty command: when unsure, ask.
    "",
    # Not on the allowlist.
    "python script.py", "pip install x", "git push",
    # Starts with an allowlisted command but chains another one after it.
    "ls && python x.py",
    # Redirection: `ls` itself is harmless, but `>` overwrites main.py.
    "ls > main.py",
    # Pipe: the output is fed to another command.
    "ls | python",
    # Command substitution: the inner command runs first.
    "echo $(whoami)", "echo `whoami`",
    # A newline separates two commands, like `;`.
    "ls\npython x.py",
    # Prefix trap: `lsof` is a different command that only starts with "ls".
    "lsof",
    # A "read-only" command with a flag that writes a file.
    "git diff --output=x.py",
]


@pytest.mark.parametrize("cmd", MUST_ASK)
def test_classify_asks(cmd: str) -> None:
    """Commands outside the allowlist are asked about (none slips through)."""
    assert classify(cmd) == "ask"


# The blocklist wins even when the command starts with an allowlisted one.
MUST_BLOCK_HERE = ["ls && rm -rf x", "git status; git reset --hard"]


@pytest.mark.parametrize("cmd", MUST_BLOCK_HERE)
def test_classify_blocks(cmd: str) -> None:
    """A blocked segment after an allowlisted one still blocks the whole command."""
    assert classify(cmd) == "block"


@pytest.mark.parametrize("cmd", MUST_BLOCK)
def test_classify_blocks_everything_bash_blocks(cmd: str) -> None:
    """Invariant: `_is_dangerous(c)` implies `classify(c) == "block"`.

    Reuses the MUST_BLOCK table of test_bash_tool.py, xfail marks included.
    """
    assert classify(cmd) == "block"


# ---------- wrapper: fake ask + fake inner executor ----------


def _make_executor(answer: bool = True):
    """Return (execute, asked, ran): the wrapper plus the two logs to assert on.

    `answer` is what the fake user replies when asked. `asked` and `ran` are the
    same list objects the fakes append to, so the test sees every append.
    """
    asked: list[str] = []
    ran: list[tuple[str, dict]] = []

    def fake_ask(command: str) -> bool:
        asked.append(command)
        return answer

    def fake_inner(name: str, args: dict) -> ToolResult:
        ran.append((name, args))
        return ToolResult(output="ran", ok=True)

    return make_permission_executor(fake_inner, fake_ask), asked, ran


def test_executor_runs_allowlisted_without_asking() -> None:
    """An allowlisted command runs without asking."""
    # answer=False on purpose: if the wrapper asked by mistake, the command
    # would be declined, so both `asked` and `ran` would expose the bug.
    execute, asked, ran = _make_executor(answer=False)
    result = execute("bash", {"command": "git status"})

    assert asked == []
    assert ran == [("bash", {"command": "git status"})]
    assert result.ok is True


def test_executor_asks_then_runs_when_user_says_yes() -> None:
    """An unknown command is asked about, then runs when the user says yes."""
    execute, asked, ran = _make_executor()
    result = execute("bash", {"command": "python x.py"})

    assert asked == ["python x.py"]
    assert ran == [("bash", {"command": "python x.py"})]
    assert result.ok is True


def test_executor_does_not_run_when_user_says_no() -> None:
    """A declined command does not run, and the model is told why."""
    execute, asked, ran = _make_executor(answer=False)
    result = execute("bash", {"command": "python x.py"})

    # The user was asked (a wrapper that refuses without asking fails here).
    assert asked == ["python x.py"]
    assert ran == []
    assert result.ok is False
    assert "not approved" in result.output


def test_executor_does_not_ask_for_blocked_command() -> None:
    """A blocked command is refused by the wrapper itself, without asking.

    `fake_inner` never blocks, so `ok is False` together with `ran == []` shows
    the wrapper stopped the command before it reached the tool. BashTool still
    has its own blocklist check as a second layer.
    """
    execute, asked, ran = _make_executor()
    result = execute("bash", {"command": "rm -rf x"})

    assert asked == []
    assert ran == []
    assert result.ok is False


def test_executor_asks_with_full_command() -> None:
    """The user is asked about the whole command, not a shortened one.

    The CLI shortens arguments to 50 characters (_format_args); approving a
    shortened command could hide the part that does the damage.
    """
    execute, asked, ran = _make_executor()
    cmd = "python " + "a" * 60 + ".py"  # longer than 50 characters
    execute("bash", {"command": cmd})

    assert asked == [cmd]


def test_executor_passes_other_tools_through() -> None:
    """Only bash needs permission (B4): other tools go to `inner` unchanged."""
    execute, asked, ran = _make_executor()
    execute("read", {"path": "x"})

    assert asked == []
    assert ran == [("read", {"path": "x"})]


def test_executor_lets_ctrl_c_propagate() -> None:
    """Ctrl+C at the prompt is not caught by the wrapper, and nothing runs."""
    asked = []
    ran = []

    # Not _make_executor: this fake user presses Ctrl+C instead of answering.
    def fake_ask(command: str) -> bool:
        asked.append(command)
        raise KeyboardInterrupt

    def fake_inner(name: str, args: dict) -> ToolResult:
        ran.append((name, args))
        return ToolResult(output="ran", ok=True)

    execute = make_permission_executor(fake_inner, fake_ask)
    with pytest.raises(KeyboardInterrupt):
        execute("bash", {"command": "python x.py"})

    assert ran == []
    # The interrupt came from the prompt, not from somewhere earlier.
    assert asked == ["python x.py"]


# ---------- wrapper inside a real Harness + Agent ----------


def test_ctrl_c_at_prompt_leaves_no_orphans(assert_no_orphaned_tool_calls):
    """Ctrl+C at the prompt keeps the PR 1 invariant: k tool calls -> k results.

    Path: harness.chat -> model asks for bash -> Harness calls the wrapper ->
    fake_ask raises KeyboardInterrupt -> the Harness `finally` repairs the
    transcript -> the interrupt reaches the test.
    """
    # The model's only reply: run `python x.py`. Ctrl+C ends the turn before
    # the model is called again.
    provider = FakeProvider([
        AssistantMessage(
            tool_calls=(ToolCall(id="c1", name="bash", arguments={"command": "python x.py"}),),
            stop_reason="tool_use",
        ),
    ])
    agent = Agent(provider=provider, tools=[], system="")

    asked = []

    def fake_ask(command: str) -> bool:
        asked.append(command)
        raise KeyboardInterrupt

    def fake_inner(name: str, args: dict) -> ToolResult:
        return ToolResult(output="ran", ok=True)

    execute = make_permission_executor(fake_inner, fake_ask)
    harness = AgentHarness(agent=agent, tool_executor=execute)

    with pytest.raises(KeyboardInterrupt):
        list(harness.chat("run the script"))

    # Guards against a vacuous pass: without it, an Agent that never ran would
    # leave an empty transcript, which the oracle accepts.
    assert asked == ["python x.py"]
    assert_no_orphaned_tool_calls(agent.messages)


def test_declined_command_reaches_model_as_failed_result():
    """A declined command reaches the model as a failed result, and the turn ends normally."""
    # Reply 1: run `python x.py`. Reply 2: final text after reading the refusal.
    provider = FakeProvider([
        AssistantMessage(
            tool_calls=(ToolCall(id="c1", name="bash", arguments={"command": "python x.py"}),),
            stop_reason="tool_use",
        ),
        AssistantMessage(text="ok", stop_reason="end_turn"),
    ])
    agent = Agent(provider=provider, tools=[], system="")

    asked = []

    def fake_ask(command: str) -> bool:
        asked.append(command)
        return False

    def fake_inner(name: str, args: dict) -> ToolResult:
        return ToolResult(output="ran", ok=True)

    execute = make_permission_executor(fake_inner, fake_ask)
    harness = AgentHarness(agent=agent, tool_executor=execute)

    events = list(harness.chat("run the script"))

    assert asked == ["python x.py"]
    tool_result_msg = next(m for m in agent.messages if m.role == "tool")
    assert tool_result_msg.ok is False
    assert "not approved" in tool_result_msg.content
    assert "agent_finish" in [e.type for e in events]


# ---------- ask_in_terminal: real prompt, input() replaced by monkeypatch ----------


@pytest.mark.parametrize("answer", ["y", "Y", "yes", " y "])
def test_ask_in_terminal_yes(monkeypatch, answer: str) -> None:
    """y / yes, in any case and with surrounding spaces, means yes."""
    monkeypatch.setattr("builtins.input", lambda prompt: answer)

    assert ask_in_terminal("python x.py") is True


@pytest.mark.parametrize("answer", ["", "n", "N", "no", "ok"])
def test_ask_in_terminal_defaults_to_no(monkeypatch, answer: str) -> None:
    """Anything else means no, including a bare Enter (the N in [y/N])."""
    monkeypatch.setattr("builtins.input", lambda prompt: answer)

    assert ask_in_terminal("python x.py") is False


def test_ask_in_terminal_eof_means_no(monkeypatch) -> None:
    """EOF at the prompt (Ctrl+Z / Ctrl+D) means no instead of crashing."""
    # A lambda cannot hold a `raise` statement, so a def is needed.
    def eof_input(prompt):
        raise EOFError

    monkeypatch.setattr("builtins.input", eof_input)

    assert ask_in_terminal("python x.py") is False


def test_ask_in_terminal_lets_ctrl_c_propagate(monkeypatch) -> None:
    """Ctrl+C at the prompt is not caught, so the REPL can cancel the turn."""
    def ctrl_c_input(prompt):
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", ctrl_c_input)

    with pytest.raises(KeyboardInterrupt):
        ask_in_terminal("python x.py")


def test_ask_in_terminal_shows_full_command(monkeypatch, capsys) -> None:
    """The whole command is printed before the question.

    The fake input() prints nothing, so the command must be printed with its
    own print(), not only passed as the input() prompt.
    """
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    cmd = "python " + "a" * 60 + ".py"  # longer than 50 characters

    ask_in_terminal(cmd)
    out = capsys.readouterr().out

    assert cmd in out
