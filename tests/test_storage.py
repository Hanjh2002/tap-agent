"""Tests for SessionStore and Session: saving a session as JSONL (one message per
line) and loading, listing and reopening it.
"""

from __future__ import annotations

import pytest
import re
import os
from pathlib import Path

from tap.messages import AssistantMessage, ToolCall, ToolResultMessage, UserMessage
from tap.storage import MAX_ID_ATTEMPTS, SessionStore


# ---------- new_session: ID and file creation ----------


def test_new_session_creates_file(tmp_path: Path) -> None:
    store = SessionStore(session_dir=tmp_path)
    session = store.new_session()

    assert session.path.exists()
    assert session.path.suffix == ".jsonl"
    assert session.id == session.path.stem


def test_new_session_ids_are_short_random_hex(tmp_path) -> None:
    """The ID is 10 lowercase hex characters, not a timestamp."""
    store = SessionStore(session_dir=tmp_path)
    session = store.new_session()

    assert isinstance(session.id, str)
    assert len(session.id) == 10
    assert re.fullmatch(r"[0-9a-f]{10}", session.id)


def test_new_session_does_not_reuse_existing_file(monkeypatch, tmp_path) -> None:
    """When the drawn ID already has a file, new_session draws again instead of
    sharing that file, and the old file is left untouched."""
    store = SessionStore(session_dir=tmp_path)

    fe = tmp_path / "a1a1a1a1a1.jsonl"
    fe.write_text("old\n", encoding="utf-8")

    # Force a collision: the first ID drawn is the one that already exists.
    ids = iter(["a1a1a1a1a1", "b1b1b1b1b1"])
    def fake_id(*args, **kwargs):
        return next(ids)
    monkeypatch.setattr("tap.storage.secrets.token_hex", fake_id)

    session = store.new_session()

    assert session.id != "a1a1a1a1a1"
    assert session.id == "b1b1b1b1b1"  # proves it actually drew a second ID
    assert fe.read_text() == "old\n"


def test_new_session_gives_up_after_repeated_collisions(monkeypatch, tmp_path) -> None:
    """If every drawn ID collides, new_session stops after MAX_ID_ATTEMPTS tries
    and raises, instead of looping forever or reusing the old file."""
    store = SessionStore(session_dir=tmp_path)

    fe = tmp_path / "a123456789.jsonl"
    fe.write_text("old\n", encoding="utf-8")

    # Every draw returns the taken ID; record each call to count the attempts.
    attempts = []
    def duplicated_id(*args, **kwargs):
        attempts.append(args)
        return "a123456789"
    monkeypatch.setattr("tap.storage.secrets.token_hex", duplicated_id)

    with pytest.raises(RuntimeError):
        store.new_session()

    # Exactly MAX_ID_ATTEMPTS: raising on the first collision would give 1.
    assert len(attempts) == MAX_ID_ATTEMPTS
    assert fe.read_text() == "old\n"


# ---------- Session.append and SessionStore.load ----------


def test_session_append_writes_line_per_message(tmp_path: Path) -> None:
    store = SessionStore(session_dir=tmp_path)
    session = store.new_session()

    session.append(UserMessage(content="hello"))
    session.append(AssistantMessage(text="hi", stop_reason="end_turn"))

    lines = session.path.read_text().strip().split("\n")
    assert len(lines) == 2


def test_load_roundtrip_preserves_messages(tmp_path: Path) -> None:
    """Writing messages and loading them back gives the same content, tool calls included."""
    store = SessionStore(session_dir=tmp_path)
    session = store.new_session()

    session.append(UserMessage(content="hello"))
    session.append(AssistantMessage(
        text="Let me check",
        tool_calls=(ToolCall(id="c1", name="read", arguments={"path": "x.txt"}),),
        stop_reason="tool_use",
    ))
    session.append(ToolResultMessage(
        tool_call_id="c1",
        name="read",
        content="file content",
        ok=True,
    ))
    session.append(AssistantMessage(text="Done", stop_reason="end_turn"))

    loaded = store.load(session.id)

    assert len(loaded) == 4
    assert loaded[0].role == "user"
    assert loaded[0].content == "hello"
    assert loaded[1].role == "assistant"
    assert loaded[1].tool_calls[0].name == "read"
    assert loaded[1].tool_calls[0].arguments == {"path": "x.txt"}
    assert loaded[2].role == "tool"
    assert loaded[2].ok is True
    assert loaded[3].text == "Done"


def test_load_skips_malformed_lines(tmp_path: Path) -> None:
    """A malformed line (e.g. from a crash in the middle of a write) is skipped;
    load does not fail and the other lines are kept."""
    store = SessionStore(session_dir=tmp_path)
    session = store.new_session()

    session.append(UserMessage(content="ok"))
    # Append one invalid line between two valid ones.
    with session.path.open("a") as f:
        f.write('{"broken": json\n')  # invalid JSON
    session.append(UserMessage(content="also ok"))

    loaded = store.load(session.id)
    assert len(loaded) == 2  # the malformed line is skipped
    assert loaded[0].content == "ok"
    assert loaded[1].content == "also ok"


def test_load_missing_valid_id_raises_file_not_found(tmp_path: Path) -> None:
    """A well-formed ID with no file is "not found", not "malformed": the ID check
    must not reject valid new-style IDs."""
    store = SessionStore(session_dir=tmp_path)

    with pytest.raises(FileNotFoundError, match="a1a1a1a1a1"):
        store.load("a1a1a1a1a1")


def test_load_accepts_legacy_timestamp_id(tmp_path: Path) -> None:
    """Sessions saved by older versions are named by timestamp; they must stay
    loadable after the switch to random hex IDs."""
    store = SessionStore(session_dir=tmp_path)
    # Written by hand: new_session only creates hex IDs.
    file = tmp_path / "20261215-143607.jsonl"
    file.write_text(
        UserMessage(content="old session").model_dump_json() + "\n",
        encoding="utf-8",
    )

    loaded = store.load("20261215-143607")

    assert len(loaded) == 1
    assert loaded[0].content == "old session"


# ---------- open_existing ----------


def test_open_existing_appends_to_same_file(tmp_path: Path) -> None:
    """Reopening a session (what /resume does) appends to the same file instead of
    creating a new one."""
    store = SessionStore(session_dir=tmp_path)
    session = store.new_session()
    session.append(UserMessage(content="original"))

    reopened = store.open_existing(session.id)
    reopened.append(UserMessage(content="continuation"))

    loaded = store.load(session.id)
    assert len(loaded) == 2
    assert loaded[0].content == "original"
    assert loaded[1].content == "continuation"


# ---------- list_sessions ----------


def test_list_sessions_orders_by_last_modified(tmp_path: Path) -> None:
    """Sessions are listed by file modification time, most recent first, not by
    creation order or by ID."""
    store = SessionStore(session_dir=tmp_path)

    s1 = store.new_session()
    s1.append(UserMessage(content="first session"))

    s2 = store.new_session()
    s2.append(UserMessage(content="second session"))

    path1 = tmp_path / f"{s1.id}.jsonl"
    path2 = tmp_path / f"{s2.id}.jsonl"

    # s1 was created first but modified last. Ordering by creation would put s2
    # first, and ordering by the random ID would be right only half the time.
    os.utime(path1, (2000, 2000))
    os.utime(path2, (1000, 1000))

    summaries = store.list_sessions()
    assert len(summaries) == 2
    # Most recently modified first
    assert summaries[0].id == s1.id
    assert summaries[1].id == s2.id


def test_list_sessions_shows_first_user_message(tmp_path: Path) -> None:
    store = SessionStore(session_dir=tmp_path)
    session = store.new_session()
    session.append(UserMessage(content="how do I use async"))
    session.append(AssistantMessage(text="here's how", stop_reason="end_turn"))

    summaries = store.list_sessions()
    assert summaries[0].first_user_message == "how do I use async"
    assert summaries[0].message_count == 2


# ---------- session ID validation ----------


def _plant_file_outside(tmp_path: Path) -> tuple[SessionStore, Path]:
    """Make a store whose session directory is tmp_path/sessions, and a valid
    session file one level up, at tmp_path/evil.jsonl.

    The file is real and readable, so code that lets "../evil" or an absolute path
    through would load it without error; without it, such code would only raise
    FileNotFoundError and the tests below would fail for the wrong reason.
    """
    session_dir = tmp_path / "sessions"
    store = SessionStore(session_dir=session_dir)

    outside_file = tmp_path / "evil.jsonl"
    outside_file.write_text(
        UserMessage(content="secret").model_dump_json() + "\n",
        encoding="utf-8",
    )
    return store, outside_file


def test_load_rejects_parent_traversal_id(tmp_path: Path) -> None:
    """An ID with ".." must not reach a file outside the session directory."""
    store, _ = _plant_file_outside(tmp_path)

    with pytest.raises(ValueError):
        store.load("../evil")


def test_load_rejects_absolute_path_id(tmp_path: Path) -> None:
    """An absolute path as ID must be rejected: joining a directory with an
    absolute path drops the directory, so the file would be read from anywhere."""
    store, _ = _plant_file_outside(tmp_path)

    with pytest.raises(ValueError):
        store.load(str(tmp_path / "evil"))


@pytest.mark.parametrize("session_id", [
    pytest.param("", id="empty"),
    pytest.param("sub/x", id="subdirectory"),
    pytest.param("abcdef1234\n", id="trailing-newline"),
    pytest.param("ABCDEF1234", id="uppercase"),
    pytest.param("abcdef123", id="too-short"),
    pytest.param("abcdef12345", id="too-long"),
    pytest.param("/evil", id="drive-root"),
    pytest.param("٢٠٢٦١٢١٥-١٤٣٦٠٧", id="non-ascii-digits"),
])
def test_load_rejects_malformed_id(tmp_path: Path, session_id: str) -> None:
    """Anything that is not exactly a new-style or timestamp ID raises ValueError,
    even when no such file exists. Each case is a near miss of a valid ID: a
    check that is too loose in one way lets exactly that case through."""
    store = SessionStore(session_dir=tmp_path)

    with pytest.raises(ValueError):
        store.load(session_id)


def test_open_existing_rejects_parent_traversal_id(tmp_path: Path) -> None:
    """open_existing returns a Session that appends to its file, so letting "../evil"
    through would allow writing outside the session directory, not just reading."""
    store, outside_file = _plant_file_outside(tmp_path)
    before = outside_file.read_text(encoding="utf-8")

    with pytest.raises(ValueError):
        store.open_existing("../evil")

    assert outside_file.read_text(encoding="utf-8") == before
