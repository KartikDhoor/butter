"""Unit tests for built-in read tools: list_files, read_file, search_files."""

from __future__ import annotations

from pathlib import Path

import pytest

from butter.core import Risk, ToolCall
from butter.permissions import PermissionPolicy, WorkspaceGuard
from butter.tools import ToolExecutor
from butter.tools.read_tools import (
    ListFilesTool,
    ReadFileTool,
    SearchFilesTool,
    create_default_registry,
)


@pytest.fixture
def workspace_fixture(tmp_path: Path) -> tuple[WorkspaceGuard, Path]:
    ws = tmp_path / "test_workspace"
    ws.mkdir()
    guard = WorkspaceGuard(root=ws)
    return guard, ws


class TestListFilesTool:
    """Tests for list_files tool."""

    def test_list_files_metadata(self) -> None:
        tool = ListFilesTool()
        assert tool.name == "list_files"
        assert tool.risk == Risk.READ
        assert tool.path_parameters == ("path",)
        assert tool.description
        assert tool.description_short
        assert tool.max_output_chars == 6000

    def test_empty_directory(self, workspace_fixture: tuple[WorkspaceGuard, Path]) -> None:
        guard, root = workspace_fixture
        tool = ListFilesTool(guard=guard)
        res = tool.execute({"path": "."})
        assert res.ok is True
        assert res.output == "(Directory is empty)"

    def test_non_recursive_listing_and_ignored_dirs(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        (root / "src").mkdir()
        (root / "docs").mkdir()
        (root / "README.md").write_text("Butter Agent", encoding="utf-8")
        (root / "setup.py").write_text("import setuptools", encoding="utf-8")
        (root / "données_👍.txt").write_text("Unicode file", encoding="utf-8")

        # Ignored directories
        (root / ".git").mkdir()
        (root / "node_modules").mkdir()
        (root / "__pycache__").mkdir()

        tool = ListFilesTool(guard=guard)
        res = tool.execute({"path": "."})
        assert res.ok is True

        lines = res.output.splitlines()
        # Directories end with "/"
        assert "docs/" in lines
        assert "src/" in lines
        assert "README.md" in lines
        assert "setup.py" in lines
        assert "données_👍.txt" in lines

        # Ignored dirs must not appear
        assert ".git/" not in lines
        assert "node_modules/" not in lines
        assert "__pycache__/" not in lines

    def test_recursive_listing_with_depth(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        sub1 = root / "level1" / "level2" / "level3"
        sub1.mkdir(parents=True)
        (sub1 / "deep.py").write_text("pass", encoding="utf-8")
        (root / "level1" / "shallow.py").write_text("pass", encoding="utf-8")

        tool = ListFilesTool(guard=guard)

        # Depth 1: should not include level3
        res = tool.execute({"path": ".", "recursive": True, "max_depth": 1})
        assert res.ok is True
        assert "level1/" in res.output
        assert "shallow.py" in res.output
        assert "level2/" not in res.output

        # Depth 3: should include deep file
        res3 = tool.execute({"path": ".", "recursive": True, "max_depth": 3})
        assert res3.ok is True
        assert "level1/level2/level3/deep.py" in res3.output

    def test_listing_truncation_over_200_items(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        bulk_dir = root / "bulk"
        bulk_dir.mkdir()
        for i in range(250):
            (bulk_dir / f"file_{i:03d}.txt").write_text("content", encoding="utf-8")

        tool = ListFilesTool(guard=guard)
        res = tool.execute({"path": "bulk"})
        assert res.ok is True
        assert "250" in res.output or "50 more entries not shown" in res.output
        assert res.output.count("file_") == 200

    def test_missing_directory_and_file_as_dir_errors(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        tool = ListFilesTool(guard=guard)

        # Non-existent directory
        res_missing = tool.execute({"path": "does_not_exist"})
        assert res_missing.ok is False
        assert "Directory not found" in res_missing.output

        # Target is a file, not directory
        file_path = root / "test.txt"
        file_path.write_text("hello", encoding="utf-8")
        res_file = tool.execute({"path": "test.txt"})
        assert res_file.ok is False
        assert "Path is a file, not a directory" in res_file.output

        # Path escape directly on tool returns ok=False ToolResult
        res_escape = tool.execute({"path": "../../outside"})
        assert res_escape.ok is False
        assert "Path resolution error" in res_escape.output


class TestReadFileTool:
    """Tests for read_file tool."""

    def test_read_file_metadata(self) -> None:
        tool = ReadFileTool()
        assert tool.name == "read_file"
        assert tool.risk == Risk.READ
        assert tool.path_parameters == ("path",)
        assert tool.description
        assert tool.description_short
        assert tool.max_output_chars == 8000

    def test_read_file_happy_path_with_line_numbers(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        target = root / "sample.py"
        target.write_text("def hello():\n    return 'world'\n", encoding="utf-8")

        tool = ReadFileTool(guard=guard)
        res = tool.execute({"path": "sample.py"})
        assert res.ok is True
        assert "   1| def hello():" in res.output
        assert "   2|     return 'world'" in res.output

    def test_empty_file_and_unicode_filename(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        empty_target = root / "empty.txt"
        empty_target.write_text("", encoding="utf-8")

        tool = ReadFileTool(guard=guard)
        res_empty = tool.execute({"path": "empty.txt"})
        assert res_empty.ok is True
        assert res_empty.output == "(File is empty)"

        unicode_target = root / "fichier_👍.md"
        unicode_target.write_text("# Bonjour le monde", encoding="utf-8")
        res_unicode = tool.execute({"path": "fichier_👍.md"})
        assert res_unicode.ok is True
        assert "# Bonjour le monde" in res_unicode.output

    def test_line_ranges_and_truncation_notice(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        lines = [f"line {i}" for i in range(1, 301)]
        target = root / "long_file.txt"
        target.write_text("\n".join(lines), encoding="utf-8")

        tool = ReadFileTool(guard=guard)

        # Default: lines 1-200 with continuation hint
        res_default = tool.execute({"path": "long_file.txt"})
        assert res_default.ok is True
        assert "   1| line 1" in res_default.output
        assert " 200| line 200" in res_default.output
        assert " 201| line 201" not in res_default.output
        assert (
            "Showing lines 1-200 of 300. Call again with start_line=201 to continue."
            in res_default.output
        )

        # Read range 50 to 70
        res_range = tool.execute({"path": "long_file.txt", "start_line": 50, "end_line": 70})
        assert res_range.ok is True
        assert "  50| line 50" in res_range.output
        assert "  70| line 70" in res_range.output
        assert "  71| line 71" not in res_range.output

    def test_binary_file_detection(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        binary_file = root / "image.png"
        binary_file.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")

        tool = ReadFileTool(guard=guard)
        res = tool.execute({"path": "image.png"})
        assert res.ok is False
        assert "Cannot read binary file" in res.output

    def test_missing_file_and_directory_errors(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        tool = ReadFileTool(guard=guard)

        res_missing = tool.execute({"path": "missing.py"})
        assert res_missing.ok is False
        assert "File not found" in res_missing.output

        res_dir = tool.execute({"path": "."})
        assert res_dir.ok is False
        assert "Path is a directory, not a file" in res_dir.output

        res_empty_path = tool.execute({"path": ""})
        assert res_empty_path.ok is False
        assert "Missing required argument 'path'" in res_empty_path.output

        res_escape = tool.execute({"path": "../../outside.txt"})
        assert res_escape.ok is False
        assert "Path resolution error" in res_escape.output

        # Exceeding 200 line range gets capped to start + 199
        long_f = root / "cap_test.txt"
        long_f.write_text("\n".join([f"l{i}" for i in range(1, 300)]), encoding="utf-8")
        res_capped = tool.execute({"path": "cap_test.txt", "start_line": 1, "end_line": 280})
        assert res_capped.ok is True
        assert " 200| l200" in res_capped.output
        assert " 201| l201" not in res_capped.output


class TestSearchFilesTool:
    """Tests for search_files tool."""

    def test_search_files_metadata(self) -> None:
        tool = SearchFilesTool()
        assert tool.name == "search_files"
        assert tool.risk == Risk.READ
        assert tool.path_parameters == ("path",)
        assert tool.description
        assert tool.description_short
        assert tool.max_output_chars == 6000

    def test_text_search_happy_path(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        (root / "app.py").write_text("def find_me():\n    return 42\n", encoding="utf-8")
        (root / "utils.py").write_text("def helper():\n    find_me()\n", encoding="utf-8")
        (root / "other.txt").write_text("unrelated content", encoding="utf-8")

        tool = SearchFilesTool(guard=guard)
        res = tool.execute({"pattern": "find_me"})
        assert res.ok is True
        assert "app.py:1: def find_me():" in res.output
        assert "utils.py:2: find_me()" in res.output
        assert "other.txt" not in res.output

    def test_regex_search_and_case_sensitivity(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        (root / "test.py").write_text("Alpha = 1\nalpha = 2\n", encoding="utf-8")

        tool = SearchFilesTool(guard=guard)

        # Case insensitive (default)
        res_ci = tool.execute({"pattern": "alpha"})
        assert res_ci.ok is True
        assert "Alpha = 1" in res_ci.output
        assert "alpha = 2" in res_ci.output

        # Case sensitive
        res_cs = tool.execute({"pattern": "Alpha", "case_sensitive": True})
        assert res_cs.ok is True
        assert "Alpha = 1" in res_cs.output
        assert "alpha = 2" not in res_cs.output

        # Regex
        res_regex = tool.execute({"pattern": r"^alpha\s*=", "regex": True})
        assert res_regex.ok is True
        assert "alpha = 2" in res_regex.output

    def test_glob_filter_and_ignored_directories(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        (root / "code.py").write_text("secret_token = 'xyz'", encoding="utf-8")
        (root / "code.js").write_text("const secret_token = 'xyz';", encoding="utf-8")

        # In ignored directory
        git_dir = root / ".git"
        git_dir.mkdir()
        (git_dir / "config.py").write_text("secret_token = 'xyz'", encoding="utf-8")

        tool = SearchFilesTool(guard=guard)
        res = tool.execute({"pattern": "secret_token", "glob": "*.py"})
        assert res.ok is True
        assert "code.py:1:" in res.output
        assert "code.js" not in res.output
        assert ".git" not in res.output

    def test_invalid_regex_returns_clean_error(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        tool = SearchFilesTool(guard=guard)
        res = tool.execute({"pattern": "[unclosed bracket", "regex": True})
        assert res.ok is False
        assert "Invalid regular expression" in res.output

    def test_no_matches_found(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        (root / "doc.txt").write_text("just normal text", encoding="utf-8")
        tool = SearchFilesTool(guard=guard)
        res = tool.execute({"pattern": "non_existent_symbol"})
        assert res.ok is True
        assert "No matches found for pattern 'non_existent_symbol'" in res.output

    def test_search_truncation_over_40_matches(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        content = "\n".join([f"match_target_{i}" for i in range(55)])
        (root / "massive.txt").write_text(content, encoding="utf-8")

        tool = SearchFilesTool(guard=guard)
        res = tool.execute({"pattern": "match_target"})
        assert res.ok is True
        assert "... and 15 more matches not shown." in res.output
        assert res.output.count("massive.txt:") == 40

    def test_search_single_file_and_binary_skipping(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        single = root / "single.py"
        single.write_text("targeted_match = True", encoding="utf-8")

        # Binary file in workspace should be skipped
        bin_f = root / "blob.bin"
        bin_f.write_bytes(b"\x00\x01\x02targeted_match\x00")

        tool = SearchFilesTool(guard=guard)

        # Search against single file
        res_single = tool.execute({"pattern": "targeted_match", "path": "single.py"})
        assert res_single.ok is True
        assert "single.py:1: targeted_match = True" in res_single.output

        # Search directory with binary file present
        res_dir = tool.execute({"pattern": "targeted_match", "path": "."})
        assert res_dir.ok is True
        assert "single.py:1:" in res_dir.output
        assert "blob.bin" not in res_dir.output

    def test_search_errors_empty_pattern_missing_path_escape(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        tool = SearchFilesTool(guard=guard)

        # Empty pattern
        res_empty = tool.execute({"pattern": ""})
        assert res_empty.ok is False
        assert "Missing required argument 'pattern'" in res_empty.output

        # Missing path
        res_missing = tool.execute({"pattern": "abc", "path": "non_existent_folder"})
        assert res_missing.ok is False
        assert "Search path not found" in res_missing.output

        # Direct escape
        res_esc = tool.execute({"pattern": "abc", "path": "../../outside"})
        assert res_esc.ok is False
        assert "Path resolution error" in res_esc.output


class TestDefaultRegistryAndExecutorEndToEnd:
    """End-to-end integration tests through ToolExecutor with PermissionPolicy."""

    def test_create_default_registry_factory(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        registry = create_default_registry(guard=guard, root=root)

        assert len(registry) == 3
        assert registry.list_names() == ["list_files", "read_file", "search_files"]
        assert isinstance(registry["list_files"], ListFilesTool)
        assert isinstance(registry["read_file"], ReadFileTool)
        assert isinstance(registry["search_files"], SearchFilesTool)

    def test_end_to_end_list_files_through_executor(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        (root / "main.py").write_text("print('hello')", encoding="utf-8")

        registry = create_default_registry(guard=guard, root=root)
        policy = PermissionPolicy()  # auto-allows READ
        executor = ToolExecutor(registry=registry, policy=policy, guard=guard)

        call = ToolCall(id="c1", name="list_files", arguments={"path": "."})
        res = executor.run(call)

        assert res.ok is True
        assert "main.py" in res.output
        assert len(executor.audit_log) == 1
        assert executor.audit_log[0].step == "executed"
        assert executor.audit_log[0].decision is not None
        assert executor.audit_log[0].decision.allowed is True

    def test_end_to_end_read_file_through_executor(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        (root / "app.py").write_text("x = 10\ny = 20\n", encoding="utf-8")

        registry = create_default_registry(guard=guard, root=root)
        policy = PermissionPolicy()
        executor = ToolExecutor(registry=registry, policy=policy, guard=guard)

        call = ToolCall(id="c2", name="read_file", arguments={"path": "app.py"})
        res = executor.run(call)

        assert res.ok is True
        assert "   1| x = 10" in res.output
        assert "   2| y = 20" in res.output
        assert executor.audit_log[0].step == "executed"

    def test_end_to_end_search_files_through_executor(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        (root / "calc.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")

        registry = create_default_registry(guard=guard, root=root)
        policy = PermissionPolicy()
        executor = ToolExecutor(registry=registry, policy=policy, guard=guard)

        call = ToolCall(
            id="c3",
            name="search_files",
            arguments={"pattern": "def add", "path": "."},
        )
        res = executor.run(call)

        assert res.ok is True
        assert "calc.py:1: def add(a, b): return a + b" in res.output
        assert executor.audit_log[0].step == "executed"

    def test_end_to_end_path_escape_blocked_for_all_read_tools(
        self, workspace_fixture: tuple[WorkspaceGuard, Path]
    ) -> None:
        guard, root = workspace_fixture
        registry = create_default_registry(guard=guard, root=root)
        policy = PermissionPolicy()
        executor = ToolExecutor(registry=registry, policy=policy, guard=guard)

        escape_path = "../../Windows/System32"

        # 1. list_files
        res_list = executor.run(ToolCall("c_esc1", "list_files", {"path": escape_path}))
        assert res_list.ok is False
        assert "Path confinement escape blocked" in res_list.output

        # 2. read_file
        res_read = executor.run(ToolCall("c_esc2", "read_file", {"path": escape_path}))
        assert res_read.ok is False
        assert "Path confinement escape blocked" in res_read.output

        # 3. search_files
        res_search = executor.run(
            ToolCall("c_esc3", "search_files", {"pattern": "secret", "path": escape_path})
        )
        assert res_search.ok is False
        assert "Path confinement escape blocked" in res_search.output

        # All blocked at confine_failed step
        assert len(executor.audit_log) == 3
        for entry in executor.audit_log:
            assert entry.step == "confine_failed"
            assert entry.decision is None
