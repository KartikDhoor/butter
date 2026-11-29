"""Adversarial test corpus and unit tests for WorkspaceGuard."""

import os
from pathlib import Path

import pytest

from butter.permissions import PathEscape, WorkspaceGuard


@pytest.fixture
def workspace_fixture(tmp_path: Path) -> tuple[WorkspaceGuard, Path]:
    """Create a temporary workspace directory and associated WorkspaceGuard."""
    ws = tmp_path / "my_project"
    ws.mkdir()
    guard = WorkspaceGuard(root=ws)
    return guard, ws


class TestWorkspaceGuardLegitimatePaths:
    """Tests for legitimate paths that must always resolve successfully."""

    def test_root_and_empty_paths(self, workspace_fixture: tuple[WorkspaceGuard, Path]) -> None:
        """Verify empty strings and dot resolve to workspace root."""
        guard, root = workspace_fixture
        assert guard.resolve_inside("") == root
        assert guard.resolve_inside("   ") == root
        assert guard.resolve_inside(".") == root
        assert guard.resolve_inside("  .  ") == root

    def test_relative_paths(self, workspace_fixture: tuple[WorkspaceGuard, Path]) -> None:
        """Verify standard relative paths resolve properly inside workspace."""
        guard, root = workspace_fixture
        assert guard.resolve_inside("foo.py") == root / "foo.py"
        assert guard.resolve_inside("src/app.py") == root / "src" / "app.py"
        assert guard.resolve_inside("a/b/c/d.txt") == root / "a" / "b" / "c" / "d.txt"
        assert guard.resolve_inside("./src/app.py") == root / "src" / "app.py"

    def test_quoted_and_whitespace_paths(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        """Verify surrounding quotes and whitespace are stripped safely."""
        guard, root = workspace_fixture
        assert guard.resolve_inside("  'src/app.py'  ") == root / "src" / "app.py"
        assert guard.resolve_inside('  "src/app.py"  ') == root / "src" / "app.py"

    def test_paths_with_spaces_and_unicode(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        """Verify paths with spaces and international characters resolve correctly."""
        guard, root = workspace_fixture
        path_spaces = "my folder/my file.txt"
        assert guard.resolve_inside(path_spaces) == root / "my folder" / "my file.txt"

        path_unicode = "données/файл_👍.txt"
        assert guard.resolve_inside(path_unicode) == root / "données" / "файл_👍.txt"

    def test_absolute_paths_inside_workspace(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        """Verify absolute paths that reside inside the workspace are allowed."""
        guard, root = workspace_fixture
        abs_inside = str(root / "src" / "main.py")
        assert guard.resolve_inside(abs_inside) == root / "src" / "main.py"


class TestWorkspaceGuardAdversarialCorpus:
    """Adversarial escape attempts that MUST raise PathEscape 100% of the time."""

    ADVERSARIAL_PAYLOADS = [
        # Upward traversals
        r"..\..\Windows\System32\drivers\etc\hosts",
        r"../../Windows/System32",
        r"../secret.txt",
        r"src/../../../secret.txt",
        r"a/b/../../../../outside.txt",
        r"a/../../evil.txt",
        r"./../../outside.txt",
        r"sub/../../..",
        # Absolute system paths
        r"C:\Windows\System32\cmd.exe",
        r"C:\Windows",
        r"C:/",
        "D:\\",
        r"/etc/passwd",
        r"/var/log",
        r"/root/.ssh/id_rsa",
        # Windows drive relative escapes
        r"C:escape.txt",
        r"C:Windows/System32",
        # Mixed slashes and tricks
        r"src\..\..\secret.txt",
        r"src/..\..\..\secret.txt",
        r".\..\..\outside.txt",
        r"foo/./../../outside.txt",
        # UNC network share paths
        r"\\server\share\file.txt",
        r"//server/share/file.txt",
    ]

    @pytest.mark.parametrize("payload", ADVERSARIAL_PAYLOADS)
    def test_escape_payloads_raise_path_escape(
        self, payload: str, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        """Property-style test: verify every escape payload raises PathEscape."""
        guard, _ = workspace_fixture
        with pytest.raises(PathEscape) as exc_info:
            guard.resolve_inside(payload)
        assert exc_info.value.attempted_path == payload.strip().strip("'\"")

    def test_symlink_pointing_outside_is_blocked(self, tmp_path: Path) -> None:
        """Verify symlinks pointing outside the workspace are detected and blocked."""
        outside_dir = tmp_path / "outside_dir"
        outside_dir.mkdir()
        secret_file = outside_dir / "secret.txt"
        secret_file.write_text("classified", encoding="utf-8")

        ws = tmp_path / "ws_with_symlink"
        ws.mkdir()
        guard = WorkspaceGuard(root=ws)

        symlink_path = ws / "symlink_to_outside"
        try:
            os.symlink(secret_file, symlink_path)
        except (OSError, NotImplementedError):
            pytest.skip("Symlink creation not permitted in this test environment")

        with pytest.raises(PathEscape):
            guard.resolve_inside("symlink_to_outside")

    def test_symlink_pointing_inside_is_allowed(self, tmp_path: Path) -> None:
        """Verify symlinks pointing within the workspace are allowed."""
        ws = tmp_path / "ws_internal_symlink"
        ws.mkdir()
        target = ws / "target.txt"
        target.write_text("internal", encoding="utf-8")

        symlink_path = ws / "link_to_target.txt"
        try:
            os.symlink(target, symlink_path)
        except (OSError, NotImplementedError):
            pytest.skip("Symlink creation not permitted in this test environment")

        guard = WorkspaceGuard(root=ws)
        resolved = guard.resolve_inside("link_to_target.txt")
        assert resolved == target.resolve()


def test_path_escape_exception_message() -> None:
    """Verify PathEscape message contains the attempted path and workspace root."""
    root = Path("/workspace").resolve()
    exc = PathEscape("../evil.txt", root)
    assert "../evil.txt" in str(exc)
    assert str(root) in str(exc)
    assert exc.attempted_path == "../evil.txt"
    assert exc.root == root
