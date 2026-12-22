"""Tests for cli.py: the logic that can be tested without an interactive terminal.

No API key, network or real model is used: settings, harnesses and providers are
faked, and session files live in pytest's `tmp_path`.

Sections:
1. build_agent_and_harness: the thinking level from settings becomes the
   provider's thinking budget.
2. _render_repl_event: thoughts are printed dim, one line per line of text;
   answers are not dimmed.
3. run_one_shot: only the final answer goes to stdout (so it can be piped);
   thoughts and tool activity go to stderr; an agent error gives exit code 1.
4. /config and load_settings: each setting reports where its value comes from,
   the API key is masked, and no prompt appears when the key is configured.
5. /resume (_cmd_resume, bug #7): a session file cut off mid-turn is repaired on
   load, in memory and on disk, and the repair is written to the resumed file.
6. Permission policy: _pick_ask gives the REPL `ask_in_terminal` and one-shot
   `deny_non_interactive`; build_agent_and_harness requires an `ask` and wraps
   bash with it.

Not covered: the REPL loop itself (input() and slash-command dispatch). It is
interactive I/O and is checked by hand.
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
from tap.messages import ToolResultMessage
from tap.permissions import ask_in_terminal, deny_non_interactive, Decision
from tap.storage import SessionStore

from .test_agent import _StubProvider
from .test_transcript_oracle import U, A, T


# ---------------------------------------------------------------------------
# 1. build_agent_and_harness passes the thinking budget to the provider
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
    )
    monkeypatch.setattr(cli, "load_settings", lambda: fake_settings)
    session = SimpleNamespace(append=lambda _msg: None)

    agent, _, _ = cli.build_agent_and_harness(
        session=session, 
        project_root=tmp_path,
        ask=deny_non_interactive
    )

    assert agent._provider._thinking_budget == 0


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
# 5. /resume repairs a session file cut off mid-turn (bug #7)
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
# - X and Y live in different directories: session ids are timestamps to the
#   second, so two new_session() calls in one store would return the same file
#   (bug #8) and the test could no longer tell X from Y.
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
    provider fix, where the same id appears in two turns (bug #1).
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

    cli._cmd_resume(session_X.id, store_X, agent)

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

    cli._cmd_resume(session_X.id, store_X, agent)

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

    cli._cmd_resume(session_X.id, store_X, agent)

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
    )
    monkeypatch.setattr(cli, "load_settings", lambda: fake_settings)

    session = SimpleNamespace(append=lambda _msg: None)
    
    with pytest.raises(TypeError, match="ask"):
        cli.build_agent_and_harness(session=session, project_root=tmp_path)
