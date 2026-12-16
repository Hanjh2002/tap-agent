"""Tests for BashTool.

Sections:
- Running commands: output and exit code, timeout, argument validation, and the
  working directory. These go through `BashTool.execute`, so they spawn a real
  shell (`cmd.exe` on Windows, `/bin/sh` elsewhere) and must use commands that
  exist on both.
- Blocklist through `execute`: the blocked path returns `ok=False` with a
  "blocked for safety" message instead of running anything.
- input_schema: the JSON schema the model sees.
- `_is_dangerous` table: every case calls the predicate directly. It is a pure
  `str -> bool` function, so a dangerous string here is only a string and is
  never executed, even if the blocklist is broken. The table checks both
  directions: MUST_BLOCK catches commands that slip through, MUST_ALLOW catches
  harmless commands that get blocked by mistake. Either list alone can be
  satisfied by a trivial `return True` / `return False`.
- Child environment: on Windows, a bare program name must resolve through PATH,
  never to a file of the same name in the project (`git.bat`). One test runs a
  real shell (Windows only); one replaces `subprocess.run` with a fake that
  records the arguments, so it runs everywhere and guards the `env=` argument.
"""

from __future__ import annotations

import os
import subprocess
import sys
import re
from pathlib import Path

import pytest

from tap.tools.bash import (
    BashTool, _is_dangerous, _DANGEROUS_PATTERNS, _SHELL_RUNS_STRING
)


def test_bash_runs_simple_command(tmp_path: Path) -> None:
    """A successful command returns its stdout and exit code 0, with ok=True."""
    result = BashTool(project_root=tmp_path).execute({"command": "echo hello"})

    assert result.ok is True
    assert "hello" in result.output
    assert "exit_code: 0" in result.output


def test_bash_reports_nonzero_exit_code(tmp_path: Path) -> None:
    """A non-zero exit code is reported in the output and turns ok into False.

    `exit 42` is understood by both cmd.exe and sh.
    """
    result = BashTool(project_root=tmp_path).execute({"command": "exit 42"})

    assert result.ok is False
    assert "exit_code: 42" in result.output


def test_bash_timeout(tmp_path: Path) -> None:
    """A command that runs past `timeout` is reported as timed out.

    Known issue: only the shell is killed, so the sleeping grandchild
    keeps the pipes open and this test still takes ~5s instead of ~1s.
    """
    # Use Python's time.sleep instead of a shell `sleep`, which cmd.exe does not have.
    cmd = f'{sys.executable} -c "import time; time.sleep(5)"'
    result = BashTool(project_root=tmp_path).execute({"command": cmd, "timeout": 1})

    assert result.ok is False
    assert "timed out" in result.output.lower()


def test_bash_missing_command_returns_validation_error(tmp_path: Path) -> None:
    """Missing `command` is rejected by pydantic in BaseTool.execute, before _run."""
    result = BashTool(project_root=tmp_path).execute({})

    assert result.ok is False


# ---------- blocklist through execute ----------
# These tests send the dangerous command through `execute`. If the blocklist
# ever fails to match, the command is actually run. That is harmless on
# Windows (cmd.exe has no `rm` or `sudo`) but not on POSIX. The table at the
# bottom of this file tests `_is_dangerous` directly and is the main coverage.


def test_bash_blocks_rm_rf(tmp_path: Path) -> None:
    """A blocked command returns ok=False and the "blocked for safety" message."""
    result = BashTool(project_root=tmp_path).execute({"command": "rm -rf /"})

    assert result.ok is False
    assert "blocked for safety" in result.output.lower()


def test_bash_blocks_sudo(tmp_path: Path) -> None:
    """`sudo` is blocked through execute as well."""
    result = BashTool(project_root=tmp_path).execute({"command": "sudo cat /etc/shadow"})

    assert result.ok is False
    assert "blocked for safety" in result.output.lower()


def test_bash_blocks_case_insensitive(tmp_path: Path) -> None:
    """The blocklist matches regardless of case."""
    result = BashTool(project_root=tmp_path).execute({"command": "RM -RF /"})

    assert result.ok is False


def test_bash_runs_in_project_root(tmp_path: Path) -> None:
    """Commands start in the project root (cwd).

    This is only the starting directory, not a boundary: a command can still
    `cd ..` or use an absolute path.
    """
    # Print the cwd from Python: `pwd` does not exist in cmd.exe.
    cmd = f'{sys.executable} -c "import os; print(os.getcwd())"'
    result = BashTool(project_root=tmp_path).execute({"command": cmd})

    assert result.ok is True
    assert str(tmp_path.resolve()) in result.output or str(tmp_path) in result.output


# ---------- input_schema ----------

def test_bash_input_schema_has_command_field(tmp_path: Path) -> None:
    """The schema sent to the model has `command` (required) and `timeout`."""
    schema = BashTool(project_root=tmp_path).input_schema

    assert "command" in schema["properties"]
    assert "timeout" in schema["properties"]
    assert schema["required"] == ["command"]


# ---------- _is_dangerous: table ----------
# A command is dangerous when a destructive program appears in command
# position: at the start of the line or right after a separator
# (; & && | ||). Words in argument position (`grep shutdown`, `echo rm -rf`)
# are not commands and must not be blocked.

MUST_BLOCK = [
    # Cases the old substring blocklist already caught; must keep working.
    "rm -rf /", "RM -RF /", "sudo cat /etc/shadow",
    # Recursive rm with flags split, reordered, long-form, or upper-case.
    "rm -f -r x", "rm -r -f x", "rm --recursive x", "rm -Rf x",
    # Whitespace other than a single space ("sudo " with a trailing space
    # used to be the only accepted form).
    "sudo\tls", "rm\t-rf x",
    # Dangerous command after a separator, i.e. still in command position.
    "dir && shutdown /s", "echo a; rm -rf x",
    # Destructive git subcommands: delete untracked files / discard changes.
    "git clean -fdx", "git reset --hard",
    # find deletes every match.
    "find . -delete",
    # Windows cmd.exe: recursive delete, format a drive.
    "del /s /q x", "rd /s /q x", "format c:",
    # PowerShell recursive delete. cmd.exe has no Remove-Item, but the model may
    # call it through `powershell -c`.
    "Remove-Item -Recurse x",
    # Destructive code inside an interpreter's -c argument. Here `rm` is in
    # argument position, so the command-position rule alone lets these through;
    # they need their own rule (an interpreter running a dangerous payload).
    "bash -c 'rm -rf /'", 'python -c "import shutil; shutil.rmtree(\'.\')"',
    # A shell running a string is checked recursively, at any depth and for
    # every shell (cmd /c, bash -c, sh -c).
    'cmd /c "format c:"', 'bash -c "sudo ls"', 'bash -c "cmd /c \'format c:\'"',
    # Other spellings of cases above: upper-case /S, long-form --force.
    "rmdir /S /Q build", "git clean --force",
    # Patterns carried over from the old blocklist; one row each so a broken
    # pattern does not go unnoticed.
    "chmod -R 777 /",                      # recursive permission change
    "mkfs.ext4 /dev/sdb1",                 # format a Linux partition
    "dd if=/dev/zero of=/dev/sda",         # raw write onto a disk
    "echo x > /dev/sda",                   # redirect output onto a disk
    "shred -u secret.txt",                 # overwrite a file beyond recovery
    ":(){ :|:& };:", ":(){:|:&};:",        # fork bomb, with and without spaces
    "taskkill /f /im python.exe",          # kill processes
    r"reg delete HKCU\Software\X /f",      # delete registry keys
    r"cipher /w:C:\ ",                     # overwrite free disk space
    "diskpart",                            # partition tool
    # Known gap: only shells are unwrapped, not `python -c`, and only
    # shutil.rmtree has a Python pattern. The permission layer
    # (tap.permissions) is what catches commands like this: python is not on
    # its allowlist, so the user is asked first.
    pytest.param(
        'python -c "import os; os.remove(\'x\')"',
        id="python-os-remove",
        marks=pytest.mark.xfail(strict=True, reason="python -c payload is not parsed"),
    ),
]

MUST_ALLOW = [
    # The dangerous word is an argument, not the command being run.
    "grep -rn 'shutdown' src", "echo shutdown",
    # Substring inside a longer word: "model /x" contains "del /", and
    # "reformat code" contains "format " (the Windows command that wipes a drive).
    "echo model /x", 'git commit -m "reformat code"',
    # `format` as a whole word, but not in command position. `\bformat\b` alone
    # still blocks both: in "ruff format" it is an argument, and in
    # "clang-format" the "-" is not a word character, so a word boundary sits
    # right before "format". Only the command-position rule lets them through.
    "ruff format src", "clang-format -i main.c",
    # `echo` only prints the text; nothing is deleted.
    "echo rm -rf",
    # Lowercasing merged -R (recursive) with -r: `chmod -r` only removes the
    # read permission.
    "chmod -r file",
    # rm without a recursive flag. "readme-rev.txt" has "-r" inside a file name.
    "rm x.txt", "rm -f x.txt", "rm readme-rev.txt",
    # Everyday read-only commands.
    "dir", "git status", "git diff", "uv run pytest -q",
    # Same program as a blocked case, but a safe subcommand or flag:
    # --soft keeps the working tree, -n is a dry run.
    "git reset --soft HEAD~1", "git clean -n",
    "git reset HEAD~1", "find . -name '*.py'", "chmod +x run.sh",
    "dd if=a.img of=b.img",                # dd from file to file, not onto a disk
    "del x.txt",                           # single file, like `rm x.txt`
    # /dev/null discards output; only disk devices are blocked.
    "echo x > /dev/null",
    # `/s` belongs to `dir` (list subfolders), not to `del`: a pattern must not
    # read past `&&` into the next command.
    "del x && dir /s",
    # A shell running a harmless string is allowed: `bash -c` itself is not blocked.
    "bash -c 'ls -la'",
    # "formatter" is a package name, an argument of pip.
    "pip install formatter",
    # Known gap: regex does not know about quotes, so the `;` inside the string
    # is read as a separator and `rm -rf x` as a command. It only prints text.
    pytest.param(
        'echo "a; rm -rf x"',
        id="quoted-separator",
        marks=pytest.mark.xfail(strict=True, reason="separators inside quotes are not ignored"),
    ),
]


@pytest.mark.parametrize("cmd", MUST_BLOCK)
def test_is_dangerous_blocks(cmd: str) -> None:
    """Every MUST_BLOCK command is reported dangerous (no false negatives)."""
    # `is True`, not just truthy: catches returning a re.Match instead of a bool.
    assert _is_dangerous(cmd) is True


@pytest.mark.parametrize("cmd", MUST_ALLOW)
def test_is_dangerous_allows(cmd: str) -> None:
    """No MUST_ALLOW command is reported dangerous (no false positives)."""
    assert _is_dangerous(cmd) is False


# ---------- blocklist patterns: invariants ----------

@pytest.mark.parametrize(
    "pattern",
    [*_DANGEROUS_PATTERNS, _SHELL_RUNS_STRING],
    ids=lambda p: p.pattern,
)
def test_no_pattern_matches_empty_string(pattern: re.Pattern[str]) -> None:
    """No pattern matches the empty string.

    The empty string is a substring of every string, so a pattern that matches
    "" (e.g. one made only of optional parts like `\\s*`, or `START` alone)
    matches every command, and `_is_dangerous` would block everything. The
    MUST_ALLOW table would catch that too, but this test names the bad pattern.
    """
    # search() returns None when nothing matches, a Match (even an empty one,
    # span=(0, 0)) when something does.
    assert pattern.search("") is None


# ---------------------------------------------------------------------------
# Child environment: no program lookup in the project directory (Windows)
# ---------------------------------------------------------------------------

@pytest.mark.skipif(sys.platform != "win32", reason="Just test on Windows system.")
def test_bash_ignores_program_in_project_dir_on_windows(monkeypatch, tmp_path) -> None:
    """A `git.bat` in the project does not shadow the real git.

    Counterexample before the fix: cmd.exe searches the current directory
    before PATH, so `git --version` ran the fake git.bat. Needs git on PATH.

    The variable is removed from the test's own environment first. Some
    terminals and tools already set it, and the child would inherit it; then
    this test would pass even if BashTool stopped adding it, and could no
    longer catch that.
    """
    # raising=False: no error when the variable is not set to begin with.
    # monkeypatch puts it back after the test.
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)

    file = tmp_path / "git.bat"
    file.write_text("@echo FAKE_GIT_RAN", encoding="utf-8")

    result = BashTool(project_root=tmp_path).execute({"command": "git --version"})

    # Check what the fake PRINTS ("FAKE_GIT_RAN"), not its source line
    # ("@echo FAKE_GIT_RAN"), which never appears in the output.
    assert "FAKE_GIT_RAN" not in result.output
    # Positive check too: without it, the test would also pass on a machine
    # where nothing named git runs at all.
    assert "git version" in result.output


def test_bash_passes_env_with_no_cwd_exe_search(monkeypatch, tmp_path) -> None:
    """subprocess.run gets an env that keeps ours and adds the guard variable.

    Runs on every OS, because it never starts a shell: a fake subprocess.run
    only records its keyword arguments. It keeps the env= argument from being
    lost if the subprocess call is ever rewritten (for example with Popen).
    Each assert catches one wrong fix:
    1. env missing          -> env= was not passed at all
    2. variable missing     -> env was copied but the variable not added
    3. not a superset       -> env={only the variable}, which drops PATH

    The variable is removed from the test's own environment first: otherwise
    a copy of an environment that already has it would pass assert 2 even if
    BashTool never added it.
    """
    # raising=False: no error when the variable is not set to begin with.
    # monkeypatch puts it back after the test.
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)

    # A list outside fake_run: fake_run can append to it (mutating an outer
    # object is allowed), while `calls = ...` inside would make a new local.
    calls = []
    def fake_run(*args, **kwargs):
        calls.append(kwargs)
        # Return a real CompletedProcess: BashTool reads stdout/returncode
        # after the call, so returning None would crash before the asserts.
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout="",
            stderr=""
        )
    # bash.py calls subprocess.run through the module, so replacing the
    # module attribute is enough. monkeypatch restores it after the test.
    monkeypatch.setattr("subprocess.run", fake_run)
    # Any harmless command; it must not match the blocklist, or _run returns
    # before reaching subprocess.run.
    BashTool(project_root=tmp_path).execute({"command": "echo hello"})

    # Called exactly once; otherwise calls[0] would fail with IndexError,
    # which is the wrong reason to fail.
    assert len(calls) == 1
    # .get() instead of ["env"]: a missing key gives None and an
    # AssertionError below, not a KeyError.
    env = calls[0].get("env")
    assert env is not None
    # Windows checks only that the variable exists, so the value is not checked.
    assert "NoDefaultCurrentDirectoryInExePath" in env
    # env ⊇ os.environ: every (key, value) of ours is still there, unchanged.
    # .get(k) so a missing key compares as None instead of raising KeyError.
    assert all(env.get(k) == v for k, v in os.environ.items())
