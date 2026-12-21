"""Test EditTool and apply_edits.

Invariant: what the model believes happened to the file is what actually
happened. An edit either applies at exactly one place in the original text, or
the whole call fails with a reason the model can act on, and the file is left
byte-for-byte unchanged.

Layout:
  - EditTool.execute: file handling, argument validation, several edits in one
    call, line endings and BOM (including text copied from read).
  - The input schema and description the model sees.
  - apply_edits, the pure matching logic, tested without touching the disk:
    matching a single edit, edits rejected before searching, several edits
    together, output side effects.
  - _count_occurrences, the counting helper used by apply_edits.
"""

from __future__ import annotations

from pathlib import Path
import itertools

import pytest
from tap.tools.edit import Edit, EditTool, EditError, apply_edits, _count_occurrences
from tap.tools.read import ReadTool


# ---------- helpers ----------

def write_file(root: Path, name: str, content: str) -> Path:
    """Create root/name with the given UTF-8 content and return its path."""
    path = root / name
    path.write_text(content, encoding="utf-8")
    return path


# ---------- EditTool.execute: file handling ----------

def test_edit_replaces_unique_text(tmp_path: Path) -> None:
    file = tmp_path / "test.py"
    file.write_text("def foo():\n    return 1\n")

    result = EditTool(project_root=tmp_path).execute({
        "path": "test.py",
        "edits": [Edit(old="return 1", new="return 42")],
    })

    assert result.ok is True
    assert file.read_text() == "def foo():\n    return 42\n"


def test_edit_preserves_unique_context(tmp_path: Path) -> None:
    """Only the matched span changes: "y = 1" also contains "= 1" but is not
    part of the match "x = 1", so it stays as is."""
    file = tmp_path / "test.py"
    file.write_text("x = 1\ny = 1\n")

    result = EditTool(project_root=tmp_path).execute({
        "path": "test.py",
        "edits": [Edit(old="x = 1", new="x = 999")],
    })

    assert result.ok is True
    assert file.read_text() == "x = 999\ny = 1\n"


def test_edit_fails_when_text_not_found(tmp_path: Path) -> None:
    file = tmp_path / "test.py"
    file.write_text("hello world")

    result = EditTool(project_root=tmp_path).execute({
        "path": "test.py",
        "edits": [Edit(old="not there", new="x")],
    })

    assert result.ok is False
    assert "not found" in result.output.lower()
    assert file.read_text() == "hello world"


def test_edit_fails_when_text_appears_multiple_times(tmp_path: Path) -> None:
    """An ambiguous edit is refused rather than applied to an arbitrary match;
    the message gives the count so the model can add context to `old`."""
    file = tmp_path / "test.py"
    file.write_text("x = 1\ny = 1\nz = 1\n")

    result = EditTool(project_root=tmp_path).execute({
        "path": "test.py",
        "edits": [Edit(old="= 1", new="= 2")],
    })

    assert result.ok is False
    assert "3 times" in result.output
    assert file.read_text() == "x = 1\ny = 1\nz = 1\n"


def test_edit_missing_file_fails(tmp_path: Path) -> None:
    result = EditTool(project_root=tmp_path).execute({
        "path": "notfound.txt",
        "edits": [Edit(old="x", new="y")],
    })

    assert result.ok is False
    assert "not found" in result.output.lower()


def test_edit_directory_path_fails(tmp_path: Path) -> None:
    (tmp_path / "subdir").mkdir()
    result = EditTool(project_root=tmp_path).execute({
        "path": "subdir",
        "edits": [Edit(old="x", new="y")],
    })

    assert result.ok is False
    assert "directory" in result.output.lower()


def test_edit_denies_path_traversal(tmp_path: Path) -> None:
    result = EditTool(project_root=tmp_path).execute({
        "path": "../../etc/hosts",
        "edits": [Edit(old="x", new="y")],
    })

    assert result.ok is False
    assert "outside" in result.output.lower()


# ---------- EditTool.execute: argument validation ----------

def test_edit_missing_args_fails(tmp_path: Path) -> None:
    result = EditTool(project_root=tmp_path).execute({"path": "foo"})

    assert result.ok is False
    assert "invalid arguments" in result.output.lower()


def test_edit_empty_edits_list_is_rejected(tmp_path: Path) -> None:
    """A successful edit must change at least one place, so an empty list is
    refused at validation, before the file is opened. Without the check the
    call reported "Edited ... (0 replacements)" with ok=True and rewrote the
    file with the same content."""
    file = tmp_path / "emptyedits.txt"
    file.write_bytes(b"hello\n")

    before = file.read_bytes()
    result = EditTool(project_root=tmp_path).execute({
        "path": "emptyedits.txt",
        "edits": []
    })

    assert result.ok is False
    assert file.read_bytes() == before


# ---------- EditTool.execute: several edits in one call ----------

def test_multiple_valid_edits_all_applied(tmp_path: Path) -> None:
    path = write_file(tmp_path, "f.txt", "abcdefghi")

    result = EditTool(project_root=tmp_path).execute({
        "path": "f.txt",
        "edits": [Edit(old="abc", new="X"), Edit(old="def", new="Y")],
    })

    assert result.ok is True
    assert path.read_text() == "XYghi"


def test_atomic_third_edit_fails_leaves_file_untouched(tmp_path):
    """All or nothing: edits 1 and 2 are valid, edit 3 is not found, so none of
    them is written. The message names the failing edit (3)."""
    path = write_file(tmp_path,
                      "f.txt",
                      "abcdefghi")
    before = path.read_bytes()

    tool = EditTool(project_root=tmp_path)
    result = tool.execute({
        "path": "f.txt",
        "edits": [Edit(old="abc", new="X"),
                  Edit(old="def", new="Y"),
                  Edit(old="mno", new="Z")]
    })

    after = path.read_bytes()
    assert after == before
    assert result.ok is False
    assert "not found" in result.output.lower()
    assert "no edits were applied" in result.output.lower()
    assert "3" in result.output


# ---------- EditTool.execute: line endings and BOM ----------

def test_edit_preserves_crlf(tmp_path: Path) -> None:
    """The model writes `old`/`new` with "\\n". Matching happens on text
    normalized to LF, then the file's own line ending ("\\r\\n" here) is put
    back, so the rest of the file is not rewritten."""
    file = tmp_path / "crlf.py"
    file.write_bytes(b"def foo():\r\n    return 1\r\n")

    result = EditTool(project_root=tmp_path).execute({
        "path": "crlf.py",
        "edits": [Edit(old="return 1", new="return 2")],
    })

    assert result.ok is True
    assert file.read_bytes() == b"def foo():\r\n    return 2\r\n"


def test_edit_preserves_bom(tmp_path: Path) -> None:
    """A UTF-8 byte order mark (EF BB BF) at the start of the file survives the
    edit; it is stripped before matching and written back afterwards."""
    file = tmp_path / "bom.txt"
    file.write_bytes(b"\xef\xbb\xbfhello world")

    result = EditTool(project_root=tmp_path).execute({
        "path": "bom.txt",
        "edits": [Edit(old="world", new="there")],
    })

    assert result.ok is True
    assert file.read_bytes() == b"\xef\xbb\xbfhello there"


def test_edit_first_line_copied_from_read_of_bom_file(tmp_path: Path) -> None:
    """The text read shows is the text edit searches in. The model copies `old`
    from read's output, so if read kept the invisible BOM on line 1, edit (which
    strips it) would report "not found", and reading again would not help.
    After the edit the BOM is still in the file's bytes."""
    file = tmp_path / "copied.txt"
    file.write_bytes(b"\xef\xbb\xbfimport os\nx = 1\n")

    read_result = ReadTool(project_root=tmp_path).execute({"path": "copied.txt"})
    first = read_result.output.split("\n")[0]

    edit_result = EditTool(project_root=tmp_path).execute({
        "path": "copied.txt",
        "edits": [Edit(old=first, new="import sys")]
    })

    assert edit_result.ok is True
    assert file.read_bytes() == b"\xef\xbb\xbfimport sys\nx = 1\n"


# ---------- what the model sees: input_schema and description ----------

def test_edit_input_schema(tmp_path: Path) -> None:
    schema = EditTool(project_root=tmp_path).input_schema

    assert schema["type"] == "object"
    assert "path" in schema["properties"]
    assert "edits" in schema["properties"]
    assert set(schema["required"]) == {"path", "edits"}


def test_edit_schema_fields_have_descriptions(tmp_path: Path) -> None:
    """`old` and `new` carry a non-blank description in the JSON schema.

    The schema is the only documentation the model gets for each field. Nested
    models are emitted under "$defs", so Edit's fields live there, not under
    the top-level "properties".
    """
    schema = EditTool(project_root=tmp_path).input_schema

    props = schema["$defs"]["Edit"]["properties"]

    # .get(..., "") makes a missing description fail at the assert below
    # instead of crashing with KeyError.
    assert props["old"].get("description", "").strip() != ""
    assert props["new"].get("description", "").strip() != ""


def test_edit_description_mentions_no_unknown_fields() -> None:
    """The tool description must not name fields the schema does not have.

    The model follows the description; if it says `old_text` while the schema
    expects edits[].old, the model sends arguments that fail validation.
    """
    assert "old_text" not in EditTool.description


# ---------- apply_edits: matching a single edit ----------

def test_single_edit_replaces_once() -> None:
    assert apply_edits(
        "hello world",
        [Edit(old="world", new="there")],
    ) == "hello there"


def test_old_absent_raises_not_found():
    with pytest.raises(EditError) as exc:
        apply_edits("hello",
                    [Edit(old="xyz", new="q")])
    assert exc.value.reason == "not_found"
    assert exc.value.index == 1


def test_old_matching_twice_raises_ambiguous() -> None:
    with pytest.raises(EditError) as exc:
        apply_edits("a a a",
                    [Edit(old="a", new="b")])
    assert exc.value.reason == "ambiguous"
    assert exc.value.index == 1


@pytest.mark.parametrize("original, old", [
    # "aa" starts at index 0 and 1; str.count sees only 1 (non-overlapping).
    pytest.param("aaa", "aa", id="overlap_for_two_positions"),
    # Starts at 0, 1, 2; str.count sees 2, which is already > 1. Kept so that
    # counting overlapping matches keeps reporting this case as ambiguous.
    pytest.param("aaaa", "aa", id="overlap_for_three_positions"),
    # A realistic form of the same case: two consecutive blank lines in code.
    pytest.param("a\n\n\nb", "\n\n", id="blank_lines"),
])
def test_apply_edits_overlapping_matches_raise_ambiguous(original, old) -> None:
    """A match is ambiguous when `old` occurs at more than one start position,
    counting occurrences that overlap each other."""
    with pytest.raises(EditError) as exc:
        apply_edits(original, [Edit(old=old, new="Z")])

    assert exc.value.reason == "ambiguous"
    assert exc.value.index == 1


def test_apply_edits_ambiguous_message_counts_overlapping_matches() -> None:
    """The count in the message is the number of start positions (0, 1, 2),
    not the non-overlapping count from str.count (2)."""
    with pytest.raises(EditError) as exc:
        apply_edits("aaaa", [Edit(old="aa", new="Z")])

    assert "3 times" in exc.value.message


# ---------- apply_edits: edits rejected before searching ----------

def test_empty_old_raises_empty():
    with pytest.raises(EditError) as exc:
        apply_edits("hello",
                    [Edit(old="", new="q")])
    assert exc.value.reason == "empty_old"
    assert exc.value.index == 1


def test_empty_old_and_new_raises_empty_old() -> None:
    """old="" and new="" break two rules at once; empty_old is reported.
    An empty old is invalid on its own, whatever new is, while no_operation is
    about the pair (old, new) and only makes sense once old is a valid target."""
    with pytest.raises(EditError) as exc:
        apply_edits("hello world",
                    [Edit(old="", new="")])

    assert exc.value.reason == "empty_old"


def test_old_equal_new_raises_no_operation():
    """old == new is rejected before searching: "hi" is not even in "hello",
    yet the reason is no_operation, not not_found."""
    with pytest.raises(EditError) as exc:
        apply_edits("hello",
                    [Edit(old="hi", new="hi")]
                    )

    assert exc.value.reason == "no_operation"
    assert exc.value.index == 1


# ---------- apply_edits: several edits together ----------

def test_overlapping_edits_raise_with_both_indices():
    """Edit "abc" covers [0, 3) and edit "cde" covers [2, 5); they share "c",
    so the result would depend on order. The error names both edits."""
    with pytest.raises(EditError) as exc:
        apply_edits("abcdef",
                    [Edit(old="abc", new="X"), Edit(old="cde", new="Y")]
                )
    assert exc.value.reason == "overlap"
    assert {exc.value.index, exc.value.other_index} == {1, 2}


def test_edit_duplicate_old_reports_same_target() -> None:
    """Two edits with the same `old` target the same span, [0, 3) here, which
    is a special case of overlap. It gets its own reason because merging, the
    advice for a partial overlap, cannot resolve two different `new` values for
    one span; the model has to keep only one of the edits."""
    with pytest.raises(EditError) as exc:
        apply_edits("abc",
                    [Edit(old="abc", new="X"), Edit(old="abc", new="Y")])

    assert exc.value.reason == EditError.DUPLICATED
    assert "merge" not in exc.value.message
    assert {exc.value.index, exc.value.other_index} == {1, 2}


def test_adjacent_is_not_overlap():
    """Spans are half-open: "abc" is [0, 3) and "def" is [3, 6). Touching at
    index 3 is not overlapping, in either order."""
    assert apply_edits(
        "abcdef",
        [Edit(old="abc", new="X"), Edit(old="def", new="Y")]
        ) == "XY"

    assert apply_edits(
        "abcdef",
        [Edit(old="def", new="Y"), Edit(old="abc", new="X")]
        ) == "XY"


def test_apply_edits_output_invariant_under_permutation() -> None:
    """Edits are a set, not a sequence: permuting the list gives the same
    output, even when replacements change the text length."""
    original = "one two three"
    edits = [
        Edit(old="one", new="1"),         # shorter: 3 -> 1
        Edit(old="two", new="22222"),     # longer:  3 -> 5
        Edit(old="three", new="33"),      # shorter: 5 -> 2
    ]
    expected = "1 22222 33"

    for order in itertools.permutations(edits):
        assert apply_edits(original, list(order)) == expected, f"order={order}"


def test_edits_resolved_against_original_not_intermediate():
    """Every `old` is located in the original text. Edit 2 finds the single "b"
    of "a b", not the "b" that edit 1 produces; applied in sequence, edit 2
    would see "b b" and be ambiguous."""
    assert apply_edits("a b",
                       [Edit(old="a", new="b"),
                            Edit(old="b", new="c")]
                       ) == "b c"


# ---------- apply_edits: side effects ----------

def test_apply_edits_prints_nothing_to_stdout(capsys) -> None:
    """apply_edits prints nothing; a leftover debug print would mix into the
    REPL output the user sees."""
    out = apply_edits(
        "alpha\nbeta\n",
        [Edit(old="alpha", new="A"), Edit(old="beta", new="B")])

    assert out == "A\nB\n"
    captured = capsys.readouterr()
    assert captured.out == "", f"apply_edits should not print to stdout: {captured.out!r}"


# ---------- _count_occurrences ----------

def test_count_occurrences_counts_overlapping_positions() -> None:
    """Counts start positions, overlaps included, where str.count would not:
    "aaa"/"aa" is 2 (str.count: 1), "aaaa"/"aa" is 3 (str.count: 2), and
    "banana"/"ana" is 2 (str.count: 1). "abc"/"x" checks the zero case."""
    assert _count_occurrences("aaa", "aa") == 2
    assert _count_occurrences("aaaa", "aa") == 3
    assert _count_occurrences("banana", "ana") == 2
    assert _count_occurrences("abc", "x") == 0


def test_count_occurrences_rejects_empty_sub() -> None:
    """Without the guard the function returns len(text) + 1 instead of failing;
    callers must check for an empty old before counting."""
    with pytest.raises(ValueError):
        _count_occurrences("ab", "")
