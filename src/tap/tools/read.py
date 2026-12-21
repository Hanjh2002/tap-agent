"""Read tool — read a UTF-8 text file, one line range at a time.

- Paths are resolved inside project_root or one of extra_read_roots (the skills
  directories). Only read is widened this way; write, edit and bash stay inside
  the project (least privilege: the model can read skills but not change them).
- A UTF-8 BOM at the start of the file is not shown. The BOM is invisible, so
  the model would copy it along with line 1, and edit, which strips the BOM
  before matching, would then not find that text.
- "\\n" ends a line rather than separating lines: a single trailing newline
  does not add an empty last line, so "a\\nb\\n" has 2 lines, as in editors.
- offset (1-indexed) and limit select a line range; output is also capped at
  MAX_CHARS (newlines between lines included) and always cut on a whole line.
- A line longer than MAX_CHARS on its own is shown truncated, so reading always
  moves forward. A line of exactly MAX_CHARS fits and is shown whole.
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
# File has no content: "" or a lone "\n".
EMPTY = "empty"

# Requested offset is beyond the last line.
PAST_END = "past_end"

# The first requested line alone is longer than max_chars; it is shown cut to
# max_chars, so it really lost chars.
OVERSIZE = "oversize"

# Lines remain after the selection, which stopped at the line limit or at the
# char cap.
MORE = "more"

# The selection reaches the last line of the file.
COMPLETE = "complete"


# Not every field is meaningful in every state. For example, next_offset and
# remaining are meaningless for EMPTY/PAST_END, and line_len is set only for
# OVERSIZE (0 elsewhere); _render only reads fields that are valid for the
# selected state.
class Selection(BaseModel):
    """The lines chosen for one read call, plus what _render needs to describe
    them. Line fields count lines (1-indexed); line_len and shown_chars count
    chars within a single line."""
    body: list[str]      # lines returned this call, without "\n"
    state: Literal["empty", "past_end", "oversize", "more", "complete"]
    # First line not returned, i.e. where the next read starts. It equals
    # requested_offset + len(body), and is file_len + 1 after the last line.
    next_offset: int
    remaining: int       # lines from next_offset to the end of the file
    requested_offset: int  # the offset the model asked for
    file_len: int        # number of lines in the file, not chars
    # Length in chars of the truncated line before it was cut. _render cannot
    # recover it from body, which holds only the first max_chars of the line.
    line_len: int
    shown_chars: int     # chars of that line actually shown (OVERSIZE only)


def _select_lines(all_lines, offset, limit, max_chars) -> Selection:
    """Choose which lines of all_lines to return, starting at offset (1-indexed).

    The selection stops at whichever comes first: limit lines, the end of the
    file, or max_chars, where max_chars bounds len("\\n".join(body)). It never
    returns zero lines when offset points at a line, so reading always moves
    forward.
    """
    total = len(all_lines)
    # _split_lines turns both "" and "\n" into [''], never [], so an empty file
    # is recognised by content; len(all_lines) == 0 is never true here. Treating
    # a lone "\n" as empty is a deliberate exception: by the line rule it would
    # be one empty line, but there is nothing to show either way.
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
    running = 0   # exact length of "\n".join(candidate[:n_taken])

    # A single line has no "\n" in the output, so it fits if its length is at
    # most max_chars. If the first line is longer, taking zero lines would
    # leave next_offset == offset and make the model read the same line forever,
    # so one line is forced, cut to max_chars.
    # Never returning zero lines when start < total holds in both cases: either
    # this branch returns one line, or the first line fits (len <= max_chars)
    # and the loop below takes it.
    if len(candidate[0]) > max_chars:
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
    # "\n".join puts a newline only between lines, so a line adds 1 char for the
    # newline before it unless it is the first line taken. This keeps running
    # equal to the real output length, so a selection that fits max_chars
    # exactly is not cut one line early.
    for line in candidate:
        new_running = running + len(line) + 1 if n_taken >= 1 else running + len(line)
 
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


def _split_lines(text):
    """Split text into lines, with "\\n" ending a line rather than separating
    lines.

    text.split("\\n") yields one more piece than there are newlines, so a file
    ending with "\\n" would get an empty phantom last line, and hints would send
    the model to read it. Exactly one trailing "" is dropped: "a\\n\\n" keeps its
    real empty line and gives ["a", ""]. Only "\\n" splits, unlike
    str.splitlines(), which also splits on chars such as "\\f" and "\\u2028" and
    would shift line numbers away from what editors show.
    """
    lines = text.split("\n")

    if text.endswith("\n"):
        lines.pop()
    return lines


def _render(selection: Selection, path) -> str:
    """Turn a Selection into the text the model sees: the lines joined by "\\n",
    then a bracketed hint when there is something to say about them."""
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
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            return ToolResult(
                output=f"File is not valid UTF-8 text: {args.path}",
                ok=False,
            )
        except PermissionError:
            return ToolResult(output=f"Permission denied: {args.path}", ok=False)

        sel = _select_lines(
            all_lines=_split_lines(text), 
            offset=args.offset, 
            limit=args.limit, 
            max_chars=self.MAX_CHARS
        )

        return ToolResult(output=_render(sel, args.path), ok=True)
