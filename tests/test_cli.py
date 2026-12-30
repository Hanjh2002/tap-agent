"""Tests for cli.py: the logic that can be tested without an interactive terminal.

No API key, network or real model is used: settings, harnesses and providers are
faked, and session files live in pytest's `tmp_path`.

Sections:
1. build_agent_and_harness: the thinking level from settings becomes the
   provider's thinking budget, and the requests-per-minute limit becomes the
   minimum gap between model calls (0 = no gap).
2. _render_repl_event: thoughts are printed dim, one line per line of text;
   answers are not dimmed.
3. run_one_shot: only the final answer goes to stdout (so it can be piped);
   thoughts and tool activity go to stderr; an agent error gives exit code 1.
4. /config and load_settings: each setting reports where its value comes from,
   the API key is masked, and no prompt appears when the key is configured.
5. /resume (_cmd_resume): a session file cut off mid-turn is repaired on load,
   in memory and on disk, and the repair is written to the resumed file.
6. Permission policy: _pick_ask gives the REPL `ask_in_terminal` and one-shot
   `deny_non_interactive`; build_agent_and_harness requires an `ask` and wraps
   bash with it.
7. Invalid session IDs: /resume and /show print an error instead of raising,
   a failed /resume leaves the agent and the plan as they were, and the REPL
   loop (run_repl, driven by a scripted input()) keeps running.
8. Command names: a command runs only when the first word of the line is
   exactly its name, so "/showabc" is an unknown command, not /show.
9. Plan and new sessions: /resume rebuilds the plan from the loaded session
   (empty if it has none, unchanged by a call that never ran); /clear and /new
   start a new session file, keep the old one, and empty the same PlanState
   object that PlanTool writes to.

The REPL loop is covered only by the scripted-input tests in sections 7, 8 and
9 (_run_repl_script); the rest of its interactive behavior is checked by hand.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tap import cli
from tap.agent import Agent
from tap.events import (
    AgentErrorEvent,
    AgentFinishEvent,
    AssistantTextEvent,
    LoadingEvent,
    ThoughtEvent,
    ToolCallEndEvent,
    ToolCallStartEvent,
)
from tap.messages import AssistantMessage, ToolResultMessage, ToolCall
from tap.permissions import ask_in_terminal, deny_non_interactive, Decision
from tap.storage import Session, SessionStore
from tap.tools.plan import PlanState, PlanStep

from .test_agent import _StubProvider
from .test_transcript_oracle import U, A, T
from .test_plan import step_plan


# ---------------------------------------------------------------------------
# 1. build_agent_and_harness passes thinking budget and request rate to the provider
# ---------------------------------------------------------------------------

def test_build_wires_thinking_budget(monkeypatch, tmp_path):
    """TAP_THINKING="high" gives the provider a budget of 24576 tokens.

    load_settings is replaced so the test does not read the real .env or prompt
    for a key; the fake has only the fields build_agent_and_harness reads.
    The session is a stand-in whose append does nothing.
    """
    fake_settings = SimpleNamespace(
        gemini_api_key="fake-key",
        tap_model="gemini-2.5-flash",
        tap_thinking="high",          # -> budget 24576
        tap_max_iterations=10,
        tap_requests_per_minute=10,
    )
    monkeypatch.setattr(cli, "load_settings", lambda: fake_settings)

    session = SimpleNamespace(append=lambda _msg: None)
    agent, harness, plan_state = cli.build_agent_and_harness(
        session=session,
        project_root=tmp_path,
        ask=deny_non_interactive
    )

    # The agent keeps its provider in agent._provider (see agent.py).
    assert agent._provider._thinking_budget == 24576
    assert plan_state is not None


def test_build_wires_thinking_budget_off(monkeypatch, tmp_path):
    """TAP_THINKING="off" gives a budget of 0, i.e. thinking is disabled."""
    fake_settings = SimpleNamespace(
        gemini_api_key="fake-key",
        tap_model="gemini-2.5-flash",
        tap_thinking="off",           # -> budget 0
        tap_max_iterations=10,
        tap_requests_per_minute=10,
    )
    monkeypatch.setattr(cli, "load_settings", lambda: fake_settings)
    session = SimpleNamespace(append=lambda _msg: None)

    agent, _, _ = cli.build_agent_and_harness(
        session=session,
        project_root=tmp_path,
        ask=deny_non_interactive
    )

    assert agent._provider._thinking_budget == 0


def test_build_wires_requests_per_minute(monkeypatch, tmp_path):
    """TAP_REQUESTS_PER_MINUTE=30 gives the provider a minimum gap of 60/30 = 2s.

    30 differs from the provider's own default of 10, so the test fails if the
    CLI does not pass the setting on.
    """
    fake_settings = SimpleNamespace(
        gemini_api_key="fake-key",
        tap_model="gemini-2.5-flash",
        tap_thinking="high",
        tap_max_iterations=10,
        tap_requests_per_minute=30,
    )
    monkeypatch.setattr(cli, "load_settings", lambda: fake_settings)

    session = SimpleNamespace(append=lambda _msg: None)
    agent, harness, plan_state = cli.build_agent_and_harness(
        session=session,
        project_root=tmp_path,
        ask=deny_non_interactive
    )

    assert agent._provider._min_interval == 2.0


def test_build_wires_requests_per_minute_zero_disables_throttle(monkeypatch, tmp_path):
    """TAP_REQUESTS_PER_MINUTE=0 means no limit: the minimum gap is 0, so model
    calls are not spaced out (60/0 is never computed)."""
    fake_settings = SimpleNamespace(
        gemini_api_key="fake-key",
        tap_model="gemini-2.5-flash",
        tap_thinking="high",
        tap_max_iterations=10,
        tap_requests_per_minute=0,
    )
    monkeypatch.setattr(cli, "load_settings", lambda: fake_settings)

    session = SimpleNamespace(append=lambda _msg: None)
    agent, harness, plan_state = cli.build_agent_and_harness(
        session=session,
        project_root=tmp_path,
        ask=deny_non_interactive
    )

    assert agent._provider._min_interval == 0.0


# ---------------------------------------------------------------------------
# 2. _render_repl_event prints thoughts dim and line by line
# ---------------------------------------------------------------------------

def test_render_thought_is_dim_and_multiline(capsys):
    """A multi-line thought is printed in full, wrapped in ANSI dim codes."""
    cli._render_repl_event(ThoughtEvent(text="line 1\nline 2"))
    out = capsys.readouterr().out

    assert "\033[2m" in out   # dim on
    assert "\033[0m" in out   # reset
    assert "line 1" in out
    assert "line 2" in out    # both lines are printed


def test_render_assistant_text_not_dim(capsys):
    """The model's answer is printed normally, so it stands out from thoughts."""
    cli._render_repl_event(AssistantTextEvent(text="this is an answer"))
    out = capsys.readouterr().out

    assert "this is an answer" in out
    assert "\033[2m" not in out  # the answer is NOT dimmed


# ---------------------------------------------------------------------------
# 3. run_one_shot: thought -> stderr, answer -> stdout, error -> code 1
# ---------------------------------------------------------------------------

class _FakeHarness:
    """Harness whose chat() yields a fixed list of events, whatever the prompt."""

    def __init__(self, events):
        self._events = events

    def chat(self, prompt):
        return iter(self._events)


def test_one_shot_splits_stderr_stdout(capsys):
    """stdout holds only the final answer; thoughts and tool calls go to stderr."""
    events = [
        LoadingEvent(),
        ThoughtEvent(text="internal thoughts"),
        ToolCallStartEvent(tool_name="read", arguments={"path": "a.py"}),
        ToolCallEndEvent(tool_name="read", ok=True),
        AssistantTextEvent(text="last result"),
        AgentFinishEvent(),
    ]
    code = cli.run_one_shot(_FakeHarness(events), "what is this")

    captured = capsys.readouterr()
    # stdout holds ONLY the final answer, so `tap "..." | other_tool` gets clean text.
    assert captured.out.strip() == "last result"
    # Thoughts and tool activity go to stderr.
    assert "internal thoughts" in captured.err
    assert "read" in captured.err
    # No error -> exit code 0.
    assert code == 0


def test_one_shot_returns_error_code(capsys):
    """An AgentErrorEvent gives exit code 1, and its message goes to stderr."""
    events = [
        LoadingEvent(),
        AgentErrorEvent(message="something broke"),
    ]
    code = cli.run_one_shot(_FakeHarness(events), "x")

    captured = capsys.readouterr()
    assert code == 1
    assert "something broke" in captured.err


def test_one_shot_prints_only_last_text(capsys):
    """With several assistant texts (text before a tool call, then the final
    answer), only the LAST one is printed to stdout."""
    events = [
        AssistantTextEvent(text="working..."),
        ToolCallStartEvent(tool_name="bash", arguments={"cmd": "ls"}),
        ToolCallEndEvent(tool_name="bash", ok=True),
        AssistantTextEvent(text="done"),
        AgentFinishEvent(),
    ]
    cli.run_one_shot(_FakeHarness(events), "x")

    assert capsys.readouterr().out.strip() == "done"


# ---------------------------------------------------------------------------
# 4. /config: effective value + source, key masked; no prompts when key is set
# ---------------------------------------------------------------------------

def test_config_sources_follow_precedence(monkeypatch, tmp_path):
    """Each setting's source follows the precedence
    entered this session > env var > .env > default.

    Covers one setting per source; TAP_THINKING is set in both .env and the
    environment, and the env var wins.
    """
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=from-dotenv\nTAP_THINKING=low\n", encoding="utf-8")
    monkeypatch.setattr(cli, "_ENTERED_THIS_SESSION", {"TAP_MODEL"})
    monkeypatch.setenv("TAP_MODEL", "typed-model")
    monkeypatch.setenv("TAP_THINKING", "high")      # env var beats .env
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("TAP_MAX_ITERATIONS", raising=False)

    sources = cli._config_sources(env_file)

    assert sources["GEMINI_API_KEY"] == ".env"
    assert sources["TAP_MODEL"] == "entered this session"
    assert sources["TAP_THINKING"] == "env var"
    assert sources["TAP_MAX_ITERATIONS"] == "default"


def test_cmd_config_masks_api_key(monkeypatch, tmp_path, capsys):
    """/config shows only the last 4 characters of the API key, reports a
    missing .env as "not found", and no longer lists the removed settings
    TAP_UI_LANGUAGE and TAP_LANGUAGE."""
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.setenv("GEMINI_API_KEY", "super-secret-key-1234")
    settings = cli.Settings()

    cli._cmd_config(settings)
    out = capsys.readouterr().out

    assert "super-secret" not in out
    assert "...1234" in out
    assert "not found" in out
    assert "TAP_UI_LANGUAGE" not in out
    assert "TAP_LANGUAGE" not in out


def test_load_settings_does_not_prompt_when_key_present(monkeypatch, tmp_path):
    """With GEMINI_API_KEY set, load_settings asks nothing: input() is replaced
    by a function that fails the test if called."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key")

    def fail_input(*_args):
        raise AssertionError("load_settings must not prompt when the key is configured")

    monkeypatch.setattr("builtins.input", fail_input)

    settings = cli.load_settings()

    assert settings.gemini_api_key == "dummy-key"


def test_load_settings_missing_key_asks_only_key_and_model(monkeypatch, tmp_path):
    """With no key anywhere, load_settings asks for the key and the model, and
    nothing else: there is no reply-language question any more. input() answers
    the two expected prompts and fails the test on a third."""
    monkeypatch.chdir(tmp_path)  # no .env here
    # The prompts write the answers into os.environ. setenv first records the
    # original state, so monkeypatch restores it after the test; delenv alone
    # on a missing variable records nothing, and the answers would leak into
    # later tests.
    for var in ("GEMINI_API_KEY", "TAP_MODEL"):
        monkeypatch.setenv(var, "placeholder")
        monkeypatch.delenv(var)
    monkeypatch.setattr(cli, "_ENTERED_THIS_SESSION", set())

    answers = iter(["typed-key", "1"])  # the key, then "1" = default model

    def scripted_input(prompt=""):
        try:
            return next(answers)
        except StopIteration:
            raise AssertionError(f"unexpected prompt: {prompt!r}") from None

    monkeypatch.setattr("builtins.input", scripted_input)

    settings = cli.load_settings()

    assert settings.gemini_api_key == "typed-key"
    assert settings.tap_model == cli.DEFAULT_MODEL


# ---------------------------------------------------------------------------
# 5. /resume repairs a session file cut off mid-turn
# ---------------------------------------------------------------------------
#
# If tap is killed while a tool runs (terminal closed, machine off), the
# harness's `finally` never runs, so the session file ends with an assistant
# message whose tool calls have no results. /resume must repair this right
# after loading, or the next request is rejected (Gemini: INVALID_ARGUMENT).
#
# Setup shared by the tests below:
# - X is the session being resumed; Y is the session the REPL had open before
#   /resume, so the agent starts with Y's append as its on_message callback.
# - X and Y live in different directories (Y's is a subdirectory of X's).
#   new_session never reuses an existing file, so one directory would also
#   give two different files; separate directories just make it plain, without
#   knowing how IDs are drawn, that X and Y can never be the same file.
# - The provider is a stub that fails if called: /resume must not call the model.
#
# Invariant under test: after /resume, the transcript in memory equals the
# content of file X, and both have every tool call answered. The repair must
# run AFTER the agent's on_message is switched to X; run before, it writes the
# results to Y and leaves X broken.

@pytest.mark.parametrize("messages", [
    pytest.param([U(), A("c1")], id="single_call_unanswered"),
    pytest.param([U(), A("c1", "c2"), T("c1")], id="second_of_two_missing"),
    pytest.param([U(), A("c1"), T("c1"), A(), U(), A("c1")], id="id_reused_across_turns"),
])
def test_resume_repairs_orphaned_tool_calls_in_memory_and_on_disk(
    messages, tmp_path, assert_no_orphaned_tool_calls):
    """After /resume, every tool call has a result, both in the agent's
    transcript and in the file reloaded from disk.

    The disk check matters: a repair that reaches memory but not file X is lost
    on the next /resume. `id_reused_across_turns` is a file written before the
    provider fix, where the same id appears in two turns.
    """
    store_X = SessionStore(session_dir=tmp_path)
    session_X = store_X.new_session()
    for m in messages:
        session_X.append(m)

    store_Y = SessionStore(session_dir=tmp_path/"others")
    session_Y = store_Y.new_session()
    agent = Agent(
        provider=_StubProvider(),
        tools=[],
        system="",
        on_message=session_Y.append,
    )

    cli._cmd_resume(session_X.id, store_X, agent, PlanState())

    assert_no_orphaned_tool_calls(agent.messages)                # in memory
    assert_no_orphaned_tool_calls(store_X.load(session_X.id))    # on disk


def test_resume_writes_repair_to_resumed_file_not_previous_session(tmp_path):
    """The repair is appended to file X only: exactly the missing result, nothing
    in Y, and the earlier lines of X untouched.

    X has c1 answered and c2 unanswered, so the test also checks that only the
    missing call is answered. The Y check comes first so that a repair run
    before on_message is switched fails with the clearest message.
    """
    store_X = SessionStore(session_dir=tmp_path)
    session_X = store_X.new_session()
    X = [U(), A("c1", "c2"), T("c1")]
    for m in X:
        session_X.append(m)

    store_Y = SessionStore(session_dir=tmp_path/"others")
    session_Y = store_Y.new_session()
    agent = Agent(
        provider=_StubProvider(),
        tools=[],
        system="",
        on_message=session_Y.append,
    )

    before = store_X.load(session_X.id)

    cli._cmd_resume(session_X.id, store_X, agent, PlanState())

    after = store_X.load(session_X.id)
    added = after[len(before):]  # what /resume appended to X

    assert store_Y.load(session_Y.id) == []          # nothing written to Y
    assert len(added) == 1                           # only the missing result
    assert isinstance(added[0], ToolResultMessage)
    assert added[0].tool_call_id == "c2"
    assert added[0].ok is False
    assert added[0].content == "cancelled by user"
    assert after[:len(before)] == before             # X was appended to, not rewritten
    assert list(agent.messages) == after             # memory == file X
    # Messages are pydantic models: == compares field values, not identity.


@pytest.mark.parametrize("messages", [
    pytest.param([U(), A("c1"), T("c1"), A()], id="complete_tool_turn"),
    pytest.param([U(), A()], id="text_only"),
    pytest.param([], id="empty"),
])
def test_resume_clean_session_writes_nothing(messages, tmp_path):
    """Resuming a valid session writes nothing: X is unchanged byte for byte and
    Y stays empty.

    Regression guard: this already passes before the fix. It fails if the
    repair adds results that are not missing, for example by answering every
    call of the last block without counting the results already there.
    Comparing the file text is stronger than counting messages: equal text
    implies equal count, order and content.
    """
    store_X = SessionStore(session_dir=tmp_path)
    session_X = store_X.new_session()
    for m in messages:
        session_X.append(m)

    store_Y = SessionStore(session_dir=tmp_path/"others")
    session_Y = store_Y.new_session()
    agent = Agent(
        provider=_StubProvider(),
        tools=[],
        system="",
        on_message=session_Y.append,
    )

    before_text = session_X.path.read_text(encoding="utf-8")

    cli._cmd_resume(session_X.id, store_X, agent, PlanState())

    assert session_X.path.read_text(encoding="utf-8") == before_text
    assert store_Y.load(session_Y.id) == []
    assert list(agent.messages) == store_X.load(session_X.id)


# ---------------------------------------------------------------------------
# 6. Permission policy: which `ask` each run mode uses, and that it is wired in
# ---------------------------------------------------------------------------

def test_pick_ask_one_shot_denies() -> None:
    """With a prompt (one-shot), commands that need approval are refused."""
    ask = cli._pick_ask("fix the bug")

    assert ask is deny_non_interactive


def test_pick_ask_repl_asks_in_terminal() -> None:
    """With no prompt (REPL), the user is asked in the terminal."""
    ask = cli._pick_ask(None)

    assert ask is ask_in_terminal


@pytest.mark.parametrize("prompt, expected_policy", [
    pytest.param(None, ask_in_terminal, id="none_is_repl"),
    pytest.param("", ask_in_terminal, id="empty_is_repl"),
    pytest.param("hi", deny_non_interactive, id="text_is_one_shot"),
])
def test_pick_ask_agrees_with_run_mode(prompt, expected_policy) -> None:
    """The policy matches the mode main() really runs.

    main() opens the REPL when the prompt is falsy, so `tap ""` is a REPL and
    must ask, not deny. A check like `prompt is not None` would get "" wrong.
    """
    ask = cli._pick_ask(prompt)

    assert ask is expected_policy


def test_build_harness_wraps_bash_with_given_ask(monkeypatch, tmp_path) -> None:
    """The harness sends bash commands through the `ask` it was given.

    The executor is called directly: going through harness.chat would call
    the real Gemini provider. `python x.py` needs approval (not blocked, not
    allowlisted), and fake_ask refuses, so nothing runs. If the harness still
    used registry.execute, the command would run and `asked` stay empty.
    """
    fake_settings = SimpleNamespace(
        gemini_api_key="fake-key",
        tap_model="gemini-2.5-flash",
        tap_thinking="high",
        tap_max_iterations=10,
        tap_requests_per_minute=10,
    )
    monkeypatch.setattr(cli, "load_settings", lambda: fake_settings)

    session = SimpleNamespace(append=lambda _msg: None)

    asked = []
    def fake_ask(command: str) -> Decision:
        asked.append(command)
        return Decision.DECLINED

    _, harness, _ = cli.build_agent_and_harness(
        session=session,
        project_root=tmp_path,
        ask=fake_ask
    )

    result = harness._executor("bash", {"command": "python x.py"})

    assert asked == ["python x.py"]
    assert result.ok is False
    assert "not approved" in result.output


def test_build_harness_requires_ask(monkeypatch, tmp_path) -> None:
    """`ask` has no default: every caller must choose a policy on purpose.

    Everything else is passed, so the TypeError can only come from the missing
    `ask` (match="ask" checks the message too). load_settings is faked so that,
    if a default were ever added, the call would not read the real .env or
    prompt for a key.
    """
    fake_settings = SimpleNamespace(
        gemini_api_key="fake-key",
        tap_model="gemini-2.5-flash",
        tap_thinking="high",
        tap_max_iterations=10,
        tap_requests_per_minute=10,
    )
    monkeypatch.setattr(cli, "load_settings", lambda: fake_settings)

    session = SimpleNamespace(append=lambda _msg: None)

    with pytest.raises(TypeError, match="ask"):
        cli.build_agent_and_harness(session=session, project_root=tmp_path)


# ---------------------------------------------------------------------------
# 7. Invalid session IDs: /resume and /show report the error, the REPL keeps running
# ---------------------------------------------------------------------------
#
# SessionStore.load and open_existing raise ValueError for a malformed ID, and
# FileNotFoundError for a well-formed ID with no file. Both come from what the
# user typed, so the command must print them, not raise. An exception that
# escapes a command handler also leaves run_repl's `while True` loop, and tap
# exits with a traceback.
#
# Invariant under test: a malformed ID prints "[!] Invalid session ID ...",
# changes nothing (agent transcript, files in the session directory), and the
# REPL goes on to read the next line.

# One near miss of each kind. Which strings are malformed is tested in
# test_storage.py; here it is enough that the CLI handles ValueError.
ERROR_ID_PARAMS = [
    pytest.param("../x", id="parent-traversal"),
    pytest.param("3F9A0C21BE", id="uppercase-typo"),
]


@pytest.mark.parametrize("error_id", ERROR_ID_PARAMS)
def test_cmd_resume_invalid_id_prints_error_and_keeps_agent(error_id, tmp_path, capsys) -> None:
    """A failed /resume returns None, so the REPL keeps its current session, and
    leaves the agent's transcript, the plan and the session directory as they
    were."""
    store = SessionStore(session_dir=tmp_path)
    current = store.new_session()

    agent = Agent(
        provider=_StubProvider(),
        tools=[],
        system="",
        on_message=current.append,
    )

    messages = [U(), A(), U(), A()]
    agent.load_messages(messages)
    messages_before = list(agent.messages)
    files_before = set(tmp_path.iterdir())

    p3 = [
        {"content": "Read x.md", "status": "done"},
        {"content": "Read y.md", "status": "pending"}
    ]
    # A non-empty plan: with an empty one, a /resume that wrongly cleared the
    # plan would leave it equal to plan_before and the last assert would pass.
    plan_state = PlanState()
    plan_state.set_steps([PlanStep(**d) for d in p3])
    # list() makes a copy: plan_before = plan_state.steps would name the same
    # list, so an in-place change would show up on both sides of the assert.
    plan_before = list(plan_state.steps)

    result = cli._cmd_resume(error_id, store, agent, plan_state)
    # readouterr() returns what was captured and clears it, so read it once.
    output = capsys.readouterr().out

    assert result is None
    assert "[!]" in output
    assert "Invalid session ID" in output
    assert list(agent.messages) == messages_before
    assert set(tmp_path.iterdir()) == files_before
    assert plan_state.steps == plan_before


@pytest.mark.parametrize("error_id", ERROR_ID_PARAMS)
def test_cmd_show_invalid_id_prints_error(error_id, tmp_path, capsys) -> None:
    """A failed /show prints the error and renders nothing, not even the current
    session as a fallback."""
    store = SessionStore(session_dir=tmp_path)
    current = store.new_session()

    cli._cmd_show(error_id, store, current)
    output =  capsys.readouterr().out

    assert "[!]" in output
    assert "Invalid session ID" in output
    # The header _cmd_show prints is "─── Session <id> ...", drawn with U+2500,
    # not "-". Checking for the ID avoids depending on that character.
    assert f" Session {current.id}" not in output


class _FailingHarness:
    """Harness for scripts made only of slash commands, which must never reach
    the model. Unlike _FakeHarness([]), which would return nothing and let the
    test pass, a call here fails and says why."""

    def chat(self, prompt):
        raise AssertionError("chat should not be called in this test")


def _run_repl_script(lines, tmp_path, monkeypatch, capsys) -> tuple[str, int, Session]:
    """Run run_repl on a fresh session, feeding it `lines` as typed input.

    Returns (output, calls, session):
    - output: everything run_repl printed to stdout;
    - calls: how many times input() was called, including a last call that
      raised EOFError because the script ran out;
    - session: the session the REPL started with, e.g. to check what /show
      printed.

    The script should contain only slash commands: the harness fails if chat()
    is reached.
    """
    # run_repl calls input() many times, and each call is a fresh run of
    # fake_input, so what must survive between calls (lines still to give,
    # calls so far) lives here, in the enclosing function. The lines are copied
    # so that popping them does not empty the caller's list.
    remaining = list(lines)
    calls = 0

    def fake_input(prompt: str) -> str:
        """Stand-in for input(): returns the scripted lines one per call, then
        raises EOFError like Ctrl-D, so a REPL that ignores /exit stops instead
        of hanging the suite."""
        # `calls += 1` assigns, which would make calls local to fake_input;
        # nonlocal makes it the enclosing function's variable. remaining needs
        # no nonlocal: pop changes the list in place and never rebinds the name.
        nonlocal calls
        calls += 1  # count every call, including the one that raises
        if not remaining:
            raise EOFError
        return remaining.pop(0)  # returns the first line and removes it

    monkeypatch.setattr("builtins.input", fake_input)

    store = SessionStore(session_dir=tmp_path)
    session = store.new_session()
    agent = Agent(
        provider=_StubProvider(),
        tools=[],
        system="",
        on_message=session.append,
    )

    # Only what run_repl touches on this script is real. build_agent_and_harness
    # is not used: it reads the real .env, builds a real Gemini provider, and on
    # a machine without a key would call input() and eat the scripted lines.
    harness = _FailingHarness()
    plan_state = PlanState()
    settings = SimpleNamespace()  # read only by /config

    cli.run_repl(agent, harness, store, session, plan_state, settings)

    # Return only after run_repl has finished: calls is an int, so returning it
    # earlier would hand back its value at that moment (0), not the final count.
    # The same holds for the output, which exists only once the REPL has run.
    return capsys.readouterr().out, calls, session


@pytest.mark.parametrize("error_cmd", [
    pytest.param("/resume ../x", id="resume"),
    pytest.param("/show ../x", id="show"),
])
def test_repl_survives_invalid_session_id(error_cmd, monkeypatch, tmp_path, capsys) -> None:
    """After a command with a malformed ID, run_repl prints the error, reads the
    next line (/exit) and returns normally instead of raising."""
    output, calls, _ = _run_repl_script(
        [error_cmd, "/exit"], tmp_path, monkeypatch, capsys
    )

    assert "Invalid session ID" in output
    assert "Bye" in output
    # Exactly 2 calls: the REPL left through /exit. "Bye" alone can't tell, since
    # the EOFError branch prints it too; that branch would be a third call.
    assert calls == 2


# ---------------------------------------------------------------------------
# 8. Command names: the first word must be the whole command name
# ---------------------------------------------------------------------------
#
# /resume and /show take an argument, so the REPL cannot compare the whole line
# as it does for /help or /exit. Matching them with startswith also accepted
# letters glued to the name: "/showabc" showed the current session and
# "/resumex" printed the usage line, with no sign that the name was wrong.
#
# Invariant under test: a command runs only when the first word of the line
# equals its name; anything else starting with "/" is reported as unknown. The
# last two tests guard the correct uses that the fix must keep working.

@pytest.mark.parametrize("bad_cmd", [
    pytest.param("/showabc", id="show"),
    pytest.param("/resumex", id="resume"),
])
def test_repl_rejects_command_with_extra_letters(bad_cmd, tmp_path, monkeypatch, capsys) -> None:
    """A command name with letters glued on is unknown: neither the usage line
    nor the current session is printed."""
    script = [bad_cmd, "/exit"]
    output, _ , session = _run_repl_script(script, tmp_path, monkeypatch, capsys)

    assert f"Unknown command: {bad_cmd}" in output
    assert "Usage: " not in output
    # "Session <id> (" appears only in /show's header ("─── Session <id> (N
    # messages) ───"), not in the startup banner "Session: <id>".
    assert f"Session {session.id} (" not in output


def test_repl_resume_without_id_prints_usage(tmp_path, monkeypatch, capsys) -> None:
    """Regression guard: /resume alone is still /resume, missing its ID."""
    script = ["/resume", "/exit"]
    output, _ , _ = _run_repl_script(script, tmp_path, monkeypatch, capsys)

    assert "Usage: /resume" in output


def test_repl_show_without_id_shows_current_session(tmp_path, monkeypatch, capsys) -> None:
    """Regression guard: /show alone still shows the current session."""
    script = ["/show", "/exit"]
    output, _ , session = _run_repl_script(script, tmp_path, monkeypatch, capsys)

    assert f" Session {session.id}" in output


# ---------------------------------------------------------------------------
# 9. `/resume` rebuilds the plan; `/clear` is `/new`
# ---------------------------------------------------------------------------
#
# PlanState lives only in memory and is not saved with the session, so before
# this fix /resume kept the plan of the session that was open, and /clear kept
# the plan of the transcript it had just reset.
#
# Invariants under test:
# - after /resume X, plan_state holds the plan at the end of X (empty if X has
#   none), whatever plan was open before;
# - a failed /resume leaves the plan unchanged (tested in section 7);
# - after /clear or /new, the plan is empty, and it is the same PlanState
#   object, since PlanTool keeps writing to that object.
#
# test_plan.py tests plan_steps_from_messages on its own; these tests check
# that the CLI calls it and writes the result to the plan_state it was given.
# Each test sets a different plan first, so a command that does not touch the
# plan leaves it different from the expected value and the test fails.


def _plan_call(call_id, steps):
    """Assistant message calling update_plan once, with `steps` as the raw
    argument dicts the model sends."""
    # The trailing comma makes a one-element tuple; (x) is just x, and pydantic
    # would then iterate over the ToolCall's (field, value) pairs.
    return AssistantMessage(
        tool_calls=(ToolCall(id=call_id, name="update_plan", arguments={"steps": steps}),),
        stop_reason="tool_use",
    )


def _plan_result(call_id, ok=True):
    """Result of one update_plan call; `ok` says whether the tool ran and so
    whether set_steps was reached."""
    return ToolResultMessage(
        tool_call_id=call_id,
        name="update_plan",
        content="",
        ok=ok,
    )


def test_cmd_resume_restores_plan_from_session(tmp_path) -> None:
    """Resuming X replaces the open plan (p2, from session Y) with the last plan
    of X (p1).

    X is a complete session: the call has its result and the model ended the
    turn, so no repair runs and only the plan rebuild is tested.
    """
    p1, p2 = step_plan()

    store_X = SessionStore(session_dir=tmp_path)
    session_X = store_X.new_session()
    for m in [U(), _plan_call("c1", p1), _plan_result("c1"), A()]:
        session_X.append(m)

    store_Y = SessionStore(session_dir=tmp_path/"others")
    session_Y = store_Y.new_session()
    agent = Agent(
        provider=_StubProvider(),
        tools=[],
        system="",
        on_message=session_Y.append,
    )

    plan_state = PlanState()
    plan_state.set_steps([PlanStep(**d) for d in p2])

    cli._cmd_resume(session_X.id, store_X, agent, plan_state)

    assert plan_state.steps == [PlanStep(**d) for d in p1]


def test_cmd_resume_session_without_plan_clears_plan_state(tmp_path) -> None:
    """X never called update_plan, so after /resume the plan is empty, not the
    plan of the session that was open.

    The plan set before /resume must be non-empty: starting from an empty plan,
    a /resume that never touched the plan would also end with [] and pass.
    """
    _ , p2 = step_plan()

    store_X = SessionStore(session_dir=tmp_path)
    session_X = store_X.new_session()
    for m in [U(), A()]:
        session_X.append(m)

    store_Y = SessionStore(session_dir=tmp_path/"others")
    session_Y = store_Y.new_session()
    agent = Agent(
        provider=_StubProvider(),
        tools=[],
        system="",
        on_message=session_Y.append,
    )

    plan_state = PlanState()
    plan_state.set_steps([PlanStep(**d) for d in p2])

    cli._cmd_resume(session_X.id, store_X, agent, plan_state)

    assert plan_state.steps == []


def test_cmd_resume_unanswered_plan_call_keeps_previous_plan(tmp_path) -> None:
    """tap stopped after the model sent update_plan(p2) but before the tool ran,
    so the plan at that moment was still p1. /resume answers c2 as cancelled
    (ok=False) and the plan comes back as p1, not p2.

    The plan set before /resume is a third one, p3, so each way of failing
    gives a different value: p3 if the plan is not rebuilt, p2 if the
    unanswered call is taken as the plan.
    """
    p1, p2 = step_plan()
    transcript = [U(), _plan_call("c1", p1), _plan_result("c1"), _plan_call("c2", p2)]
    p3 = [
        {"content": "Read x.md", "status": "done"},
        {"content": "Read y.md", "status": "pending"}
    ]

    store_X = SessionStore(session_dir=tmp_path)
    session_X = store_X.new_session()
    for m in transcript:
        session_X.append(m)

    store_Y = SessionStore(session_dir=tmp_path/"others")
    session_Y = store_Y.new_session()
    agent = Agent(
        provider=_StubProvider(),
        tools=[],
        system="",
        on_message=session_Y.append,
    )

    plan_state = PlanState()
    plan_state.set_steps([PlanStep(**d) for d in p3])

    cli._cmd_resume(session_X.id, store_X, agent, plan_state)

    assert plan_state.steps == [PlanStep(**d) for d in p1]

    # Pins the scenario: c2 really was unanswered and the repair reached the
    # file. If a later edit to the setup gave c2 a result, the plan assert alone
    # would still pass without testing this case.
    last = store_X.load(session_X.id)[-1]
    assert isinstance(last, ToolResultMessage)
    assert last.ok is False
    assert last.tool_call_id == "c2"


def test_cmd_new_clears_plan_state(tmp_path) -> None:
    """/new (and /clear) empties the plan of the PlanState it was given.

    The test checks the object it passed in. If _cmd_new did
    `plan_state = PlanState()`, that would only rebind its local name: this
    object, which PlanTool also holds, would keep its steps and the test fails.
    """
    store = SessionStore(session_dir=tmp_path)
    current = store.new_session()

    agent = Agent(
        provider=_StubProvider(),
        tools=[],
        system="",
        on_message=current.append,
    )

    steps = [
        {"content": "Read x.md", "status": "done"},
        {"content": "Read y.md", "status": "pending"}
    ]
    plan_state = PlanState()
    plan_state.set_steps([PlanStep(**d) for d in steps])

    cli._cmd_new(store, agent, plan_state)

    assert plan_state.steps == []


def test_repl_clear_starts_new_session_and_keeps_old_file(capsys, monkeypatch, tmp_path) -> None:
    """Typed in the REPL, /clear starts a new session file and keeps the old one.

    The other tests call _cmd_new directly, so they cannot see whether the REPL
    sends /clear there at all. The script ends with EOFError, which also ends
    the REPL, so no /exit is needed.
    """
    output, calls, session = _run_repl_script(["/clear"], tmp_path, monkeypatch, capsys)

    # The old file and the new one. A /clear that only reset the transcript in
    # memory, as before, would leave one file.
    assert len(list(tmp_path.glob("*.jsonl"))) == 2
    # load raises FileNotFoundError if the old file was deleted; [] also shows
    # nothing was written to it.
    assert SessionStore(session_dir=tmp_path).load(session.id) == []
    assert "New session started" in output
    assert "Unknown command" not in output
