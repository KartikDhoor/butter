"""Test isolation for the process-wide read-stamp registry (Session 7.9)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from butter.tools.staleness import READ_STAMPS


@pytest.fixture(autouse=True)
def _reset_read_stamps() -> Iterator[None]:
    """Give every test a clean stale-file registry."""
    READ_STAMPS.reset()
    yield
    READ_STAMPS.reset()


@pytest.fixture(autouse=True)
def _isolate_usage_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never write usage.jsonl or usage.db into the real ~/.butter (Session 7.18)."""
    monkeypatch.setenv("BUTTER_HOME", str(tmp_path / "butter-home"))
