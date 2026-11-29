# Butter Development Log

## Session 0.1 — 2026-11-29
**Goal:** Create repo, pyproject.toml, src layout, butter --version entry point.

### What happened
- Initialized clean Git repository at `D:\butter`.
- Created project development rules file at `.butter/rules/development.md` matching `BUTTER_Development_Rules.md`.
- Added standard Python `.gitignore` (ignoring compiled files, venvs, and Butter runtime data while keeping `.butter/rules/` committed) and MIT license placeholder.
- Created `pyproject.toml` defining package `butter-agent` (v0.1.0) with standard dependencies, dev dependencies (`pytest`, `ruff`), `butter` console script entry point, and tools config.
- Created package source layout under `src/butter/` with `__init__.py`, `__main__.py`, and `cli.py`.
- Installed package in editable mode (`pip install -e . --no-deps`) and verified `butter --version` prints `butter 0.1.0`.
- Added baseline unit tests in `tests/test_cli.py`; verified all 2 tests pass via `pytest`.
- Ran `ruff check --fix .` and verified `ruff check .` passes cleanly with zero warnings or errors.
- Split merged plan document into the six canonical specification files inside `docs/plan/` (Parts 1 through 6).
- Created this development log and the project roadmap progress tracker (`docs/progress.md`).

### Architecture Decisions (Mini-ADRs)
- **ADR-5 resolved:** `beautifulsoup4` chosen for HTML parsing for Windows-first simplicity (avoids C-extension / compiler requirements on Windows); revisit only if fetch performance becomes a bottleneck.

### What works now
- Repo skeleton is fully functional.
- Editable package installs cleanly and `butter --version` command outputs `butter 0.1.0`.
- Pytest and Ruff test/lint pipeline passes 100%.
- Full specification plan is organized in `docs/plan/`.

### Follow-ups for Session 0.2
- (a) Remove duplicate `BUTTER_Development_Rules.md` at repo root (canonical file is `.butter/rules/development.md`), and (b) add `butter doctor` placeholder note in architecture/backlog (recorded only, not to build yet).

## Session 0.2 — 2026-11-29
**Goal:** Finish tooling setup — ruff, mypy, and pytest fully configured with clean baseline.

### What happened
- Resolved follow-ups from Session 0.1:
  - Removed duplicate `BUTTER_Development_Rules.md` at repository root (canonical copy confirmed at `.butter/rules/development.md`).
  - Added `docs/backlog.md` with a placeholder note for `butter doctor` (deferred to v1.1, recorded only).
- Configured tooling in `pyproject.toml`:
  - `ruff`: line-length 100, target-version py311, lint selection `["E", "F", "I", "W"]`.
  - `mypy`: strict configuration targeting `src/butter` (type annotations, disallow untyped defs, warn unused ignores).
  - `pytest` & `pytest-cov`: test discovery in `tests/`, pythonpath `src`, and automatic coverage reporting with `--cov=butter --cov-report=term-missing`.
- Installed `mypy` and `pytest-cov` into local development environment.
- Expanded `tests/test_cli.py` to 4 baseline tests covering version definition, parser instantiation, default invocation exit code, and `--version` output.
- Verified all tools pass cleanly:
  - `pytest`: 4 passed with coverage reporting.
  - `ruff check .`: 0 errors.
  - `mypy src/butter`: 0 issues found across all source files.
- Documented CI-ready commands in `README.md` for testing, linting, type-checking, and CLI invocation.

### What works now
- Complete development toolchain (`pytest`, `ruff`, `mypy`) is strictly configured and all green.
- `README.md` contains clear CI/developer instructions.
- Backlog is established in `docs/backlog.md`.

### Follow-ups for Session 0.3
- Antigravity IDE workflow: project rules for Butter itself, run/debug configuration.


