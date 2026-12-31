"""Workspace guard for confining all file operations strictly to the workspace root."""

from __future__ import annotations

import difflib
import os
from pathlib import Path


def _suggest_relative_if_similar(attempted_path: str, root: Path) -> str | None:
    """Return a relative-path suggestion if attempted_path looks like a typo of root."""
    norm = attempted_path.replace("\\", "/").strip()
    parts = [p for p in norm.split("/") if p]
    root_name = root.name.lower()
    if not root_name or len(parts) < 2:
        return None
    for idx, seg in enumerate(parts):
        if seg.lower() == root_name:
            continue
        ratio = difflib.SequenceMatcher(None, seg.lower(), root_name).ratio()
        if ratio >= 0.8:
            tail = "/".join(parts[idx + 1 :])
            return tail or "."
    return None


class PathEscape(Exception):
    """Raised when a path resolves outside the workspace boundary."""

    def __init__(self, attempted_path: str, root: Path) -> None:
        self.attempted_path = attempted_path
        self.root = root
        suggestion = _suggest_relative_if_similar(attempted_path, root)
        extra = f' Did you mean "{suggestion}"?' if suggestion else ""
        super().__init__(
            f"Blocked path traversal escape: '{attempted_path}' resolves outside "
            f"the workspace root '{root}'. Hint: All paths must reside within the "
            f"workspace root; use a path relative to the workspace root.{extra}"
        )


class WorkspaceGuard:
    """Enforces directory confinement for all filesystem operations."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()

    def resolve_inside(self, user_path: str | Path) -> Path:
        """Resolve user/tool path and guarantee it is strictly inside the workspace.

        Args:
            user_path: The relative or absolute path supplied by user or model.

        Returns:
            Resolved absolute Path guaranteed to be inside self.root.

        Raises:
            PathEscape: If the resolved path is outside self.root or targets a different drive/host.
        """
        raw_str = str(user_path).strip().strip("'\"")
        if not raw_str or raw_str == ".":
            return self.root

        norm_raw = raw_str.replace("\\", os.sep).replace("/", os.sep)
        candidate = Path(norm_raw)

        # If candidate is absolute or drive-specified, resolve directly;
        # otherwise resolve relative to workspace root.
        if candidate.is_absolute() or candidate.drive:
            resolved = candidate.resolve()
        else:
            resolved = (self.root / candidate).resolve()

        # Check if resolved path is inside self.root (case-insensitive on Windows)
        res_cmp = Path(os.path.normcase(str(resolved)))
        root_cmp = Path(os.path.normcase(str(self.root)))
        if not res_cmp.is_relative_to(root_cmp):
            raise PathEscape(raw_str, self.root)

        return resolved
