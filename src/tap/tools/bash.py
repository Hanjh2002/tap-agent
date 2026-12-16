"""Bash tool — runs shell commands, starting in project_root.

- Starts in project_root (not the Python process's cwd). This is only the working
  directory, not a boundary: a command can still `cd ..` or use absolute paths.
- Blocks common destructive commands (rm -r, sudo, format, git reset --hard, ...).
  Patterns are regexes matched in command position (start of the line or right
  after ; & && | ||), so a word used as an argument (`grep shutdown`,
  `ruff format`) is not blocked. A shell running a string (`bash -c '...'`,
  `cmd /c "..."`) is unwrapped and its string checked too.
- The blocklist is a basic safety net against mistakes, not a sandbox: there are
  endless ways to write the same action (python -c, base64, scripts, ...), and
  regexes cannot parse shell quoting.
- The child process gets `NoDefaultCurrentDirectoryInExePath` in its
  environment, so on Windows a bare program name (`git`) is looked up on PATH
  only, never in the project directory. See `_run` for why.
"""

from __future__ import annotations

import subprocess
import re
import os
from pathlib import Path

from pydantic import BaseModel, Field

from tap.tools.base import BaseTool, ToolResult

# Command position: start of the line, or right after a separator (; & && | ||)
# or a newline.
START = r"(?:^|[;&|\n])\s*"
# The rest of the current simple command: never crosses a separator into the
# next one, so in `del x && dir /s` the `/s` is not read as a flag of `del`.
SEG = r"[^;&|\n]*"

_I = re.IGNORECASE

# Dangerous commands. Most patterns only match in command position (START), so
# a word used as an argument (`grep shutdown`, `echo rm -rf`, `ruff format`) is
# not blocked. Not aiming to be exhaustive, just blocking the most common ones.
_DANGEROUS_PATTERNS: tuple[re.Pattern[str], ...] = (
    # --- Unix ---
    # rm with a recursive flag in any position: -r, -rf, -fr, -f -r, -R, --recursive.
    re.compile(START + r"rm\s+(?:-\S+\s+)*(?:-[a-z]*r[a-z]*|--recursive)\b", _I),
    # Run as root.
    re.compile(START + r"sudo\b", _I),
    # Power off / reboot (also the Windows command).
    re.compile(START + r"shutdown\b", _I),
    # Recursive permission change. Case-sensitive on purpose: -R is recursive,
    # `chmod -r file` only removes the read permission.
    re.compile(START + r"chmod\s+(?:-\S+\s+)*-[a-zA-Z]*R"),
    # Create a filesystem (format a partition): mkfs, mkfs.ext4, ...
    re.compile(START + r"mkfs\b", _I),
    # Raw copy onto a device. `dd if=a.img of=b.img` (file to file) is allowed.
    re.compile(START + r"dd\b" + SEG + r"\bof=/dev/"),
    # Redirect output onto a disk device. `> /dev/null` (discard output) is allowed.
    re.compile(r">\s*/dev/(?:sd|hd|nvme|disk|mmcblk)"),
    # Overwrite a file so it cannot be recovered.
    re.compile(START + r"shred\b"),
    # Fork bomb `:(){ :|:& };:`, with or without spaces. Matched anywhere.
    re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"),
    # Delete every file that find matches.
    re.compile(START + r"find\b" + SEG + r"\s-delete\b"),
    # --- git ---
    # Delete untracked files (they have no copy to restore). `git clean -n` (dry run) is allowed.
    re.compile(START + r"git\s+clean\b" + SEG + r"\s(?:-[a-zA-Z]*f|--force)"),
    # Throw away uncommitted changes. `--soft` and plain `git reset` are allowed.
    re.compile(START + r"git\s+reset\b" + SEG + r"\s--hard\b"),
    # --- Windows (cmd.exe / PowerShell) ---
    # Format a drive. `ruff format`, `clang-format` are not in command position.
    re.compile(START + r"format\b", _I),
    # Recursive delete (/s). Deleting a single file (`del x.txt`) is allowed, like `rm x.txt`.
    re.compile(START + r"(?:del|erase|rd|rmdir)\b" + SEG + r"\s/s\b", _I),
    # PowerShell recursive delete.
    re.compile(START + r"remove-item\b" + SEG + r"\s-recurse\b", _I),
    # Kill processes (could kill the editor or tap itself).
    re.compile(START + r"taskkill\b", _I),
    # Delete registry keys.
    re.compile(START + r"reg\s+delete\b", _I),
    # Overwrite free disk space.
    re.compile(START + r"cipher\b" + SEG + r"\s/w\b", _I),
    # Partition tool (can wipe a disk).
    re.compile(START + r"diskpart\b", _I),
    # --- Python ---
    # Recursive delete from Python, e.g. inside `python -c "..."`. Matched anywhere.
    re.compile(r"shutil\.rmtree\b"),
)

# A shell that runs a string: bash -c '...', cmd /c "...", powershell -command ...
# Group 1 captures the string, which _is_dangerous checks recursively.
_SHELL_RUNS_STRING = re.compile(
    START + r"(?:bash|sh|zsh|cmd|powershell|pwsh)(?:\.exe)?\s+(?:-c|/c|-command)\s+(.+)",
    _I,
)


def _is_dangerous(command: str) -> bool:
    """Return True if the command matches a blocklisted pattern.

    If the command is a shell running a string (`bash -c '...'`), the inner
    string is checked as well. The inner string is strictly shorter than the
    command, so the recursion always ends.

    Known limit: a separator inside quotes is still treated as a separator, so
    `echo "a; rm -rf x"` is blocked although it only prints text.
    """
    if any(p.search(command) for p in _DANGEROUS_PATTERNS):
        return True
    m = _SHELL_RUNS_STRING.search(command)
    if m:
        return _is_dangerous(m.group(1).strip().strip("'\""))
    return False


class BashArgs(BaseModel):
    command: str = Field(..., description="Shell command to run")
    timeout: int = Field(
        default=30,
        ge=1,
        le=300,
        description="Timeout in seconds (1-300, default 30)",
    )


class BashTool(BaseTool):
    name = "bash"
    description = (
        "Run a shell command (working directory: the project root) and return exit code, "
        "stdout, stderr. "
        "Use for file listings (ls, find), searches (grep, rg), running scripts, "
        "checking versions, or any command-line task. Times out after 30 seconds by default. "
        "Common destructive commands (rm -r, sudo, format, git reset --hard, ...) are "
        "blocked; do not try to work around a block, ask the user instead. "
        "Apart from a few plain read-only commands, every command needs the "
        "user's approval, asked in the terminal. You "
        "do not see that prompt, only the result: a refusal says whether the user "
        "declined or could not be asked."
    )
    args_model = BashArgs

    MAX_OUTPUT = 50_000

    def __init__(self, project_root: Path):
        self._project_root = project_root

    def _run(self, args: BashArgs) -> ToolResult:
        if _is_dangerous(args.command):
            return ToolResult(
                output=(
                    f"Command blocked for safety: '{args.command}'. "
                    "Dangerous operations (rm -rf, sudo, format, shutdown, ...) "
                    "are not allowed. If you need to remove files, ask the user "
                    "to do it manually."
                ),
                ok=False,
            )

        # On Windows, cmd.exe looks for a bare program name in the current
        # directory BEFORE PATH. The current directory here is the project,
        # where the model can create files without asking. So after
        # write("git.bat", ...), an allowlisted `git status` would run git.bat,
        # not the real git. When this variable exists (any value), Windows skips
        # the current directory and searches PATH only. An explicit path
        # (`.\git.bat`) still runs, but its first token is not on the allowlist,
        # so the permission layer asks first. POSIX shells never search the
        # current directory, so there the variable is ignored and harmless.
        #
        # env= REPLACES the whole environment of the child, it does not add to
        # it. So copy ours first: passing only this one variable would drop
        # PATH, SYSTEMROOT, ... and almost no command could start. Copy, do not
        # set it on os.environ, which would change tap's own process too.
        #
        # If this call is ever rewritten (for example with Popen), keep
        # env=child_env. Guarded by test_bash_passes_env_with_no_cwd_exe_search.
        child_env = os.environ.copy()
        child_env["NoDefaultCurrentDirectoryInExePath"] = "1"

        try:
            proc = subprocess.run(
                args.command,
                shell=True,
                capture_output=True,
                # Do NOT force utf-8: Windows command output uses the system codepage
                # (cp1252/cp850); forcing utf-8 would mangle non-ASCII chars (à -> �).
                # text=True -> use the OS's default encoding (correct for most
                # platform output). errors="replace" -> unknown bytes become '�' instead
                # of crashing the reader thread (a cp1252 bug on Windows).
                text=True,
                errors="replace",
                timeout=args.timeout,
                cwd=str(self._project_root),
                env=child_env,
            )
        except subprocess.TimeoutExpired:
            return ToolResult(
                output=f"Command timed out after {args.timeout}s: {args.command}",
                ok=False,
            )
        except Exception as e:
            return ToolResult(
                output=f"Failed to execute command: {type(e).__name__}: {e}",
                ok=False,
            )

        output = (
            f"exit_code: {proc.returncode}\n"
            f"--- stdout ---\n{proc.stdout}\n"
            f"--- stderr ---\n{proc.stderr}"
        )

        if len(output) > self.MAX_OUTPUT:
            output = output[: self.MAX_OUTPUT] + "\n\n[truncated]"

        return ToolResult(
            output=output,
            ok=(proc.returncode == 0),
        )
