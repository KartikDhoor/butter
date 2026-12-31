"""Read stamps for the mandatory stale-file guard (Session 7.9).

Butter runs beside an editor, so the user may change a file by hand during a
task. Read tools record the `mtime` and SHA-256 of every file they return.
Write tools compare that stamp with the on-disk file before they apply an
edit, and refuse when the content changed.

The hash is the authority: some Windows filesystems have coarse timestamps,
and a tool that only compares mtime can miss a quick external edit.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


def file_sha256(target: Path) -> str:
    """Return the SHA-256 hex digest of a file's bytes."""
    digest = hashlib.sha256()
    with target.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def content_sha256(content: str) -> str:
    """Return the SHA-256 hex digest of UTF-8 text content."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _clock_label(timestamp: float) -> str:
    """Format a stat timestamp as local HH:MM."""
    return datetime.fromtimestamp(timestamp).strftime("%H:%M")


def _clock_label_ns(mtime_ns: int) -> str:
    """Format a stat timestamp in nanoseconds as local HH:MM."""
    return _clock_label(mtime_ns / 1_000_000_000)


@dataclass(frozen=True)
class FileStamp:
    """State of a file when Butter last read or wrote it."""

    mtime_ns: int
    sha256: str
    read_at: str


class FileStampRegistry:
    """In-memory record of the files read or written in this process."""

    def __init__(self) -> None:
        self._stamps: dict[str, FileStamp] = {}
        self._absent: set[str] = set()

    @staticmethod
    def key(target: Path) -> str:
        """Return the stable registry key for a file path."""
        return Path(os.path.normcase(str(target.resolve()))).as_posix()

    def record(self, target: Path, sha256: str | None = None) -> FileStamp | None:
        """Record the current on-disk state of `target` and return the stamp."""
        key = self.key(target)
        try:
            stat = target.stat()
        except OSError:
            self._stamps.pop(key, None)
            return None
        digest = sha256 if sha256 is not None else file_sha256(target)
        stamp = FileStamp(
            mtime_ns=stat.st_mtime_ns,
            sha256=digest,
            read_at=_clock_label(stat.st_mtime),
        )
        self._stamps[key] = stamp
        self._absent.discard(key)
        return stamp

    def record_content(self, target: Path, content: str) -> None:
        """Record a known post-write content without reading it back."""
        key = self.key(target)
        try:
            mtime_ns = target.stat().st_mtime_ns
        except OSError:
            self._stamps.pop(key, None)
            return
        self._stamps[key] = FileStamp(
            mtime_ns=mtime_ns,
            sha256=content_sha256(content),
            read_at=_clock_label_ns(mtime_ns),
        )
        self._absent.discard(key)

    def forget(self, target: Path) -> None:
        """Drop the stamp and absent note for `target`."""
        key = self.key(target)
        self._stamps.pop(key, None)
        self._absent.discard(key)

    def mark_absent(self, target: Path) -> None:
        """Remember that `target` did not exist when Butter last looked."""
        key = self.key(target)
        if key not in self._stamps:
            self._absent.add(key)

    def was_absent(self, target: Path) -> bool:
        """Return True when Butter observed `target` missing."""
        return self.key(target) in self._absent

    def get(self, target: Path) -> FileStamp | None:
        """Return the stamp for `target`, if any."""
        return self._stamps.get(self.key(target))

    def stale_message(self, target: Path) -> str | None:
        """Return a refusal message when `target` changed since its stamp.

        Returns None when the file has no stamp (never read in this process),
        when the content hash still matches, or when the file is missing.
        """
        key = self.key(target)
        stamp = self._stamps.get(key)
        if stamp is None:
            return None
        try:
            stat = target.stat()
        except OSError:
            return (
                "file changed on disk since last read (the file was removed). "
                "Call read_file before editing."
            )
        if not target.is_file():
            return (
                "file changed on disk since last read (the path is no longer a file). "
                "Call read_file before editing."
            )
        try:
            current_hash = file_sha256(target)
        except OSError:
            return None
        if current_hash == stamp.sha256:
            # Same content: refresh the mtime so a touch does not block writes.
            self._stamps[key] = FileStamp(
                mtime_ns=stat.st_mtime_ns,
                sha256=current_hash,
                read_at=stamp.read_at,
            )
            return None
        return (
            f"file changed on disk since last read (read {stamp.read_at}, "
            f"modified {_clock_label(stat.st_mtime)}). Call read_file before editing."
        )

    def reset(self) -> None:
        """Forget all stamps (used by tests and on a new session)."""
        self._stamps.clear()
        self._absent.clear()


READ_STAMPS = FileStampRegistry()
"""Process-wide read stamps shared by the read and write tools."""
