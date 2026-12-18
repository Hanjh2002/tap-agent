"""File-system helpers shared by the tools that modify files (write, edit)."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def atomic_write(path: Path, text: str) -> None:
    """Replace the content of `path` with `text`, all or nothing.

    Guarantees:
    - After the call, `path` holds either the complete new content or, if the
      call raised, exactly its old content (or still does not exist). It is
      never left empty or half-written, which opening the target with "w"
      would risk, since that truncates the file before anything is written.
    - The bytes on disk are `text` encoded as UTF-8, with no newline
      translation: "\\n" stays "\\n" on Windows too.
    - On failure no temp file is left behind, and the original exception is
      re-raised unchanged, so callers can tell errors apart by type
      (UnicodeEncodeError, PermissionError, ...) and word the message for the
      model themselves.

    Known limitations (POSIX only): the target takes the temp file's
    permissions (0o600), and the rename itself is not fsynced to the directory.

    Args:
        path: Target file. Its parent directory must already exist.
        text: Full new content of the file.

    Raises:
        Any error from creating, writing or renaming the temp file.
    """
    # The temp file must be in the same directory as the target: os.replace is
    # an atomic rename only within one volume. Naming it after the target makes
    # a leftover (e.g. after a power cut) easy to trace back.
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp"
    )

    try:
        # os.fdopen takes ownership of fd: leaving the with-block closes it.
        # The file must be closed before os.replace, because Windows cannot
        # rename a file that still has an open handle.
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            # flush moves Python's buffer to the OS; fsync then forces the OS
            # to put it on disk. Without this, a power cut right after the
            # rename could leave the target empty even though the rename
            # reached the disk. A crash of tap itself is safe either way.
            f.flush()
            os.fsync(f.fileno())

        # Called through the module (not "from os import replace") so tests
        # can monkeypatch os.replace.
        os.replace(tmp_name, path)

    # BaseException, not Exception, so Ctrl+C (KeyboardInterrupt) during the
    # write also cleans up the temp file.
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            # A failed cleanup must not replace the original error below.
            pass
        raise
