---
name: write-and-run-tests
description: Write focused unit tests and verify them with the test runner.
triggers: [pytest, unittest, test, tests]
---
## compact
1. Read the target module first with `read_file`.
2. Write minimal tests covering normal + edge cases in `test_<module>.py`.
3. Run `python -m pytest -q` (or `python -m unittest`) and fix any failure before finishing.

## full
1. Inspect the target module's public functions and error paths using `read_file` or `get_file_outline`.
2. Create or update `test_<module>.py` with deterministic unit tests (normal cases, boundary values, and error cases).
3. Run the test suite via `run_command` (`python -m pytest -q` or `python -m unittest`) and verify exit code 0.
4. If a test fails, read the traceback, fix the root cause, and re-run until green.
