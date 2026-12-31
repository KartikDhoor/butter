"""Workspace guard for confining all file operations strictly to the workspace root."""

from __future__ import annotations

import os
from pathlib import Path


class PathEscape(Exception):
    """Raised when a path resolves outside the workspace boundary."""

    def __init__(self, attempted_path: str, root: Path) -> None:
        self.attempted_path = attempted_path
        self.root = root
        super().__init__(
            f"Blocked path traversal escape: '{attempted_path}' resolves outside "
            f"the workspace root '{root}'. Hint: use a path relative to the workspace root."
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
