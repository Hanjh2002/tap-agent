"""Test the ReadTool's file access, validation, pagination, and truncation behavior.

Invariant: what the model believes it has read is what the file contains, and
when output is cut, the trailing [...] hint tells it exactly how to continue
(the offset of the next unread line).

Conventions used below:
- Fixtures are built with "\\n".join(...) and have no trailing newline, so the
  file has exactly as many lines as there are L<i> items.
- `returned` keeps only file lines from the output, dropping blank lines and
  bracketed hints such as "[offset=..., remaining=...]".
"""


from __future__ import annotations

from pathlib import Path

from tap.tools.read import ReadTool


# ---------- access and argument validation ----------

def test_read_returns_file_content(tmp_path: Path) -> None:
    file = tmp_path / "hello.txt"
    file.write_text("hello world", encoding="utf-8")

    result = ReadTool(project_root=tmp_path).execute({"path": "hello.txt"})

    assert result.ok is True
    assert "hello world" in result.output


def test_read_missing_file_returns_error(tmp_path: Path) -> None:
    result = ReadTool(project_root=tmp_path).execute({"path": "nonexistent.txt"})

    assert result.ok is False
    assert "not found" in result.output.lower()


def test_read_directory_returns_error(tmp_path: Path) -> None:
    (tmp_path / "subdir").mkdir()
    result = ReadTool(project_root=tmp_path).execute({"path": "subdir"})

    assert result.ok is False
    assert "directory" in result.output.lower()


def test_read_denies_path_traversal(tmp_path: Path) -> None:
    """The model cannot read files outside project_root via "../"."""
    result = ReadTool(project_root=tmp_path).execute({"path": "../../etc/passwd"})

    assert result.ok is False
    assert "outside" in result.output.lower()


def test_read_missing_path_arg_returns_validation_error(tmp_path: Path) -> None:
    result = ReadTool(project_root=tmp_path).execute({})

    assert result.ok is False
    assert "invalid arguments" in result.output.lower()


def test_read_wrong_type_arg_returns_validation_error(tmp_path: Path) -> None:
    result = ReadTool(project_root=tmp_path).execute({"path": 12345})

    assert result.ok is False


def test_read_truncates_long_file(tmp_path: Path) -> None:
    """One 100,000-char line exceeds MAX_CHARS (50,000): the output is marked
    truncated and stays bounded instead of flooding the model's context."""
    file = tmp_path / "big.txt"
    file.write_text("x" * 100_000, encoding="utf-8")

    result = ReadTool(project_root=tmp_path).execute({"path": "big.txt"})

    assert result.ok is True
    assert "truncated" in result.output
    assert len(result.output) < 60_000

# ---------- input_schema ----------

def test_read_input_schema_has_path_field(tmp_path: Path) -> None:
    schema = ReadTool(project_root=tmp_path).input_schema

    assert schema["type"] == "object"
    assert "path" in schema["properties"]
    assert "path" in schema["required"]


# --------- test with offset & limit ----------
# default: offset = 1, limit = 2000, MAX_CHARS = 50000

def test_read_offset_limit_returns_exact_line_range(tmp_path: Path) -> None:
    file = tmp_path / "hello.txt"
    content = "\n".join(f"L{i}" for i in range(1, 101))
    file.write_text(content, encoding="utf-8")

    result = ReadTool(project_root=tmp_path).execute(
        {"path": "hello.txt", "offset": 50, "limit": 10}
    )

    # Keep only real file lines and ignore metadata lines such as "[truncated]"
    # or other bracketed markers.
    returned = [ln for ln in result.output.splitlines() if ln and not ln.startswith("[")]

    assert result.ok is True
    assert len(returned) == 10

    assert "L50" in returned
    assert "L59" in returned
    assert "L49" not in returned
    assert "L60" not in returned


def test_read_offset_is_one_indexed(tmp_path: Path) -> None:
    file = tmp_path / "hello.txt"
    content = "\n".join(f"L{i}" for i in range(1, 101))
    file.write_text(content, encoding="utf-8")

    result = ReadTool(project_root=tmp_path).execute(
        {"path": "hello.txt", "offset": 1, "limit": 1}
    )
    returned = [ln for ln in result.output.splitlines() if ln and not ln.startswith("[")]
    assert result.ok is True
    assert "L1" in returned
    assert "L2" not in returned


def test_read_limit_beyond_end_stops_at_last_line(tmp_path: Path) -> None:
    file = tmp_path / "hello.txt"
    content = "\n".join(f"L{i}" for i in range(1, 101))
    file.write_text(content, encoding="utf-8")

    result = ReadTool(project_root=tmp_path).execute(
        {"path": "hello.txt", "offset": 95, "limit": 10}
    )
    returned = [ln for ln in result.output.splitlines() if ln and not ln.startswith("[")]

    assert result.ok is True
    assert len(returned) == 6
    assert "L94" not in returned
    assert "L95" in returned
    assert "L96" in returned
    assert "L97" in returned
    assert "L98" in returned
    assert "L99" in returned
    assert "L100" in returned


def test_read_short_file_without_args_returns_all_lines(tmp_path: Path) -> None:
    file = tmp_path / "short.txt"
    short_text = "\n".join(f"L{i}" for i in range(1, 31))
    file.write_text(short_text, encoding="utf-8")
    result = ReadTool(project_root=tmp_path).execute({"path": "short.txt"})
    returned = [ln for ln in result.output.splitlines() if ln and not ln.startswith("[")]

    assert result.ok is True
    assert len(returned) == 30
    assert "L1" in returned
    assert "L30" in returned


def test_read_long_file_without_limit_caps_at_default(tmp_path: Path) -> None:
    file = tmp_path / "long.txt"
    long_text = "\n".join(f"L{i}" for i in range(1, 2501))
    file.write_text(long_text, encoding="utf-8")
    result = ReadTool(project_root=tmp_path).execute({"path": "long.txt"})
    returned = [ln for ln in result.output.splitlines() if ln and not ln.startswith("[")]

    assert result.ok is True
    assert len(returned) == 2000
    assert "L1" in returned
    assert "L2000" in returned
    assert "L2001" not in returned
    assert "offset=2001" in result.output
    assert "remaining=500" in result.output


def test_read_offset_past_end_is_ok_with_line_count(tmp_path: Path) -> None:
    """Reading past the end is not an error: ok=True, no lines, and the hint
    reports the requested offset and file_len so the model can pick a valid
    offset."""
    file = tmp_path / "hello.txt"
    content = "\n".join(f"L{i}" for i in range(1, 101))
    file.write_text(content, encoding="utf-8")

    result = ReadTool(project_root=tmp_path).execute(
        {"path": "hello.txt", "offset": 150}
    )
    returned = [ln for ln in result.output.splitlines() if ln and not ln.startswith("[")]

    assert result.ok is True
    assert len(returned) == 0
    assert "offset=150" in result.output
    assert "file_len=100" in result.output


def test_read_offset_just_past_last_line_is_ok(tmp_path: Path) -> None:
    """Boundary case: offset = file_len + 1 is the first offset past the end."""
    file = tmp_path / "hello.txt"
    content = "\n".join(f"L{i}" for i in range(1, 101))
    file.write_text(content, encoding="utf-8")

    result = ReadTool(project_root=tmp_path).execute(
        {"path": "hello.txt", "offset": 101}
    )
    returned = [ln for ln in result.output.splitlines() if ln and not ln.startswith("[")]

    assert result.ok is True
    assert len(returned) == 0
    assert "offset=101" in result.output
    assert "file_len=100" in result.output


def test_read_empty_file_reports_no_lines(tmp_path: Path) -> None:
    file = tmp_path / "empty.txt"
    file.write_text("", encoding="utf-8")

    result = ReadTool(project_root=tmp_path).execute({"path": "empty.txt"})
    returned = [ln for ln in result.output.splitlines() if ln and not ln.startswith("[")]

    assert result.ok is True
    assert len(file.read_text(encoding="utf-8")) == 0
    assert len(returned) == 0
    assert "[File is empty!]" in result.output


# ---------- character cap (MAX_CHARS) ----------
# MAX_CHARS is lowered with monkeypatch so small fixtures can hit the cap.

def test_read_char_cap_cuts_on_line_boundary(tmp_path: Path, monkeypatch) -> None:
    """When the cap is hit, the output stops at a whole line: the last line
    shown is a complete line of the file, never a cut-off fragment."""
    monkeypatch.setattr(ReadTool, "MAX_CHARS", 100 )
    file = tmp_path / "chars_cut.txt"
    content = "\n".join(f"L{i}" + " x" * 5 for i in range(1, 101))
    original = content.splitlines()
    file.write_text(content, encoding="utf-8")
    result = ReadTool(project_root=tmp_path).execute(
        {"path": "chars_cut.txt"}
    )
    returned = [ln for ln in result.output.splitlines() if ln and not ln.startswith("[")]

    assert result.ok is True
    assert returned[-1] in original
    assert original[0] in returned


def test_read_char_cap_reports_last_full_line(tmp_path: Path, monkeypatch) -> None:
    """After a cap cut, the hint's offset is the line right after the last line
    shown, so continuing from it neither skips nor repeats a line."""
    monkeypatch.setattr(ReadTool, "MAX_CHARS", 40)
    file = tmp_path / "last_full_line.txt"
    content = "\n".join(f"L{i}" for i in range(1, 101))
    original = content.splitlines()
    file.write_text(content, encoding="utf-8")
    result = ReadTool(project_root=tmp_path).execute(
        {"path": "last_full_line.txt"}
    )
    returned = [ln for ln in result.output.splitlines() if ln and not ln.startswith("[")]

    assert result.ok is True
    assert returned[-1] in original
    assert "L1" in returned

    last_line_position = len(returned)
    assert f"offset={last_line_position + 1}" in result.output


# ---------- continuation hint ----------

def test_read_hint_reports_next_offset_and_remaining(tmp_path: Path) -> None:
    """Lines 51..60 are shown, so the next offset is 61 and 100 - 60 = 40 lines
    remain."""
    file = tmp_path / "hint.txt"
    content = "\n".join(f"L{i}" for i in range(1, 101))
    file.write_text(content, encoding="utf-8")
    result = ReadTool(project_root=tmp_path).execute(
        {"path": "hint.txt", "offset": 51, "limit": 10}
    )
    returned = [ln for ln in result.output.splitlines() if ln and not ln.startswith("[")]
    n_returned = len(returned)

    assert result.ok is True
    assert n_returned == 10
    assert "L51" in returned
    assert "L60" in returned
    assert "offset=61" in result.output
    assert "remaining=40" in result.output


def test_read_no_hint_when_reaching_end(tmp_path: Path) -> None:
    """Lines 91..100 reach the end of the file, so there is nothing to continue
    and no offset= hint."""
    file = tmp_path / "no_hint.txt"
    content = "\n".join(f"L{i}" for i in range(1, 101))
    file.write_text(content, encoding="utf-8")
    result = ReadTool(project_root=tmp_path).execute(
        {"path": "no_hint.txt", "offset": 91, "limit": 10}
    )
    returned = [ln for ln in result.output.splitlines() if ln and not ln.startswith("[")]
    n_returned = len(returned)

    assert result.ok is True
    assert n_returned == 10
    assert "L91" in returned
    assert "L100" in returned
    assert "offset=" not in result.output


# ---------- a single line longer than MAX_CHARS ----------
# Fixture: line 1 is 30 chars, line 2 is "short", and MAX_CHARS is 10, so the
# very first line alone exceeds the cap and is shown truncated.

def test_read_oversize_reports_next_offset(monkeypatch, tmp_path) -> None:
    """After a truncated line, the hint points to the next line (offset=2);
    without it the model has no way to read past the long line. offset=1 (the
    requested line) would be wrong: the model would read the same line forever."""
    monkeypatch.setattr(ReadTool, "MAX_CHARS", 10)
    file = tmp_path / "oversize.txt"
    file.write_text("x"*30 + "\nshort", encoding="utf-8")
    result = ReadTool(project_root=tmp_path).execute({"path": "oversize.txt"})

    assert "offset=2" in result.output


def test_read_oversize_reports_line_length_in_chars(monkeypatch, tmp_path) -> None:
    """The size reported in chars is the length of the truncated line (30),
    not the number of lines in the file (2) presented as chars, and the line
    named is the truncated one (line 1), not file_len (2). The fixture has
    file_len != the truncated line on purpose, so mixing them up fails."""
    monkeypatch.setattr(ReadTool, "MAX_CHARS", 10)
    file = tmp_path / "linelength.txt"
    file.write_text("x"*30 + "\nshort", encoding="utf-8")
    result = ReadTool(project_root=tmp_path).execute({"path": "linelength.txt"})

    assert "30 chars" in result.output
    assert "2 chars" not in result.output
    assert "line 1 of" in result.output


def test_read_oversize_last_line_has_no_next_offset(monkeypatch, tmp_path) -> None:
    """When the truncated line is the last line, there is no next line, so no
    offset= is suggested (it would point past the end)."""
    monkeypatch.setattr(ReadTool, "MAX_CHARS", 10)
    file = tmp_path / "lastline.txt"
    file.write_text("x"*30, encoding="utf-8")
    result = ReadTool(project_root=tmp_path).execute({"path": "lastline.txt"})

    assert "offset=" not in result.output

