"""Test atomic_write and the write/edit tools that depend on it.

Invariant: after a write, the file on disk is either the complete new content
or exactly the old content, never something in between (empty or partial).
Opening the target with mode "w" breaks this, because the OS truncates the
file to 0 bytes at open time, before anything is written.
"""

from __future__ import annotations

from pathlib import Path
import os

import pytest

from tap.tools._file_system import atomic_write
from tap.tools.edit import EditTool
from tap.tools.write import WriteTool


# ---------- atomic_write ----------

def test_atomic_write_creates_new_file(tmp_path) -> None:
    file = tmp_path / "new.txt"
    
    atomic_write(file, "hello")

    assert file.read_text(encoding="utf-8") == "hello"


def test_atomic_write_replaces_content_exactly(tmp_path) -> None:
    """Bytes on disk equal the text given: no "\\n" -> "\\r\\n" translation on
    Windows, and no temp file is left next to the target."""
    file = tmp_path / "existing.txt"
    file.write_text("OLD", encoding="utf-8")

    atomic_write(file, "a\nb")

    # Compare bytes, not text: read_text() would translate line endings back
    # and hide a "\r\n" written to disk.
    assert file.read_bytes() == b"a\nb"
    assert [p.name for p in tmp_path.iterdir()] == ["existing.txt"]


def test_atomic_write_keeps_original_when_encoding_fails(tmp_path) -> None:
    """A failure while writing must leave the old content untouched.

    "\\ud800" is a lone surrogate: a valid Python str that UTF-8 cannot encode,
    so the error happens after the file is opened but before it is complete.
    """
    file = tmp_path / "encodefail.txt"
    file.write_text("ORIGINAL", encoding="utf-8")

    with pytest.raises(UnicodeEncodeError):
        atomic_write(file, "new\ud800")

    assert file.read_bytes() == b"ORIGINAL"
    # The temp file must be cleaned up on failure. This only means something
    # for an implementation that creates a temp file in the first place.
    assert [p.name for p in tmp_path.iterdir()] == ["encodefail.txt"]


def test_atomic_write_keeps_original_when_replace_fails(monkeypatch, tmp_path) -> None:
    """If the final swap fails (e.g. the target is locked by another process on
    Windows), the old content survives, the error propagates, and the temp file
    is removed.

    The content is valid ("NEW") so that os.replace is the only step that fails.
    """
    file = tmp_path / "replacefail.txt"
    file.write_text("ORIGINAL", encoding="utf-8")

    # Patching the attribute on the os module only works if atomic_write calls
    # os.replace(...) rather than a name bound by "from os import replace".
    def fake_replace(src, dst):
        raise PermissionError("simulated: target is locked")
    monkeypatch.setattr(os, "replace", fake_replace)

    with pytest.raises(PermissionError):
        atomic_write(file, "NEW")

    assert file.read_bytes() == b"ORIGINAL"
    assert [p.name for p in tmp_path.iterdir()] == ["replacefail.txt"]


def test_atomic_write_temp_file_in_same_directory(monkeypatch, tmp_path) -> None:
    """The temp file is created next to the target and swapped in with exactly
    one os.replace.

    os.replace is an atomic rename only within one volume; a temp file in the
    system temp directory may sit on another drive, where the rename fails.
    """
    file = tmp_path / "target.txt"
    file.write_text("OLD", encoding="utf-8")

    # Record each call, then delegate to the real os.replace so the write
    # still completes.
    real_replace = os.replace
    calls = []

    def recording_replace(src, dst):
        calls.append((src, dst))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", recording_replace)

    atomic_write(file, "NEW")

    assert len(calls) == 1
    src, dst = calls[0]
    assert Path(src).parent == file.parent
    assert file.read_text(encoding="utf-8") == "NEW"


# ---------- tools that write through atomic_write ----------

def test_edit_tool_keeps_original_when_write_fails(tmp_path):
    """A write error is reported to the model as ok=False instead of escaping
    the tool, and the file keeps its content."""
    file = tmp_path / "original.txt"
    file.write_text("hello world", encoding="utf-8")

    result = EditTool(project_root=tmp_path).execute({
        "path": "original.txt",
        "edits": [{"old": "world", "new": "w\ud800"}],
    })

    assert result.ok is False
    assert file.read_bytes() == b"hello world"
    assert "not changed" in result.output


def test_write_tool_keeps_original_when_write_fails(tmp_path) -> None:
    """Same contract as for edit: ok=False, old content kept."""
    file = tmp_path / "writefail.txt"
    file.write_text("ORIGINAL", encoding="utf-8")

    result = WriteTool(project_root=tmp_path).execute({
        "path": "writefail.txt",
        "content": "new\ud800"
    })

    assert result.ok is False
    assert file.read_bytes() == b"ORIGINAL"
    assert "not changed" in result.output


def test_write_tool_writes_content_verbatim(tmp_path) -> None:
    """write stores exactly the bytes of the content the model sent; on
    Windows it must not turn "\\n" into "\\r\\n"."""
    file = tmp_path / "verbatim.txt"
    file.write_text("ORIGINAL", encoding="utf-8")

    result = WriteTool(project_root=tmp_path).execute({
        "path": "verbatim.txt",
        "content": "a\nb"
    })

    assert result.ok is True
    assert file.read_bytes() == b"a\nb"
