# Butter v1.0.0 Release Checklist

> **Status:** Draft (`TODO(user):` execute release-time steps when ready to ship).

## 1. Pre-Release Gates (Local Verification)
- [x] Security review checklist signed off in [docs/security.md](security.md) (Session 6.10).
- [x] Version single-sourced in `src/butter/__init__.py` and wired into `pyproject.toml` via `[tool.setuptools.dynamic]` (Session 6.13).
- [x] `CHANGELOG.md` created for `1.0.0rc1` (Session 6.13).
- [ ] Run `ruff check . --no-cache` and confirm zero errors.
- [ ] Run `mypy src/butter --no-incremental --no-sqlite-cache` and confirm zero errors.
- [ ] Run `python -m pytest --tb=short -q` and confirm all non-hardware tests pass.
- [ ] Run `python scripts/check_coverage.py` and confirm coverage floors (`permissions >= 99.0%`, `tools >= 96.5%`, `session >= 95.0%`).
- [ ] In `vscode-extension/`, run `npm ci --offline`, `npm run compile`, `npm run lint`, and `npm test`.

## 2. Release Blockers & Open Pre-Release Items (`TODO(user)`)
### Open Validation & Manual Gates (Release Blockers)
- [ ] **Session 3.15 (Phase 3 Gate M3):** Long live session compaction, repeat Gemini suite run, raw provider finish-reason logging on every run, and manual `/undo` test.
- [ ] **Session 4.13 (Phase 4 Gate):** Live web Task 7 and W1–W3 passing on 7B and Gemini, closing the Phase 4 Exit Gate.
- [ ] **Session 5.9 / 5.3–5.9 Manual Terminal Check:** Tab completion, Up-arrow history, spinner, 80/160 columns, `Alt+Enter`/`Ctrl+J`, pasted multi-line input, and live footer after `/mode` in Windows Terminal and `cmd.exe`.
- [ ] **Session 5.17 [HW]:** Full 10-task suite on 7B and on Gemini (`docs/benchmarks.md`).

### Pre-Release Tasks (`TODO(user)`)
- [ ] **Session 6.11 [HW]:** Complete beta testing with 3 friends on different hardware and collect issue list.
- [ ] **Session 6.12:** Fix top beta issues and re-run gates.
- [ ] **LICENSE:** Replace the 3-line MIT placeholder in `LICENSE` with the full MIT License text (`TODO(user)`).
- [ ] **VS Code Extension:** Run live Extension Development Host checks for `butter.openTerminal`, `butter.askSelection`, and `butter.diffLatestBackup`, and bump `vscode-extension/package.json` version if releasing together (`TODO(user)`).
- [ ] **Launch Post:** Fill in all `TODO(user):` URLs and terminal recording in [docs/launch-post.md](launch-post.md).

## 3. Release Candidate (`v1.0.0-rc1`) — `TODO(user)`
- [ ] Confirm clean working tree (`git status`).
- [ ] Create annotated tag `v1.0.0-rc1` (`TODO(user)`).
- [ ] Build wheel & sdist and verify with `twine check dist/*` (`TODO(user)`).
- [ ] Smoke-test install in a fresh temporary virtual environment (`TODO(user)`).

## 4. Final Release (`v1.0.0`) — `TODO(user)`
- [ ] Update `__version__` in `src/butter/__init__.py` from `"1.0.0rc1"` to `"1.0.0"` and update `CHANGELOG.md` + `tests/test_cli.py`.
- [ ] Re-run all verification gates in Section 1.
- [ ] Tag `v1.0.0` (`TODO(user)`).
- [ ] Publish Python package to PyPI (`TODO(user)`).
- [ ] Package/publish VS Code extension `.vsix` (`TODO(user)`).
- [ ] Publish launch post from [docs/launch-post.md](launch-post.md) (`TODO(user)`).
