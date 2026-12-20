# Contributing to Butter

Thanks for helping. Butter stays small on purpose: readable-over-clever code,
plain tests, and decisions written down.

## Set up a development environment

Requires Python 3.11 or newer.

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows
source .venv/bin/activate         # Linux / macOS
python -m pip install -e ".[dev,mcp]"
```

Run the checks from the repository root:

```bash
python -m ruff check .
python -m mypy src/butter
python -m pytest
```

On Windows, use `python -m pytest` (not bare `pytest`).

`pytest` writes coverage for `src/butter`. The coverage gates are:

| Package | Gate |
| :--- | :--- |
| `src/butter/permissions/` | 99% |
| `src/butter/tools/` | 96.5% |
| `src/butter/session/` | 95% |

Locally you can check them from a JSON report:

```bash
python -m pytest --cov=butter --cov-report=json
python scripts/check_coverage.py coverage.json
```

CI runs the same checks on Windows and Linux for Python 3.11, 3.12, and 3.13
(`.github/workflows/ci.yml`).

## Code style

- Readable over clever. Prefer a clear function over a dense one-liner.
- Type hints on new functions; `mypy` runs in strict mode on `src/butter`.
- Keep tool calls on the executor path (`ToolExecutor.run`). Never call
  `tool.execute(...)` directly from agent code.
- Add tests for behavior changes. Safety code (permissions, guard, denylist)
  is tested hardest.

## Architecture decisions (ADRs)

- Every architecture change that matters gets an ADR in `docs/adr/`.
- Use the next number: `ADR-<n>-<short-title>.md`.
- Include: status, date, session, context, options considered, decision, and
  consequences.
- If a new ADR replaces an old one, mark the old one `Superseded by ADR-<n>`.

Existing ADRs: `docs/adr/ADR-12-search-backend.md` (superseded) and
`docs/adr/ADR-13-search-backends.md`.

## Commit and change process

- Keep changes focused; one topic per commit when possible.
- Update `docs/devlog.md` with what changed and how it was checked.
- Update `docs/progress.md` only for work that is actually done.
- Do not commit secrets, `.butter/` runtime data, or build output.
- Report what you tested, what failed, and what you could not test.

## Reporting a problem

Include the `butter --version` output, the provider and model, the steps to
reproduce, and the session log path if relevant. Do not paste API keys; logs
are masked, but check before posting. Safety issues get priority over features.

## License

By contributing, you agree your changes are licensed under the MIT license
(see `LICENSE`).
