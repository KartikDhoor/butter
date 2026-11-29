"""Baseline tests for Butter CLI and version."""

import pytest

from butter import __version__
from butter.cli import main


def test_version_string() -> None:
    """Test that version string is defined."""
    assert __version__ == "0.1.0"


def test_cli_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    """Test that butter --version outputs the version string and exits 0."""
    with pytest.raises(SystemExit) as exc_info:
        main(["--version"])
    assert exc_info.value.code == 0
    captured = capsys.readouterr()
    assert "butter 0.1.0" in (captured.out + captured.err)
