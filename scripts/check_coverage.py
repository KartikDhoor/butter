"""Check per-package coverage gates from a coverage.json report.

Usage:
    python scripts/check_coverage.py coverage.json

Gates (combined statement + branch coverage, percent):
    permissions >= 99.0
    tools       >= 96.5
    session     >= 95.0
    memory      >= 95.0
    health      >= 95.0
    usage       >= 95.0
    planner     >= 95.0
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

GATES: dict[str, float] = {
    "permissions": 99.0,
    "tools": 96.5,
    "session": 95.0,
    "memory": 95.0,
    "health": 95.0,
    "usage": 95.0,
    "planner": 95.0,
    "web": 95.0,
}


def _package_percent(files: dict[str, Any], package: str) -> tuple[float, int, int]:
    prefix = f"src/butter/{package}/"
    covered = 0
    total = 0
    for path, entry in files.items():
        norm = str(path).replace("\\", "/")
        if prefix not in norm:
            continue
        summary = entry.get("summary", {}) if isinstance(entry, dict) else {}
        total += int(summary.get("num_statements", 0)) + int(summary.get("num_branches", 0))
        covered += int(summary.get("covered_lines", 0)) + int(
            summary.get("covered_branches", 0)
        )
    percent = (100.0 * covered / total) if total else 0.0
    return percent, covered, total


def main(argv: list[str]) -> int:
    report_path = Path(argv[1]) if len(argv) > 1 else Path("coverage.json")
    if not report_path.is_file():
        print(f"ERROR: coverage report not found: {report_path}", file=sys.stderr)
        return 2
    data = json.loads(report_path.read_text(encoding="utf-8"))
    files = data.get("files", {})
    failed = False
    for package, gate in GATES.items():
        percent, covered, total = _package_percent(files, package)
        status = "PASS" if percent >= gate else "FAIL"
        print(
            f"{status}: {package}/ coverage {percent:.2f}% "
            f"({covered}/{total}) gate >= {gate:.1f}%"
        )
        if percent < gate:
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
