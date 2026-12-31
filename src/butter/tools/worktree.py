"""Optional Git worktree Safe Mode for isolated session edits."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


class SafeWorktreeManager:
    """Creates, merges, or discards an isolated ``.butter/worktree/<session_id>``."""

    def __init__(self, workspace_root: Path, session_id: str = "default") -> None:
        self.root = workspace_root.resolve()
        self.session_id = session_id or "default"
        self.worktree_dir = self.root / ".butter" / "worktree" / self.session_id
        self.branch_name = f"butter-safe-{self.session_id}"

    def is_git_repo(self) -> bool:
        try:
            res = subprocess.run(
                ["git", "rev-parse", "--is-inside-work-tree"],
                cwd=str(self.root),
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            return res.returncode == 0 and res.stdout.strip() == "true"
        except Exception:
            return False

    def create(self) -> Path:
        if not self.is_git_repo():
            raise RuntimeError("Safe Worktree Mode requires a Git repository.")
        if self.worktree_dir.is_dir():
            return self.worktree_dir
        self.worktree_dir.parent.mkdir(parents=True, exist_ok=True)
        res = subprocess.run(
            ["git", "worktree", "add", "-B", self.branch_name, str(self.worktree_dir)],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            timeout=10.0,
        )
        if res.returncode != 0:
            raise RuntimeError(res.stderr.strip() or "Failed to create git worktree.")
        return self.worktree_dir

    def merge_back(self) -> list[str]:
        """Copy changed/new files from the safe worktree back to ``self.root`` and clean up."""
        if not self.worktree_dir.is_dir():
            return []
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(self.worktree_dir),
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        merged: list[str] = []
        for line in status.stdout.splitlines():
            if len(line) < 4:
                continue
            code = line[:2]
            rel = line[3:].strip().strip('"')
            if not rel or rel.startswith(".butter/"):
                continue
            src = self.worktree_dir / rel
            dst = self.root / rel
            if "D" in code and not src.exists():
                if dst.is_file():
                    dst.unlink()
                    merged.append(rel)
            elif src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                merged.append(rel)
        self.discard()
        return merged

    def discard(self) -> None:
        if self.worktree_dir.is_dir():
            subprocess.run(
                ["git", "worktree", "remove", "--force", str(self.worktree_dir)],
                cwd=str(self.root),
                capture_output=True,
                text=True,
                timeout=10.0,
            )
            shutil.rmtree(self.worktree_dir, ignore_errors=True)
        subprocess.run(
            ["git", "branch", "-D", self.branch_name],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            timeout=5.0,
        )
