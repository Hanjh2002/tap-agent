"""Permission layer in front of the bash tool: block, allow, or ask the user.

Every bash command the model wants to run falls into exactly one class:

- "block": it matches the blocklist of `tap.tools.bash`. Refused, no question.
- "allow": a plain read-only command on a short allowlist. Runs, no question.
- "ask":   anything else. The user is asked first.

Why an allowlist and not only a blocklist: neither dangerous nor safe
commands can be listed in full. A blocklist that misses a dangerous command
lets it run without asking (the error falls on the unsafe side). An
allowlist that misses a safe command only asks one question too many (the
error falls on the safe side). Asking about every command would train the
user to answer "y" without reading.

The layer wraps the tool executor the Harness already takes, so neither the
Agent nor the Harness changes. Each run mode passes its own `ask`: the REPL
uses `ask_in_terminal`; one-shot mode uses `deny_non_interactive`, which
refuses everything that needs asking, because no person may be there to
answer (stdin can be a pipe or a file).
"""

from __future__ import annotations

from collections.abc import Callable
import sys
import enum

from tap.harness import ToolExecutor
from tap.tools.bash import _is_dangerous
from tap.tools.base import ToolResult

# Printed under a command that had to be escaped, in words a user who does
# not know shell syntax can still act on.
HIDDEN_CHARS_WARNING = "Warning: this command contains hidden characters. If unsure, answer N."

# Printed by deny_non_interactive under a command that was not run. It says
# "not run", never "blocked": in this module "blocked" means the blocklist
# matched, while this command may be harmless and only lacked an answer.
ONE_SHOT_DENIED_NOTE = (
    "Not run: this command needs the user's approval, and one-shot mode\n"
    "cannot ask (no one may be there to answer).\n"
    "To approve it yourself, run `tap` with no prompt to open the REPL,\n"
    "then ask for the same task again."
)

# The reason sent to the model when a command was refused, one per Decision.
# Each names one reason only: a message naming both leaves the model guessing
# which is true, and it may then tell the user something false. Tests compare
# with these constants, so the wording can change without breaking them.
USER_DECLINED_NOTE = (
    "The user was shown a confirmation prompt in the terminal and did not "
    "approve it. This is their choice, not an error."
)
CANNOT_ASK_NOTE = "One-shot mode cannot ask the user."

# Characters that make one line do more than one thing: chain commands
# (& | ;), redirect to or from files (< >), or run a command inside another
# ($ for $(...), the backtick for `...`). Any of them means "ask", even if
# the line starts with an allowed command. Every item is a single character,
# so "in" finds it anywhere in the command.
SHELL_SPECIAL_CHARS = ("&", "|", ";", "<", ">", "$", "`")

# Read-only commands that run without asking, as tuples of leading tokens.
# Matching is by whole token, so "lsof" does not match ("ls",). Left out on
# purpose: pytest (runs conftest.py and test files, which `write` can create
# without asking), cat/type/head/grep (can read files outside the project
# and send them to the model), tree (`tree -o` writes a file on Linux), find
# (-exec), git branch/remote (only safe with no arguments).
ALLOWED_COMMANDS = (
    ("ls",),
    ("dir",),
    ("pwd",),
    ("git", "status"),
    ("git", "diff"),
    ("git", "log"),
    ("git", "show"),
)


class Decision(enum.Enum):
    """What an `ask` policy answers about one command.

    - APPROVED: a person was asked and said yes. The only value that runs it.
    - DECLINED: a person was asked and said no (or gave no answer at the prompt).
    - UNAVAILABLE: no one could be asked, as in one-shot mode.

    Compare with `is`, never by truthiness: every member is truthy.
    """
    APPROVED = enum.auto()
    DECLINED = enum.auto()
    UNAVAILABLE = enum.auto() 


def _is_allowed(command: str) -> bool:
    """Return True if `command` is one plain read-only command on the allowlist.

    Each check below rules out one way to slip past a prefix match:
    - not printable: a newline separates two commands, and control
      characters can hide text on screen.
    - a shell special character: `ls && python x.py`, `ls > main.py`,
      `ls $(whoami)`.
    - no tokens: an empty or blank command.
    - a token starting with --output: `git diff --output=x.py` writes a file.
      This also covers the form with a space, `git diff --output x.py`.
    Only then are the leading tokens compared with ALLOWED_COMMANDS.
    """
    tokens = command.split()

    if not command.isprintable():
        return False

    if any(ch in command for ch in SHELL_SPECIAL_CHARS):
        return False

    if not tokens:
        return False

    if any(part.startswith("--output") for part in tokens):
        return False

    # tokens[:n] is a list and entry is a tuple; a list never equals a tuple,
    # so the slice is turned into a tuple first. A slice longer than the list
    # is safe: "git" alone gives ("git",), which matches no two-token entry.
    for entry in ALLOWED_COMMANDS:
        if tuple(tokens[:len(entry)]) == entry:
            return True

    return False


def classify(command: str) -> str:
    """Sort a bash command into "block", "allow" or "ask".

    The order of the checks is the point. The blocklist comes first, so a
    command that starts with an allowed one but hides a dangerous part
    (`ls && rm -rf x`) is still blocked. "ask" is the default, so anything
    the two lists do not cover falls on the safe side.

    Invariant (tested): if bash would block a command, so does classify.
    """
    if _is_dangerous(command):
        return "block"

    if _is_allowed(command):
        return "allow"

    return "ask"


def make_permission_executor(inner: ToolExecutor, ask: Callable[[str], Decision]) -> ToolExecutor:
    """Wrap a tool executor so that bash commands go through `classify` first.

    Args:
        inner: the executor that really runs tools (`ToolRegistry.execute`).
        ask: called with the full command when it needs approval; returns a
            Decision. Only Decision.APPROVED runs the command; any other
            value, even one outside Decision, refuses it, and the model is
            told the reason. It may raise KeyboardInterrupt (Ctrl+C), which is
            deliberately not caught: Ctrl+C stops the whole turn, while "n"
            only refuses this one command. The Harness `finally` then repairs
            the transcript.

    Returns:
        An executor with the same signature as `inner`, so the Harness can
        use it unchanged. Like `inner`, it never raises for bad input: every
        refusal is a ToolResult(ok=False) the model can read.
    """
    def execute(name: str, args: dict) -> ToolResult:
        # Only bash is guarded for now; other tools pass through unchecked.
        # Known gap: write/edit can still create files without asking.
        if name != "bash":
            return inner(name, args)

        # The arguments come from the model and may be malformed. That is not
        # a command to judge: BashTool validates its arguments before running
        # anything and returns a clear error, so hand them over unchanged.
        command = args.get("command")
        if not isinstance(command, str):
            return inner(name, args)

        verdict = classify(command)

        if verdict == "block":
            return ToolResult(
                output=(
                    f"Command blocked for safety: {command!r}. "
                    "It matches a dangerous operation (recursive delete, disk "
                    "format, hard reset, ...) and was not run. Do not try "
                    "another way to do the same thing. If it is really needed, "
                    "explain why to the user and ask them to run it themselves."
                ),
                ok=False,
            )
        elif verdict == "allow":
            return inner(name, args)
        else:
            # "ask", and also any unexpected verdict: when unsure, ask.
            # The full command is passed, never a shortened one, so the user
            # approves exactly what will run.
            decision = ask(command)
            # The only path that runs an asked-about command: an identity
            # check, so no other value can pass, however truthy.
            if decision is Decision.APPROVED:
                return inner(name, args)

            # From here on only the wording is chosen. An unknown value gets
            # no reason rather than a guessed one.
            match decision:
                case Decision.DECLINED:
                    reason = USER_DECLINED_NOTE
                case Decision.UNAVAILABLE:
                    reason = CANNOT_ASK_NOTE
                case _:
                    reason = ""

            return ToolResult(
                output=(
                    f"Command: {command!r} was not approved. {reason} "
                    "It was not run. Do not run it again, and do not run "
                    "a variant of it. If you still need it, tell the user "
                    "in plain words what it does and why, then wait for "
                    "their reply."
                ),
                ok=False,
            )

    return execute


def _display(command: str) -> str:
    """Return `command` as it should be shown to the user.

    The one display rule shared by every place that shows a command, so what
    the user sees is the real command:
    - Only printable characters: returned unchanged. repr() would double
      every backslash in a Windows path, so the user would not see the path
      as typed.
    - Any character that is not printable (carriage return, backspace, ANSI
      escape codes, invisible Unicode): returned as repr(). The terminal
      would otherwise execute those characters instead of drawing them, and
      could show "ls" while something else runs.

    It only builds the text and prints nothing. Whether to add a warning is
    up to each caller: ask_in_terminal prints HIDDEN_CHARS_WARNING, while
    deny_non_interactive asks no question, so "answer N" would not fit.
    """
    return command if command.isprintable() else repr(command)


def ask_in_terminal(command: str) -> Decision:
    """Show the command in the terminal and ask the user to approve it.

    Used by the REPL. What the user sees must be what will run:
    - The whole command is printed with print(), not shortened, and not only
      as the input() prompt.
    - A command with characters that are not printable (carriage return,
      backspace, ANSI escape codes, invisible Unicode) is shown with repr().
      The terminal would otherwise execute those characters instead of
      drawing them, and could show "ls" while something else runs.
      HIDDEN_CHARS_WARNING is printed below it. A clean command is shown as
      typed, because repr() would double every backslash in a Windows path.

    Returns:
        Decision.APPROVED only for "y" or "yes" (any case, surrounding spaces
        ignored). Everything else is Decision.DECLINED, including a bare Enter
        (the N in [y/N]) and end of input (Ctrl+Z / Ctrl+D): in the REPL a
        person is there, so it is a refusal, not UNAVAILABLE.

    Raises:
        KeyboardInterrupt: Ctrl+C is not caught, so the REPL can cancel the
            whole turn.
    """
    italic = "\033[3m"
    reset = "\033[0m"

    shown = _display(command)
    print(
        f"\n[tap] The model wants to run a shell command:\n"
        f"      `{italic}{shown}{reset}`\n"
    )
    if not command.isprintable():
        print(f"⚠ {HIDDEN_CHARS_WARNING}")

    try:
        answer = input("Please enter [y/N]: ")
    except EOFError:
        print("(no answer, not running)")
        return Decision.DECLINED

    return Decision.APPROVED if answer.strip().lower() in {"y", "yes"} else Decision.DECLINED


def deny_non_interactive(command: str) -> Decision:
    """Refuse a command that needs approval, for one-shot mode (`tap "..."`).

    The `ask` policy used when no person may be there to answer. It never
    reads stdin; this is the invariant, not a detail. In one-shot mode stdin
    can be a pipe or a file, so with `echo y | tap "..."` a "y" read from
    stdin would be data, not a person agreeing. Reading stdin could also
    hang in CI, where nobody types.

    It always refuses, so a mistake falls on the safe side, as with the
    allowlist. The command (shown through _display) and ONE_SHOT_DENIED_NOTE
    go to stderr: one-shot mode keeps stdout for the final answer only, so
    `tap "..." > out.txt` stays clean. Without the notice the user would
    only see "✗ bash" and not know why, or that the REPL can run it.

    Returns:
        Always Decision.UNAVAILABLE: nobody was asked, so the model must not
        be told that the user declined.
    """
    shown = _display(command)
    print(
        f"\n[tap] The command: `{shown}`\n"
        f"⚠ {ONE_SHOT_DENIED_NOTE}\n",
        file=sys.stderr
    )
    return Decision.UNAVAILABLE
