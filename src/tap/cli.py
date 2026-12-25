"""CLI entry point: load settings, wire provider -> tools -> agent -> harness,
then run the REPL or a one-shot prompt.

- Settings: env var > .env > default; a missing API key is asked for once.
- Wiring: project_root is Path.cwd(); tools are confined to it, and the system
  prompt reads its AGENTS.md. The harness runs every tool call through the
  permission layer with the `ask` policy of the run mode (_pick_ask).
- Sessions: each tap run starts a new session file. In the REPL, /clear and
  /new start another one and /resume switches to a saved one; the current
  session is the file new messages are appended to.
- Plan: one PlanState is shared by PlanTool (writes) and the CLI (/plan reads).
  It is not saved with the session, so /resume rebuilds it from the loaded
  messages and /clear and /new empty it.
- Run modes: the REPL prints events to stdout; one-shot sends tool activity to
  stderr and only the final answer to stdout, so it can be piped.

The file is grouped into sections marked `# ---------- name ----------`.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from pathlib import Path

import truststore

# Must run before importing modules that may build SSL contexts (google-genai/httpx):
# use the OS certificate store so TLS works behind proxies with a custom CA.
truststore.inject_into_ssl()

from dotenv import dotenv_values
from pydantic import ValidationError

from tap.agent import Agent
from tap.config import ENV_FILE, Settings, thinking_budget_from_level
from tap.events import AgentEvent
from tap.harness import AgentHarness
from tap.permissions import (
    Decision,
    ask_in_terminal,
    deny_non_interactive,
    make_permission_executor,
)
from tap.prompt import build_system_prompt
from tap.providers.gemini import GeminiProvider
from tap.skills import load_skills, skill_roots
from tap.storage import Session, SessionStore
from tap.tools.bash import BashTool
from tap.tools.edit import EditTool
from tap.tools.plan import PlanState, PlanTool, plan_steps_from_messages
from tap.tools.read import ReadTool
from tap.tools.registry import ToolRegistry
from tap.tools.write import WriteTool


# ---------- constants and module state ----------


SEPARATOR = "─" * 50
DEFAULT_MODEL = Settings.model_fields["tap_model"].default

HELP_TEXT = """Slash commands:
  /help              — show this help
  /exit, /quit       — exit tap
  /config            — show the current configuration and where each value comes from
  /plan              — view the current plan
  /sessions          — list saved sessions
  /show [id]         — review session content (default: current session)
  /resume <id>       — load a saved session and continue in it; its plan is restored
  /clear, /new       — start a new session with an empty plan (the old one stays
                       saved, so /resume <id> can reopen it)
"""

REPLY_LANGUAGE_CHOICES = {"1": "auto", "2": "vi", "3": "en"}

# /show prints at most this many lines of each tool output.
TOOL_OUTPUT_MAX_LINES = 20

# Width of the rule under the /sessions table header.
SESSIONS_TABLE_WIDTH = 90

# Env vars whose value the user typed in at a prompt this run (not from env/.env).
_ENTERED_THIS_SESSION: set[str] = set()


# ---------- settings: prompts and loading ----------


def _prompt_for_key() -> None:
    """No key found -> prompt for one, set it in os.environ for the current session."""
    print("[!] GEMINI_API_KEY was not found in the environment or .env file.")
    print("    Enter the key now (for this session only),")
    print("    or press Ctrl+C to exit and add it to .env for future runs.")
    try:
        key = input("    Gemini API key: ").strip()
    except (KeyboardInterrupt, EOFError):
        print("\n[!] Cancelled.")
        sys.exit(1)
    if not key:
        print("[!] Empty key. Exiting.")
        sys.exit(1)
    os.environ["GEMINI_API_KEY"] = key  # pydantic Settings will re-read from here
    _ENTERED_THIS_SESSION.add("GEMINI_API_KEY")


def _prompt_for_model() -> None:
    """Prompt for a model choice, set it in os.environ for the current session."""
    print("[i] Select a model:")
    print(f"    1) {DEFAULT_MODEL} (default)")
    print("    2) Enter a custom model")
    try:
        choice = input("    Select [1]: ").strip()
    except (KeyboardInterrupt, EOFError):
        choice = "1"  # Ctrl+C here -> use the default, don't fully exit

    if choice == "2":
        try:
            model = input("    Enter model name: ").strip()
        except (KeyboardInterrupt, EOFError):
            model = ""
        model = model or DEFAULT_MODEL  # empty input -> fall back to the default
    else:
        model = DEFAULT_MODEL  # "1", Enter, or any garbage -> default

    os.environ["TAP_MODEL"] = model  # pydantic Settings will re-read it
    _ENTERED_THIS_SESSION.add("TAP_MODEL")
    print(f"[i] Using model: {model}")


def _prompt_for_reply_language() -> None:
    """Prompt for the agent reply language, set it in os.environ for the current session."""
    print("[i] Choose the reply language for the agent:")
    print("    1) Auto (match the user's language)")
    print("    2) Vietnamese")
    print("    3) English")
    try:
        choice = input("    Select [1]: ").strip()
    except (KeyboardInterrupt, EOFError):
        choice = "1"

    language = REPLY_LANGUAGE_CHOICES.get(choice, "auto")  # Enter or garbage -> auto
    os.environ["TAP_LANGUAGE"] = language  # pydantic Settings will re-read it
    _ENTERED_THIS_SESSION.add("TAP_LANGUAGE")
    print(f"[i] Agent reply language: {language}")


def _config_sources(env_file: Path) -> dict[str, str]:
    """Where each setting's effective value comes from, keyed by env var name.

    Mirrors pydantic-settings precedence: env var > .env > field default.
    """
    dotenv = (
        {k.upper() for k in dotenv_values(env_file)} if env_file.is_file() else set()
    )
    sources: dict[str, str] = {}
    for field in Settings.model_fields:
        var = field.upper()
        if var in _ENTERED_THIS_SESSION:
            sources[var] = "entered this session"
        elif var in os.environ:
            sources[var] = "env var"
        elif var in dotenv:
            sources[var] = ".env"
        else:
            sources[var] = "default"
    return sources


def load_settings() -> Settings:
    """Load Settings; if the key is missing, prompt and retry. Print the key's tail + its source."""
    try:
        settings = Settings()
    except ValidationError:
        # No key anywhere -> most likely a repo without a .env: ask for the basics.
        _prompt_for_key()
        if "TAP_MODEL" not in os.environ:
            _prompt_for_model()
        if "TAP_LANGUAGE" not in os.environ:
            _prompt_for_reply_language()
        try:
            settings = Settings()  # retry after injecting the key
        except ValidationError as e:
            print("[!] Configuration still failed after entering the key:", file=sys.stderr)
            print(e, file=sys.stderr)
            sys.exit(1)

    key = settings.gemini_api_key
    source = _config_sources(Path.cwd() / ENV_FILE)["GEMINI_API_KEY"]
    print(f"[i] Using Gemini key ...{key[-4:]} (source: {source})")
    return settings


# ---------- wiring: approval policy, agent and harness ----------


def _pick_ask(prompt: str | None) -> Callable[[str], Decision]:
    """Choose how commands that need approval are handled in this run mode.

    One-shot (a prompt was given): refuse without asking, since no person may
    be there and stdin may be a pipe. REPL: ask in the terminal. The test is
    the same truthiness check as `if args.prompt:` in main, so an empty prompt
    picks the same mode in both places.
    """
    if prompt:
        return deny_non_interactive
    return ask_in_terminal


def build_agent_and_harness(
    session: Session,
    project_root: Path,
    settings: Settings | None = None,
    *, ask: Callable[[str], Decision],
) -> tuple[Agent, AgentHarness, PlanState]:
    """Wire the provider, tools, system prompt, agent and harness together.

    Loads settings via load_settings() when `settings` is None.
    `ask` has no default: every caller picks the approval policy on purpose
    (see _pick_ask), and the harness runs tools through
    make_permission_executor with it.
    Returns (agent, harness, plan_state) — the CLI needs the agent to load a past
    session on /resume, and plan_state to render /plan, rebuild it on /resume
    and empty it on /clear and /new.
    """

    if settings is None:
        settings = load_settings()

    provider = GeminiProvider(
        api_key=settings.gemini_api_key,
        model=settings.tap_model,
        thinking_budget=thinking_budget_from_level(settings.tap_thinking),
    )
    roots = skill_roots(project_root)
    skills = load_skills(roots)

    # The only PlanState of this run: PlanTool writes to it and the CLI gets the
    # same object back, so commands must change it in place, never replace it.
    plan_state = PlanState()
    tools = [
        # Only read is widened to the skill roots; write/edit are path-checked against
        # the project, bash just runs with cwd=project_root.
        ReadTool(project_root=project_root, extra_read_roots=roots),
        BashTool(project_root=project_root),
        WriteTool(project_root=project_root),
        EditTool(project_root=project_root),
        PlanTool(plan_state),
    ]
    registry = ToolRegistry(tools)
    system = build_system_prompt(
        tools,
        project_root=project_root,
        skills=skills,
        language=settings.tap_language,
    )

    agent = Agent(
        provider=provider,
        tools=tools,
        system=system,
        max_iterations=settings.tap_max_iterations,
        on_message=session.append,
    )
    harness = AgentHarness(
        agent=agent,
        tool_executor=make_permission_executor(registry.execute, ask),
    )
    return agent, harness, plan_state


# ---------- rendering: events and stored messages ----------


def _format_args(args: dict) -> str:
    """Format arguments concisely for CLI display."""
    if not args:
        return ""
    parts = []
    for k, v in args.items():
        if isinstance(v, str):
            s = v
            if len(s) > 50:
                s = s[:47] + "..."
            parts.append(f"{k}={s!r}")
        else:
            parts.append(f"{k}={v}")
    return ", ".join(parts)


def _render_repl_event(event: AgentEvent) -> None:
    """Render an event to stdout for REPL mode."""
    match event.type:
        case "loading":
            print("⟳ Loading...", flush=True)

        case "thought":
            dim, reset = "\033[2m", "\033[0m"
            for line in event.text.splitlines():
                print(f"{dim}  💭 {line}{reset}", flush=True)

        case "tool_call_start":
            args_str = _format_args(event.arguments)
            print(f"  → {event.tool_name}({args_str})", flush=True)

        case "tool_call_end":
            mark = "✓" if event.ok else "✗"
            status = "done" if event.ok else "failed"
            print(f"  {mark} {event.tool_name} {status}", flush=True)

        case "assistant_text":
            print(f"\n🤖 tap> {event.text}", flush=True)

        case "agent_finish":
            print("\n✨ Tap is finished!", flush=True)
            print(SEPARATOR, flush=True)

        case "agent_error":
            print(f"\n[!] {event.message}", flush=True)
            print(SEPARATOR, flush=True)


def _render_one_shot_event(event: AgentEvent) -> None:
    """Render an event to stderr for one-shot mode.

    stdout is kept for the final answer only (run_one_shot prints it at the end),
    so piping `tap "..."` into another program gets just that text.
    """
    match event.type:
        case "loading":
            pass

        case "thought":
            for line in event.text.splitlines():
                print(f"  💭 {line}", file=sys.stderr, flush=True)

        case "assistant_text":
            pass  # collected by run_one_shot, printed once at the end

        case "tool_call_start":
            args_str = _format_args(event.arguments)
            print(
                f"  → {event.tool_name}({args_str})",
                file=sys.stderr,
                flush=True,
            )

        case "tool_call_end":
            mark = "✓" if event.ok else "✗"
            print(
                f"  {mark} {event.tool_name}",
                file=sys.stderr,
                flush=True,
            )

        case "agent_error":
            print(f"[!] {event.message}", file=sys.stderr, flush=True)

        case "agent_finish":
            pass


def _render_message_for_show(msg) -> None:
    """Format one message for /show. Truncate tool output for brevity."""
    if msg.role == "user":
        print("💬 user")
        for line in msg.content.splitlines() or [""]:
            print(f"  {line}")
        print()

    elif msg.role == "assistant":
        # Assistant may have text, tool_calls, or both
        if msg.text:
            print("🤖 assistant")
            for line in msg.text.splitlines():
                print(f"  {line}")
            print()
        for call in msg.tool_calls:
            args_str = _format_args(call.arguments)
            print("🤖 assistant → tool_call")
            print(f"  {call.name}({args_str})")
            print()

    elif msg.role == "tool":
        mark = "✓" if msg.ok else "✗"
        print(f"🔧 tool: {msg.name} {mark}")
        lines = msg.content.splitlines()
        for line in lines[:TOOL_OUTPUT_MAX_LINES]:
            print(f"  {line}")
        if len(lines) > TOOL_OUTPUT_MAX_LINES:
            remaining = len(lines) - TOOL_OUTPUT_MAX_LINES
            print(f"  ... ({remaining} more lines, open the JSONL file to view the full output)")
        print()


# ---------- slash commands (in /help order) ----------


def _cmd_config(settings: Settings) -> None:
    """Print each setting's effective value and where it comes from (read-only)."""
    env_file = Path.cwd() / ENV_FILE
    sources = _config_sources(env_file)
    status = "found" if env_file.is_file() else "not found"
    print(f"Config file: {env_file} ({status})")
    for field in Settings.model_fields:
        var = field.upper()
        value = getattr(settings, field)
        if field == "gemini_api_key":
            value = f"...{value[-4:]}"  # never print the full key
        print(f"  {var:<20} {value!s:<24} ({sources[var]})")


def _cmd_sessions(store: SessionStore) -> None:
    """Print saved sessions as a table, most recently updated first."""
    summaries = store.list_sessions()
    if not summaries:
        print("(no sessions yet)")
        return
    print(f"{'ID':<20} {'Msgs':>5}  {'Updated':<20} First message")
    print("─" * SESSIONS_TABLE_WIDTH)
    for s in summaries:
        updated = s.updated_at.strftime("%Y-%m-%d %H:%M:%S")
        print(f"{s.id:<20} {s.message_count:>5}  {updated:<20} {s.first_user_message}")


def _cmd_show(
    session_id: str | None,
    store: SessionStore,
    current_session: Session,
) -> None:
    """Render a session to the terminal so the user can review its contents.

    Read-only: doesn't load into the transcript, doesn't change state. To keep
    chatting from a past session, use /resume. A malformed ID or a missing
    session prints an error instead of raising.
    """
    target_id = session_id or current_session.id
    # ValueError: malformed ID; FileNotFoundError: well-formed ID, no such file.
    # Each handler must return: an except block does not end the function, and
    # running on would read `messages`, which load never got to assign.
    try:
        messages = store.load(target_id)
    except ValueError as e:
        print(
            f"[!] {e}"
            "\nType '/sessions' to list saved sessions."
        )
        return
    except FileNotFoundError as e:
        print(
            f"[!] {e}"
            "\nType '/sessions' to list saved sessions."
        )
        return

    print(f"\n─── Session {target_id} ({len(messages)} messages) ───\n")

    if not messages:
        print("(empty session)\n")
        return

    for msg in messages:
        _render_message_for_show(msg)

    print(SEPARATOR)


def _cmd_resume(
    session_id: str,
    store: SessionStore,
    agent: Agent,
    plan_state: PlanState,
) -> Session | None:
    """Load a past session into the agent and keep appending to the same file.

    If the file ends mid-turn (tool calls without results), the missing results
    are added as "cancelled" and written to that file, so the next request is
    valid. The plan is rebuilt from the loaded messages, so /plan shows the plan
    of this session, not the one open before. Returns the Session handle for
    that file, or None if the ID is malformed or no such session exists; then an
    error is printed and the agent and plan are left as they were.
    """
    # ValueError: malformed ID; FileNotFoundError: well-formed ID, no such file.
    # Each handler must return before load_messages, so a failed /resume leaves
    # the agent's transcript, its on_message target and the plan unchanged.
    try:
        messages = store.load(session_id)
        new_session_handle = store.open_existing(session_id)
    except ValueError as e:
        print(
            f"[!] {e}"
            "\nType '/sessions' to list saved sessions."
        )
        return None
    except FileNotFoundError as e:
        print(
            f"[!] {e}"
            "\nType '/sessions' to list saved sessions."
        )
        return None

    agent.load_messages(messages)
    agent.set_on_message(new_session_handle.append)
    # The file may end mid-turn: if tap was killed while a tool ran (terminal
    # closed, machine off), the harness's `finally` never ran, so some tool calls
    # have no result and the next request would be rejected.
    # Order matters: repair AFTER set_on_message, so the results are written to
    # this file. Before it, they would go to the previous session's file and this
    # one would stay broken (test_resume_writes_repair_to_resumed_file_not_previous_session).
    agent.cancel_pending_tool_calls()
    # PlanState is not saved with the session, so rebuild it from the transcript.
    # A session without a successful update_plan gives an empty plan, which also
    # drops the plan of the session open before.
    plan_state.set_steps(plan_steps_from_messages(agent.messages))
    # load_messages copied `messages`, so the repair grew only agent.messages and
    # the difference is the number of results it added.
    repaired = len(agent.messages) - len(messages)

    print(f"[Resumed session {session_id} — {len(messages)} messages loaded]")
    if repaired:
        print(f"[Repaired {repaired} unanswered tool call(s): marked as cancelled]")
    print()
    return new_session_handle


def _cmd_new(store: SessionStore, agent: Agent, plan_state: PlanState) -> Session:
    """End the current session and start a new one, with an empty transcript and
    an empty plan. Used by both /new and /clear; the old file is kept.

    store.new_session() runs first because it can raise RuntimeError: if it
    does, nothing has been reset yet, so the REPL keeps the old session as it was.
    """
    new_session = store.new_session()
    agent.reset()
    plan_state.clear()
    agent.set_on_message(new_session.append)
    print(f"[New session started: {new_session.id}]\n")
    return new_session


# ---------- run modes ----------


def run_repl(
    agent: Agent,
    harness: AgentHarness,
    store: SessionStore,
    current_session: Session,
    plan_state: PlanState,
    settings: Settings,
) -> None:
    """Interactive REPL mode with slash commands.

    current_session is reassigned by /resume, /clear and /new, so it always
    names the file the agent is appending to; /show with no ID shows that file.
    """
    print("tap — mini coding agent")
    print(f"Session: {current_session.id}")
    print("/help for commands, /exit or Ctrl-D to quit.\n")

    while True:
        try:
            line = input("💬 user> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n👋 Bye! See you next time.")
            break

        if not line:
            continue

        # Slash commands
        if line in {"/exit", "/quit"}:
            print("👋 Bye! See you next time.")
            break

        if line == "/help":
            print(HELP_TEXT)
            continue

        if line == "/config":
            _cmd_config(settings)
            print()
            continue

        if line == "/plan":
            print(plan_state.render(), "\n")
            continue

        if line == "/sessions":
            _cmd_sessions(store)
            print()
            continue

        # Commands that take an argument: split first, then compare the whole first
        # word. line.startswith("/show") would also match "/showabc" and run /show
        # with no argument. parts[0] always exists: line is stripped and non-empty.
        parts = line.split(maxsplit=1)
        if parts[0] == "/resume":
            if len(parts) < 2:
                print("Usage: /resume <session_id>\n")
                continue
            new_handle = _cmd_resume(parts[1].strip(), store, agent, plan_state)
            if new_handle is not None:
                current_session = new_handle
            continue
        if parts[0] == "/show":
            target_id = parts[1].strip() if len(parts) > 1 else None
            _cmd_show(target_id, store, current_session)
            continue

        # /clear is /new: both start a new session file and keep the old one, so
        # /resume of the old session still loads what was said before.
        # _cmd_new raises RuntimeError if no free session ID could be drawn; then
        # current_session is not reassigned and the REPL goes on with the old one.
        if line in {"/clear", "/new"}:
            try:
                current_session = _cmd_new(store, agent, plan_state)
            except RuntimeError as e:
                print(f"[!] {e}\n")
            continue

        if line.startswith("/"):
            print(f"[!] Unknown command: {line}. Type /help to see the list.\n")
            continue

        # Regular chat
        try:
            for event in harness.chat(line):
                _render_repl_event(event)
                # After the plan updates, print the checklist for the user to see.
                if (
                    event.type == "tool_call_end"
                    and event.tool_name == "update_plan"
                    and event.ok
                ):
                    print(plan_state.render(), flush=True)
        except KeyboardInterrupt:
            # Ctrl+C mid-run: cancel the current run, but do NOT exit tap.
            # The transcript keeps whatever was appended up to now (the session file
            # is append-only, so it isn't corrupted), and the harness's `finally` has
            # already answered any unfinished tool calls as "cancelled", so the user
            # can type again right away.
            print(
                "\n[!] Cancelled the current run (Ctrl+C). Continue typing or use /exit to quit.",
                flush=True,
            )
        except Exception as e:
            print(
                f"\n[!] Error while calling the agent: {type(e).__name__}: {e}",
                file=sys.stderr,
                flush=True,
            )

        print()  # blank line separator


def run_one_shot(harness: AgentHarness, prompt: str) -> int:
    """1-shot mode: final text -> stdout, tool activity -> stderr."""
    final_texts: list[str] = []
    had_error = False

    for event in harness.chat(prompt):
        _render_one_shot_event(event)
        if event.type == "assistant_text":
            final_texts.append(event.text)
        elif event.type == "agent_error":
            had_error = True

    if final_texts:
        print(final_texts[-1], flush=True)

    return 1 if had_error else 0


# ---------- entry point ----------


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="tap",
        description="A mini coding agent for the terminal.",
    )
    parser.add_argument(
        "prompt",
        nargs="?",
        help="One-shot prompt. Leave empty to open the interactive REPL.",
    )
    parser.add_argument(
        "--session-dir",
        type=Path,
        default=Path.cwd() / ".tap-sessions",
        help="Directory for storing sessions (default: ./.tap-sessions in the project)",
    )
    args = parser.parse_args()

    settings = load_settings()

    project_root = Path.cwd()
    store = SessionStore(session_dir=args.session_dir)
    current_session = store.new_session()

    ask = _pick_ask(args.prompt)
    agent, harness, plan_state = build_agent_and_harness(
        session=current_session,
        project_root=project_root,
        settings=settings,
        ask=ask
    )

    if args.prompt:
        try:
            exit_code = run_one_shot(harness, args.prompt)
        except Exception as e:
            print(f"[!] Error: {type(e).__name__}: {e}", file=sys.stderr)
            sys.exit(1)
        sys.exit(exit_code)
    else:
        run_repl(agent, harness, store, current_session, plan_state, settings)


if __name__ == "__main__":
    main()
