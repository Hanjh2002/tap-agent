"""Read tool — read a UTF-8 text file, one line range at a time.

- Paths are resolved inside project_root or one of extra_read_roots (the skills
  directories). Only read is widened this way; write, edit and bash stay inside
  the project (least privilege: the model can read skills but not change them).
- offset (1-indexed) and limit select a line range; output is also capped at
  MAX_CHARS and always cut on a whole line.
- A line longer than MAX_CHARS on its own is shown truncated, so reading always
  moves forward.
- Whenever output stops before the end of the file, a trailing [...] hint gives
  the offset of the next unread line.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from typing import Literal
from pydantic import BaseModel, Field

from tap.tools._paths import PathOutsideProject, resolve_within_roots
from tap.tools.base import BaseTool, ToolResult


# These five states are the possible outcomes of selecting lines; they form an
# enum in disguise, and _render maps each one to a different output format.
# File contains no lines to read.
EMPTY = "empty"

# Requested offset is beyond the end of the file.
PAST_END = "past_end"

# A single line exceeds the maximum character limit.
OVERSIZE = "oversize"

# More content remains after reaching the maximum character limit.
MORE = "more"

# Selected lines reach the end of the file.
COMPLETE = "complete"


# Not every field is meaningful in every state. For example, next_offset and
# remaining are meaningless for EMPTY/PAST_END, and line_len is set only for
# OVERSIZE (0 elsewhere); _render only reads fields that are valid for the
# selected state.
class Selection(BaseModel):
    """A selection of content from a file."""
    body: list[str]
    state: Literal["empty", "past_end", "oversize", "more", "complete"]
    next_offset: int
    remaining: int
    requested_offset: int
    file_len: int        # number of lines in the file, not chars
    # Length in chars of the truncated line before it was cut. _render cannot
    # recover it from body, which holds only the first max_chars of the line.
    line_len: int
    shown_chars: int


def _select_lines(all_lines, offset, limit, max_chars) -> Selection:
    """Select lines from all_lines, with offset and limit."""
    total = len(all_lines)
    # An empty file produces [''] from ''.split('\n'), not []. Therefore the
    # content check is required; len(all_lines) == 0 is never true here.
    if all_lines == [""]:
        return Selection(
            body=[],
            state=EMPTY,
            next_offset=0,
            remaining=0,
            requested_offset=offset,
            file_len=0,
            line_len=0,
            shown_chars=0,
        )

    start = offset - 1
    if start >= total:
        return Selection(
            body=[],
            state=PAST_END,
            next_offset=0,
            remaining=0,
            requested_offset=offset,
            file_len=total,
            line_len=0,
            shown_chars=0,
        )

    end = min(start + limit, total)
    candidate = all_lines[start:end]
    n_taken = 0   # number of lines taken
    running = 0   # total number of chars taken

    # If the first line exceeds the cap by itself, taking zero lines would
    # leave next_offset == offset and make the model read the same line forever.
    # Force one sliced line so the invariant "never return zero lines when
    # start < total" always holds.
    # +1 proxies the newline character; it is slightly conservative but keeps
    # the cap as a safety boundary.
    if len(candidate[0]) + 1 > max_chars:
        n_taken += 1
        next_offset = offset + n_taken
        return Selection(
            body=[candidate[0][:max_chars]],
            state=OVERSIZE,
            next_offset=next_offset,
            remaining=total - next_offset + 1,
            requested_offset=offset,
            file_len=total,
            line_len=len(candidate[0]),
            shown_chars=max_chars,
        )

    # This loop only counts n_taken. It does not return or build Selection;
    # next_offset, remaining, and state are all derived after the loop.
    for line in candidate:
        new_running = running + len(line) + 1

        if new_running > max_chars:
            break

        running = new_running
        n_taken += 1

    next_offset = offset + n_taken
    remaining = total - next_offset + 1

    # Stopping for the line limit, character cap, or end of file is unified
    # here: one comparison distinguishes remaining lines from a complete read.
    return Selection(
        body=candidate[:n_taken],
        state=MORE if next_offset <= total else COMPLETE,
        next_offset=next_offset,
        remaining=remaining,
        requested_offset=offset,
        file_len=total,
        line_len=0,
        shown_chars=max_chars,
    )


def _render(selection: Selection, path) -> str:
    body_text = "\n".join(selection.body)
    # Metadata must start on its own line with "\n\n[". Tests filter content
    # lines using not startswith("["); appending metadata to a content line
    # would break that hidden coupling.
    if selection.state == EMPTY:
        return "[File is empty!]"

    elif selection.state == PAST_END:
        return (
            body_text +
            f"\n\n[offset={selection.requested_offset}, file_len={selection.file_len} — {path}]"
        )

    elif selection.state == MORE:
        return (
            body_text +
            f"\n\n[offset={selection.next_offset}, remaining={selection.remaining} — {path}]"
        )

    elif selection.state == COMPLETE:
        return body_text

    elif selection.state == OVERSIZE:
        # OVERSIZE shows exactly one line: the requested one. So the truncated
        # line is requested_offset, and reading resumes at next_offset, the line
        # after it. Pointing back at requested_offset would make the model read
        # the same line forever.
        # The offset hint is given only if that next line exists (same test as
        # MORE vs COMPLETE); for the last line there is nothing left to read.
        hint = ""
        if selection.next_offset <= selection.file_len:
            hint = f"; continue with offset={selection.next_offset}"
        return (
            body_text +
            f"\n\n[truncated — line {selection.requested_offset} of {path} has {selection.line_len} chars, "
            f"showing first {selection.shown_chars}{hint}]"
        )

    else:
        raise ValueError(f"unknown state {selection.state}")


class ReadArgs(BaseModel):
    path: str = Field(..., description="Path to file to read (relative to project root)")
    offset: int = Field(1, ge=1, description="1-indexed line number to start reading from")
    limit: int = Field(2000, ge=1, description="Maximum number of lines to return")


class ReadTool(BaseTool):
    name = "read"
    description = (
        "Read a UTF-8 text file inside the project directory (or a skill directory) "
        "and return its content. "
        "Use this to examine source code, config files, or documentation. "
        "For large files, use offset/limit to page through line ranges. "
        "Fails if file doesn't exist, is a directory, is not UTF-8 text, "
        "or resolves outside the project root."
    )
    args_model = ReadArgs

    MAX_CHARS = 50_000

    def __init__(self, project_root: Path, extra_read_roots: Sequence[Path] = ()):
        self._project_root = project_root
        self._extra_read_roots = tuple(extra_read_roots)  # skills directories

    def _run(self, args: ReadArgs) -> ToolResult:
        roots = [self._project_root, *self._extra_read_roots]  # project comes first
        try:
            path = resolve_within_roots(args.path, roots)
        except PathOutsideProject as e:
            return ToolResult(output=str(e), ok=False)

        if not path.exists():
            return ToolResult(output=f"File not found: {args.path}", ok=False)
        if path.is_dir():
            return ToolResult(output=f"Path is a directory, not a file: {args.path}", ok=False)

        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return ToolResult(
                output=f"File is not valid UTF-8 text: {args.path}",
                ok=False,
            )
        except PermissionError:
            return ToolResult(output=f"Permission denied: {args.path}", ok=False)

        sel = _select_lines(text.split("\n"), args.offset, args.limit, self.MAX_CHARS)

        return ToolResult(output=_render(sel, args.path), ok=True)
