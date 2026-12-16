"""Tests for tap.permissions, the permission layer in front of the bash tool.

Rule: blocklist -> block, allowlist -> run, anything else -> ask the user.

Sections:
- `classify` tables: a pure function, nothing runs. Each table catches errors
  in one direction; `return "ask"` alone passes MUST_ASK, so all are needed.
- Wrapper with a fake `ask` and a fake `inner`: `asked` logs every prompt,
  `ran` every call that reached the tool.
- Wrapper inside a real Harness + Agent (scripted provider).
- `ask_in_terminal`: the REPL prompt; `input()` is replaced with monkeypatch.
- `deny_non_interactive`: the one-shot policy, where no one can be asked.
"""

from __future__ import annotations

import io
import sys

import pytest

from tap.permissions import (
    classify, 
    make_permission_executor, 
    ask_in_terminal, 
    deny_non_interactive,
    Decision,
    HIDDEN_CHARS_WARNING, ONE_SHOT_DENIED_NOTE, 
    USER_DECLINED_NOTE, CANNOT_ASK_NOTE,
)
from tap.harness import AgentHarness
from tap.agent import Agent
from tap.messages import AssistantMessage, ToolCall
from tap.tools.base import ToolResult
from .test_harness import FakeProvider
from .test_bash_tool import MUST_BLOCK


# ---------- classify: tables ----------

# Read-only commands: run without asking.
AUTO_RUN = ["ls", "ls -la src", "dir", "pwd", "git status", "git diff", "git log --oneline -5", "git show HEAD"]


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
    "ls $(whoami)", "ls `whoami`",
    # A newline separates two commands, like `;`.
    "ls\npython x.py",
    # Prefix trap: `lsof` is a different command that only starts with "ls".
    "lsof",
    # A "read-only" command with a flag that writes a file. `git log` takes
    # --output too, and git accepts the value after "=" or after a space.
    "git diff --output=x.py", "git log --output=x.py", "git diff --output x.py",
    # Only whitespace: split() gives an empty list, like the empty command.
    " ",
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

def _make_executor(answer: Decision = Decision.APPROVED):
    """Return (execute, asked, ran): the wrapper plus the two logs to assert on.

    `answer` is the fake user's reply. APPROVED by default so that a wrapper
    asking by mistake really runs the command and the bug shows in `ran`. It
    is a test default, not the product's (the real prompt defaults to no).
    """
    asked: list[str] = []
    ran: list[tuple[str, dict]] = []

    def fake_ask(command: str) -> Decision:
        asked.append(command)
        return answer

    def fake_inner(name: str, args: dict) -> ToolResult:
        ran.append((name, args))
        return ToolResult(output="ran", ok=True)

    return make_permission_executor(fake_inner, fake_ask), asked, ran


def test_executor_runs_allowlisted_without_asking() -> None:
    """An allowlisted command runs without asking."""
    # DECLINED on purpose: if the wrapper asked by mistake, the command would
    # not run, so both `asked` and `ran` would expose the bug.
    execute, asked, ran = _make_executor(answer=Decision.DECLINED)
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
    """A declined command does not run, and the model is told the user declined.

    Only that reason: a message naming both reasons leaves the model guessing.
    """
    execute, asked, ran = _make_executor(answer=Decision.DECLINED)
    result = execute("bash", {"command": "python x.py"})

    # The user was asked (a wrapper that refuses without asking fails here).
    assert asked == ["python x.py"]
    assert ran == []
    assert result.ok is False
    assert "not approved" in result.output
    assert USER_DECLINED_NOTE in result.output
    assert CANNOT_ASK_NOTE not in result.output


def test_executor_tells_model_cannot_ask() -> None:
    """When no one can be asked, nothing runs and the model is told exactly that.

    Not "the user declined": nobody was asked.
    """
    execute, asked, ran = _make_executor(answer=Decision.UNAVAILABLE)
    result = execute("bash", {"command": "python x.py"})

    assert asked == ["python x.py"]
    assert ran == []
    assert result.ok is False
    assert CANNOT_ASK_NOTE in result.output
    assert USER_DECLINED_NOTE not in result.output
    assert "not approved" in result.output


@pytest.mark.parametrize("decision", [
    pytest.param(Decision.DECLINED, id="declined"),
    pytest.param(Decision.UNAVAILABLE, id="unavailable"),
    pytest.param(True, id="legacy_bool_true"),
    pytest.param("approved", id="string_lookalike"),
    pytest.param(None, id="missing_return_none"),
])
def test_executor_runs_only_on_approved(decision) -> None:
    """Only Decision.APPROVED runs the command; any other value refuses.

    Guards against `if decision:`, since Enum members are always truthy.
    True, "approved" and None break the type hint on purpose: a leftover bool
    `ask`, a look-alike string, a missing return. classify(cmd) == "ask"
    checks the test's own assumption that `ask` is reached.
    """
    execute, _, ran = _make_executor(answer=decision)

    cmd = "python x.py"

    assert classify(cmd) == "ask"

    result = execute("bash", {"command": cmd})

    assert ran == []
    assert result.ok is False


def test_executor_does_not_ask_for_blocked_command() -> None:
    """A blocked command is refused by the wrapper itself, without asking.

    `fake_inner` never blocks, so `ran == []` shows the wrapper stopped it.
    """
    execute, asked, ran = _make_executor()
    result = execute("bash", {"command": "rm -rf x"})

    assert asked == []
    assert ran == []
    assert result.ok is False


def test_executor_asks_with_full_command() -> None:
    """The user is asked about the whole command, not a shortened one.

    The CLI cuts arguments to 50 characters; the cut part could be the harmful one.
    """
    execute, asked, ran = _make_executor()
    cmd = "python " + "a" * 60 + ".py"  # longer than 50 characters
    execute("bash", {"command": cmd})

    assert asked == [cmd]


def test_executor_passes_other_tools_through() -> None:
    """Only bash needs permission: other tools go to `inner` unchanged."""
    execute, asked, ran = _make_executor()
    execute("read", {"path": "x"})

    assert asked == []
    assert ran == [("read", {"path": "x"})]

@pytest.mark.parametrize("args", [
    pytest.param({}, id="lack_of_key"),
    pytest.param({"command": 123}, id="type_is_unmatched"),
])
def test_executor_passes_malformed_bash_args_to_inner(args) -> None:
    """Malformed bash arguments go to `inner` unchanged, without asking.

    There is no command to judge. BashTool validates its arguments and returns
    an error the model can act on; classify() on them would raise instead.
    """
    execute, asked, ran = _make_executor()
    execute("bash", args)

    assert asked == []
    assert ran == [("bash", args)]


def test_executor_lets_ctrl_c_propagate() -> None:
    """Ctrl+C at the prompt is not caught by the wrapper, and nothing runs."""
    asked = []
    ran = []

    # Not _make_executor: this fake user presses Ctrl+C instead of answering.
    def fake_ask(command: str) -> Decision:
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
    """Ctrl+C at the prompt keeps the transcript whole: k tool calls -> k results.

    The Harness `finally` adds the missing result, then the interrupt reaches the test.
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

    def fake_ask(command: str) -> Decision:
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
    """A declined command reaches the model as a failed result saying the user
    declined, and the turn ends normally."""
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

    def fake_ask(command: str) -> Decision:
        asked.append(command)
        return Decision.DECLINED

    def fake_inner(name: str, args: dict) -> ToolResult:
        return ToolResult(output="ran", ok=True)

    execute = make_permission_executor(fake_inner, fake_ask)
    harness = AgentHarness(agent=agent, tool_executor=execute)

    events = list(harness.chat("run the script"))

    assert asked == ["python x.py"]
    tool_result_msg = next(m for m in agent.messages if m.role == "tool")
    assert tool_result_msg.ok is False
    assert "not approved" in tool_result_msg.content
    assert USER_DECLINED_NOTE in tool_result_msg.content
    assert "agent_finish" in [e.type for e in events]


# ---------- ask_in_terminal: real prompt, input() replaced by monkeypatch ----------

@pytest.mark.parametrize("answer", ["y", "Y", "yes", " y "])
def test_ask_in_terminal_yes(monkeypatch, answer: str) -> None:
    """y / yes, in any case and with surrounding spaces, means yes."""
    monkeypatch.setattr("builtins.input", lambda prompt: answer)

    assert ask_in_terminal("python x.py") is Decision.APPROVED


@pytest.mark.parametrize("answer", ["", "n", "N", "no", "ok"])
def test_ask_in_terminal_defaults_to_no(monkeypatch, answer: str) -> None:
    """Anything else means no, including a bare Enter (the N in [y/N])."""
    monkeypatch.setattr("builtins.input", lambda prompt: answer)

    assert ask_in_terminal("python x.py") is Decision.DECLINED


def test_ask_in_terminal_eof_means_no(monkeypatch) -> None:
    """EOF at the prompt (Ctrl+Z / Ctrl+D) means no instead of crashing.

    DECLINED, not UNAVAILABLE: in the REPL a person pressed the key.
    """
    # A lambda cannot hold a `raise` statement, so a def is needed.
    def eof_input(prompt):
        raise EOFError

    monkeypatch.setattr("builtins.input", eof_input)

    assert ask_in_terminal("python x.py") is Decision.DECLINED


def test_ask_in_terminal_lets_ctrl_c_propagate(monkeypatch) -> None:
    """Ctrl+C at the prompt is not caught, so the REPL can cancel the turn."""
    def ctrl_c_input(prompt):
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", ctrl_c_input)

    with pytest.raises(KeyboardInterrupt):
        ask_in_terminal("python x.py")


def test_ask_in_terminal_shows_full_command(monkeypatch, capsys) -> None:
    """The whole command is printed with its own print(), not only as the input() prompt.

    The fake input() prints nothing, so a prompt-only command would not show up.
    """
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    cmd = "python " + "a" * 60 + ".py"  # longer than 50 characters

    ask_in_terminal(cmd)
    out = capsys.readouterr().out

    assert cmd in out


# Each row: (command from the model, control sequence as sent, the same
# sequence written out as visible text). `raw` is a plain string, so "\r" is
# one control character; `escaped` is a raw string, so r"\r" is two visible
# characters, a backslash and an "r".
CONTROL_CHAR_CASES = [
    # Carriage return: the cursor jumps to the start of the line and "ls"
    # is printed over "python evil.py".
    pytest.param("python evil.py\rls",      "\r",       r"\r",      id="CR"),
    # ANSI "erase line": the terminal deletes what was printed before it.
    # Not "\x1b" alone: the italic style in ask_in_terminal uses "\x1b" too.
    pytest.param("python evil.py\x1b[2Kls", "\x1b[2K",  r"\x1b[2K", id="ANSI-erase-line"),
    # Backspace: moves the cursor left, so later characters overwrite earlier ones.
    pytest.param("python evil.py\x08ls",    "\x08",     r"\x08",    id="backspace"),
]


@pytest.mark.parametrize("cmd, raw, escaped", CONTROL_CHAR_CASES)
def test_ask_in_terminal_escapes_control_chars(monkeypatch, capsys, cmd, raw, escaped) -> None:
    """A command with control characters is shown escaped: what the user sees is what runs.

    Printed raw, "\\r" could show "ls" while "python evil.py" runs. The asserts
    rule out, in order: printing raw, hiding the command, dropping the
    characters silently, and no plain-words warning.
    """
    monkeypatch.setattr("builtins.input", lambda prompt: "n")

    ask_in_terminal(cmd)
    out = capsys.readouterr().out

    assert raw not in out
    assert "evil.py" in out
    assert escaped in out
    assert HIDDEN_CHARS_WARNING in out


def test_ask_in_terminal_shows_printable_command_verbatim(monkeypatch, capsys) -> None:
    """A printable command is shown exactly as typed, with no warning.

    Rules out repr() on every command: a Windows path would show doubled
    backslashes. A warning on every command would tell the user nothing.
    """
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    # Raw string: in a plain string, "\U" starts a Unicode escape (SyntaxError).
    cmd = r"type C:\Users\x\notes.txt"

    ask_in_terminal(cmd)
    out = capsys.readouterr().out

    assert cmd in out
    assert HIDDEN_CHARS_WARNING not in out


# ---------- deny_non_interactive: one-shot policy ---------

def test_deny_non_interactive_refuses_without_reading_stdin(monkeypatch) -> None:
    """One-shot mode returns UNAVAILABLE and never reads stdin.

    With `echo y | tap "..."` the "y" is data, not a person agreeing. stdin is
    a StringIO holding "y\\n": if anything was read, less is left. UNAVAILABLE,
    not DECLINED, because nobody was asked.
    """
    monkeypatch.setattr("sys.stdin", io.StringIO("y\n"))

    assert deny_non_interactive("python x.py") is Decision.UNAVAILABLE
    assert sys.stdin.read() == "y\n"


def test_deny_non_interactive_reports_to_stderr_only(capsys) -> None:
    """The refusal goes to stderr only, with the full command and the reason.

    stdout holds only the final answer, so `tap "..." > out.txt` stays clean.
    """
    cmd ="python -m http.server 8000"

    deny_non_interactive(cmd)
    captured = capsys.readouterr()

    assert captured.out == ""
    assert cmd in captured.err
    assert ONE_SHOT_DENIED_NOTE in captured.err



def test_executor_with_deny_non_interactive_runs_nothing() -> None:
    """The real one-shot policy inside the real wrapper: nothing runs, and the
    model is told no one could be asked, not that the user declined.

    classify(cmd) == "ask" checks the test's own assumption that `ask` is reached.
    """
    ran = []
    def fake_inner(name: str, args: dict) -> ToolResult:
        ran.append((name, args))
        return ToolResult(output="ran", ok=True)

    execute = make_permission_executor(fake_inner, deny_non_interactive)
    cmd = "python x.py"

    assert classify(cmd) == "ask"

    result = execute("bash", {"command": cmd})

    assert ran == []
    assert result.ok is False
    assert "not approved" in result.output
    assert CANNOT_ASK_NOTE in result.output
    assert USER_DECLINED_NOTE not in result.output


@pytest.mark.parametrize("cmd, raw, escaped", CONTROL_CHAR_CASES)
def test_deny_non_interactive_escapes_control_chars(capsys, cmd, raw, escaped) -> None:
    """A refused command with control characters is shown escaped on stderr.

    Same invariant and cases as test_ask_in_terminal_escapes_control_chars.
    No HIDDEN_CHARS_WARNING: it says "answer N", and one-shot asks nothing.
    """
    deny_non_interactive(cmd)
    err = capsys.readouterr().err

    assert raw not in err
    assert "evil.py" in err
    assert escaped in err
