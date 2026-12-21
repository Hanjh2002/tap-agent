"""Edit tool — edit a file by exact string replacement.

- The path must resolve inside project_root.
- A call carries at least one edit: a successful edit always changes the file.
- Each edit is a pair (old, new). old must be non-empty, differ from new, and
  occur at EXACTLY ONE start position in the file, overlapping matches
  included ("aa" in "aaa" occurs twice). This forces the model to pick an old
  with enough context to be unique.
- All edits are located in the original text, not applied one after another,
  and must not overlap each other. Two edits with the same old target the same
  text and are reported as such, not as an overlap to merge.
- A UTF-8 BOM is stripped before matching, as read strips it before showing
  the file, so old copied from read's output matches. It is written back
  afterwards.
- All or nothing: if any edit fails, nothing is written. The file keeps its
  BOM and line endings (LF or CRLF), and is written atomically, so a failed
  write leaves the old content intact.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from tap.tools._paths import PathOutsideProject, resolve_within_project
from tap.tools._file_system import atomic_write
from tap.tools.base import BaseTool, ToolResult


class Edit(BaseModel):
    old: str = Field(
        ...,
        description=(
            "Exact text to replace, copied from the file including whitespace and "
            "indentation. Must occur exactly once in the original file."
        ),
    )
    new: str = Field(..., description="Text to put in place of old. Use an empty string to delete old.")


class EditArgs(BaseModel):
    path: str = Field(..., description="Path to file to edit (relative to project root)")
    edits: list[Edit] = Field(
        ...,
        description=(
            "List of edits; each replaces `old` with `new`. "
            "All validated against the original before any write."
        ),
        min_length=1,
    )


class EditError(Exception):
    NOT_FOUND = "not_found"
    AMBIGUOUS = "ambiguous"
    OVERLAP = "overlap"
    EMPTY_OLD = "empty_old"
    NO_OPERATION = "no_operation"
    DUPLICATED = "duplicated"

    def __init__(self, index, reason, message, other_index=None):
        super().__init__(message)
        self.index = index            # 1-indexed
        self.reason = reason
        self.other_index = other_index  # only set for overlap
        self.message = message


UTF8_BOM = "\ufeff"


def _strip_bom(text: str) -> tuple[str, str]:
    return (UTF8_BOM, text[1:]) if text.startswith(UTF8_BOM) else ("", text)


def _detect_line_ending(text: str) -> str:
    crlf = text.find("\r\n")
    lf = text.find("\n")
    if lf == -1 or crlf == -1:
        return "\n"
    return "\r\n" if crlf < lf else "\n"


def _normalize_to_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _restore_line_endings(text: str, ending: str) -> str:
    return text.replace("\n", "\r\n") if ending == "\r\n" else text


def _count_occurrences(text: str, sub: str) -> int:
    """Number of the start positions where sub occurs in text, overlaps included.
    Raises ValueError if sub is empty: an empty string "matches" at every position
    (len(text) + 1 of them), which is not a meaningful count."""
    if not sub:
        raise ValueError("sub must be non-empty")

    count = 0
    pos = 0

    while True:
        pos = text.find(sub, pos)

        if pos == -1:
            break

        count += 1
        # Step one char, not len(sub), so a match that starts inside the
        # previous one is still found. str.count steps len(sub) and misses it.
        pos += 1

    return count


def apply_edits(original: str, edits: list[Edit]) -> str:
    """Apply a list of exact-text replacements to the original content.

    Each edit's old must occur at exactly one start position in the original
    string. The function validates every replacement first, rejects replacements
    that overlap or target the same text, and then applies them all in a single
    pass to produce the updated text.

    Args:
        original: The source text before any edits are applied.
        edits: Replacements to apply, each with the exact text to find and the
            text to put in its place. All are located in the original text, so
            their order does not change the result; it only sets the 1-based
            numbers used in error messages. An empty list returns original
            unchanged; EditArgs rejects it before a tool call gets here.

    Returns:
        The updated text with all replacements applied.

    Raises:
        EditError: With reason empty_old or no_operation if an edit is invalid
            on its own; not_found or ambiguous if its old does not match exactly
            one place; overlap if two edits share part of the text; duplicated
            if two edits target the same text.
    """
    # Store the character ranges for each replacement in the original text.
    # We use a [start, end) span so we can later reconstruct the output by slicing
    # the original content between edits.
    spans = []

    for i, edit in enumerate(edits):
        # Order of checks: fields on their own first (empty old), then the pair
        # (old == new), then the search in the file. So old="", new="" reports
        # empty_old, and _count_occurrences is never called with an empty sub.

        # Empty old text is not valid for a string-replacement operation.
        if edit.old == "":
            raise EditError(index=i + 1, reason=EditError.EMPTY_OLD,
                            message=(
                                f"edit #{i + 1}: empty old text; "
                                "to create or rewrite a whole file, use write"
                            )
            )

        # A no-op edit is rejected because it would otherwise be confusing and
        # could silently produce the same content without any meaningful change.
        if edit.old == edit.new:
            raise EditError(index=i + 1, reason=EditError.NO_OPERATION,
                            message=(
                                f"edit #{i + 1}: old and new are identical; "
                                "to create or rewrite a whole file, use write")
            )

        # Count start positions, overlapping matches included. str.count skips
        # overlaps, so "aa" in "aaa" would count once and the edit would be
        # applied although it could mean "Za" or "aZ".
        count = _count_occurrences(original, edit.old)
        start = original.find(edit.old)
        end = start + len(edit.old)

        # A replacement is only valid when the target text exists exactly once.
        if count == 0:
            raise EditError(index=i + 1, reason=EditError.NOT_FOUND,
                            message=(
                                f"edit #{i + 1}: old text not found; it must match "
                                "the file exactly, including whitespace and indentation "
                                "(read the file again to copy it)"
                            )
            )

        if count > 1:
            raise EditError(index=i + 1, reason=EditError.AMBIGUOUS,
                            message=(
                                f"edit #{i + 1}: old text found {count} times; "
                                "include more surrounding lines to make it unique"
                            )
            )

        spans.append((start, end, edit.new))

    # Reject edits that touch the same region of the original string, because the
    # result would depend on the order they are applied in. Spans are half-open
    # [start, end), so two spans intersect when each starts before the other ends;
    # spans that only touch at one boundary (end_a == start_b) are allowed.
    for a in range(len(spans)):
        for b in range(a + 1, len(spans)):
            if spans[a][0] < spans[b][1] and spans[b][0] < spans[a][1]:
                # Identical spans are a special case of overlap: since every old
                # matches exactly one place, equal spans mean equal old text.
                # Merging does not help here (the two new values may conflict),
                # so the model is told to keep only one edit instead.
                if spans[a][:2] == spans[b][:2]:
                    raise EditError(index=a + 1, other_index=b + 1,
                                    reason=EditError.DUPLICATED,
                                    message=(
                                        f"edits {a + 1} and {b + 1} replace the same text; "
                                        "keep only one of them"
                                    )
                    )
                else:
                    raise EditError(index=a + 1, other_index=b + 1,
                                    reason=EditError.OVERLAP,
                                    message=(
                                        f"edits {a + 1} and {b + 1} overlap; "
                                        "merge them into a single edit"
                                    )
                    )

    # Sort by start position so the output can be rebuilt in a single left-to-right
    # pass over the original string (spans index into the original, not the result).
    spans.sort(key=lambda span: span[0])

    # Rebuild the final text by copying untouched content between replacements and
    # inserting each replacement in place.
    result = ""
    cursor = 0
    for start, end, new in spans:
        result += original[cursor:start] + new
        cursor = end
    result += original[cursor:]
    return result


class EditTool(BaseTool):
    name = "edit"
    description = (
        "Edit an existing file inside the project directory by exact text replacement. "
        "Pass a list of edits; each edit has `old` (text to find) and `new` (replacement). "
        "Each `old` must appear EXACTLY ONCE in the file, matching whitespace and "
        "indentation; if it appears more than once, include surrounding lines to make "
        "it unique. All edits are located in the original file, not applied one after "
        "another, and must not overlap. If any edit fails, none are applied and the "
        "file is unchanged. To create a new file or rewrite a whole file, use 'write' "
        "instead. Fails if path resolves outside the project root."
    )
    args_model = EditArgs

    def __init__(self, project_root: Path):
        self._project_root = project_root

    def _run(self, args: EditArgs) -> ToolResult:
        try:
            path = resolve_within_project(args.path, self._project_root)
        except PathOutsideProject as e:
            return ToolResult(output=str(e), ok=False)

        if not path.exists():
            return ToolResult(
                output=f"File not found: {args.path}. To create a new file, use write.",
                ok=False)
        if path.is_dir():
            return ToolResult(output=f"Path is a directory: {args.path}", ok=False)

        try:
            with path.open("r", encoding="utf-8", newline="") as f:
                raw = f.read()
        except UnicodeDecodeError:
            return ToolResult(output=f"File is not UTF-8 text: {args.path}", ok=False)
        except PermissionError:
            return ToolResult(output=f"Permission denied reading {args.path}", ok=False)

        bom, content = _strip_bom(raw)
        ending = _detect_line_ending(content)
        normalized = _normalize_to_lf(content)

        norm_edits = [
            Edit(old=_normalize_to_lf(e.old), new=_normalize_to_lf(e.new))
            for e in args.edits
        ]

        try:
            new_content = apply_edits(normalized, norm_edits)
        except EditError as e:
            return ToolResult(
                output=f"{e.message}. No edits were applied; {args.path} was not changed.",
                ok=False
            )

        final = bom + _restore_line_endings(new_content, ending)

        # atomic_write writes a temp file and swaps it in, so on any error below
        # the file on disk is still the old version, never a half-written one.
        try:
            atomic_write(path, final)
        except PermissionError:
            return ToolResult(
                output=(
                    f"Permission denied writing {args.path}. The file was not changed. "
                    "It may be read-only or open in another program; ask the user "
                    "instead of retrying."
                ),
                ok=False
            )

        except UnicodeEncodeError as e:
            return ToolResult(
                output=(
                    f"Cannot write {args.path}: the content contains characters that "
                    f"UTF-8 cannot encode ({e.reason}: {e.object[e.start:e.end]!r}). "
                    "The file was not changed. Remove or replace these characters, "
                    "e.g. a lone surrogate from a broken \\u escape."
                ),
                ok=False
            )
        except OSError as e:
            return ToolResult(
                output=(
                    f"Failed to write {args.path}: {type(e).__name__}: {e}. "
                    "The file was not changed."
                ),
                ok=False,
            )

        n = len(args.edits)
        return ToolResult(output=f"Edited {args.path} ({n} replacement{'s' if n != 1 else ''})")
