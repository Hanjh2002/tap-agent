"""Session persistence — JSONL append-only.

Each session is one JSONL file in `session_dir`, named by a random ID of 10 hex
characters:
    ./.tap-sessions/3f9a0c21be.jsonl   (default; override with --session-dir)
Sessions created by older versions are named by timestamp (`20260811-152430.jsonl`);
they are still listed and can be resumed.

Each line is one Message serialized via pydantic. Append-only format:
- Write each message as soon as it happens (don't wait for the session to end)
- Crash mid-way → the session still has all messages up to that point
- No complex locking needed since it's one file per session, one writing process

The system prompt and tool definitions are not stored — only the transcript. The
system prompt is rebuilt on resume from the repo's current AGENTS.md.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
import secrets

from pydantic import BaseModel, ConfigDict

from tap.messages import (
    AssistantMessage,
    Message,
    ToolResultMessage,
    UserMessage,
)

# How many random IDs new_session tries before giving up. With 16**10 possible IDs,
# even one collision is very unlikely, so reaching this limit means something is
# wrong (for example a broken random source), not bad luck.
MAX_ID_ATTEMPTS = 10

# The only session IDs load and open_existing accept: 10 lowercase hex characters
# (what new_session creates) or a timestamp like 20261215-143607 (sessions created
# by older versions). The ID comes from the user and becomes part of a file path,
# so anything else, such as "../x" or an absolute path, could read or write a file
# outside the session directory. [0-9] instead of \d, because \d also matches
# non-ASCII digits. Use with fullmatch: re.match would accept a longer string, and
# a "$" anchor would still accept one trailing newline.
SESSION_ID_PATTERN = re.compile(r"(?:[0-9a-f]{10}|[0-9]{8}-[0-9]{6})")


class SessionSummary(BaseModel):
    """Short metadata for one session — shown in /sessions."""
    model_config = ConfigDict(frozen=True)

    id: str
    first_user_message: str  # the first thing the user typed, truncated
    message_count: int
    updated_at: datetime


def _deserialize_message(data: dict) -> Message:
    """Dispatch on the role field because Message is a Union."""
    role = data.get("role")
    if role == "user":
        return UserMessage.model_validate(data)
    if role == "assistant":
        return AssistantMessage.model_validate(data)
    if role == "tool":
        return ToolResultMessage.model_validate(data)
    raise ValueError(f"Unknown message role: {role!r}")


class Session:
    """An open session — messages can be appended to its JSONL file."""

    def __init__(self, path: Path, id: str):
        self._path = path
        self.id = id

    @property
    def path(self) -> Path:
        return self._path

    def append(self, message: Message) -> None:
        """Write one message to the file, flushing immediately so it survives a crash."""
        line = message.model_dump_json()
        with self._path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")


class SessionStore:
    """Manages the directory holding session files."""

    def __init__(self, session_dir: Path):
        self._dir = session_dir
        self._dir.mkdir(parents=True, exist_ok=True)

    def new_session(self) -> Session:
        """Create a new session with a random 10-hex-character ID and an empty file.

        Never reuses an existing file: if the ID is already taken, a new one is
        drawn, up to MAX_ID_ATTEMPTS times. Raises RuntimeError if every attempt
        collides.
        """
        for _ in range(MAX_ID_ATTEMPTS):
            session_id = secrets.token_hex(5)  # 5 bytes = 10 hex characters
            path = self._dir / f"{session_id}.jsonl"

            try:
                # exist_ok=False makes the OS check and create in one step: if the
                # file already exists it raises instead of reusing it. Checking
                # path.exists() first would leave a gap where another tap process
                # could create the same file in between.
                path.touch(exist_ok=False)
                return Session(path=path, id=session_id)
            except FileExistsError:
                continue

        raise RuntimeError(
            f"Could not create a new session: all {MAX_ID_ATTEMPTS} random IDs "
            f"were already taken in {self._dir}."
        )

    def open_existing(self, session_id: str) -> Session:
        """Reopen a past session to keep appending to the same file.

        Raises ValueError if the ID is malformed, FileNotFoundError if it is
        well-formed but no such session exists.
        """
        path = self._session_path(session_id)
        if not path.exists():
            raise FileNotFoundError(f"Session not found: {session_id}")
        return Session(path=path, id=session_id)

    def load(self, session_id: str) -> list[Message]:
        """Read all messages of a past session, used by /resume and /show.

        Raises ValueError if the ID is malformed, FileNotFoundError if it is
        well-formed but no such session exists.
        """
        path = self._session_path(session_id)
        if not path.exists():
            raise FileNotFoundError(f"Session not found: {session_id}")

        messages: list[Message] = []
        with path.open("r", encoding="utf-8") as f:
            for line_num, line in enumerate(f, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                    messages.append(_deserialize_message(data))
                except (json.JSONDecodeError, ValueError) as e:
                    # Skip a corrupt line — possibly from a crash mid-write.
                    # Log to stderr if needed; don't raise, since the user wants to resume.
                    print(
                        f"[warn] Skipping malformed line {line_num} in {path.name}: {e}"
                    )
        return messages

    def list_sessions(self) -> list[SessionSummary]:
        """List all past sessions, most recently modified first.

        Session IDs are random, so the file name says nothing about age; the order
        comes from each file's modification time, the same value /sessions shows
        as "updated".
        """
        summaries: list[SessionSummary] = []
        # Sorting by name first is the tie-breaker: sorted() is stable, so sessions
        # with the same modification time keep this name order after the sort
        # below, and the listing is the same on every run.
        for path in sorted(self._dir.glob("*.jsonl")):
            session_id = path.stem
            summary = self._summarize(path, session_id)

            if summary is not None:
                summaries.append(summary)

        return sorted(
            summaries,
            key=lambda s: s.updated_at,
            reverse=True
        )

    def _summarize(self, path: Path, session_id: str) -> SessionSummary | None:
        """Skim the file to get the first user message + count."""
        first_user: str = "(empty)"
        count = 0
        try:
            with path.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    count += 1
                    if first_user == "(empty)":
                        try:
                            data = json.loads(line)
                            if data.get("role") == "user":
                                content = data.get("content", "")
                                # Truncate for brevity
                                first_user = (
                                    content[:60] + "..." if len(content) > 60 else content
                                )
                        except json.JSONDecodeError:
                            continue
        except OSError:
            return None

        updated_at = datetime.fromtimestamp(path.stat().st_mtime)
        return SessionSummary(
            id=session_id,
            first_user_message=first_user,
            message_count=count,
            updated_at=updated_at,
        )

    def _session_path(self, session_id: str) -> Path:
        """Return the file path for a session ID typed by the user.

        Raises ValueError unless the ID matches SESSION_ID_PATTERN. Only IDs with
        no path separators or ".." get through, so the returned path is always a
        file directly inside the session directory.
        """
        if SESSION_ID_PATTERN.fullmatch(session_id) is None:
            raise ValueError(
                f"Invalid session ID {session_id!r}: expected 10 lowercase hex "
                f"characters (like 3f9a0c21be) or a timestamp (like 20261215-143607)."
            )
        return self._dir / f"{session_id}.jsonl"
