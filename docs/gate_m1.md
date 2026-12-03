# M1 Gate Review — Phase 1 Audit Report

**Date:** 2026-12-03  
**Scope:** Phase 1 MVP — The Agent Loop with Read Tools (`Part 4, Section 3`)  
**Recommendation:** **PASS-WITH-CONDITIONS**

---

## 1. Quality Suite (`PASS`)

| Check | Command | Result | Exact Output |
| :--- | :--- | :--- | :--- |
| Unit & integration tests | `pytest --tb=short -q` | **PASS** | `215 passed, 2 skipped in 13.81s` |
| Overall coverage | `pytest` (`--cov=butter`) | **PASS** | **91%** (`1496` stmts, `119` miss, `512` branches, `39` partial) |
| Linter | `ruff check .` | **PASS** | `All checks passed!` (0 errors) |
| Type checker | `mypy src/butter` | **PASS** | `Success: no issues found in 25 source files` (0 errors) |

---

## 2. Coverage Floors (`PASS`)

| Package | Floor | Measured | Breakdown | Status |
| :--- | :--- | :--- | :--- | :--- |
| `src/butter/permissions/` | 100% | **100%** | `__init__.py` 100%, `guard.py` 100%, `policy.py` 100% (34/34 stmts, 8/8 branches) | **PASS** |
| `src/butter/tools/` | >= 95% | **96.5%** | `__init__.py` 100%, `base.py` 100%, `executor.py` 98%, `hints.py` 100%, `read_tools.py` 94%, `registry.py` 100%, `repair.py` 95%, `validator.py` 97% | **PASS** |
| `src/butter/agent/` | >= 95% | **98.8%** | `__init__.py` 100%, `loop.py` 100%, `prompts.py` 100%, `repair.py` 0% (2-line re-export stub) | **PASS** |

---

## 3. Safety Pipeline Integrity (`PASS`)

Audited `src/butter/tools/executor.py` (`ToolExecutor.run()`, lines 163–275) and searched `src/butter/` for any direct `.execute(` invocations:

- **Strict 6-step order enforced in `ToolExecutor.run()`:**
  1. **Lookup & Repair/Validate** (`lines 180–219`): unknown tools and `SchemaValidationError` fail early, inject recovery hints, log to `audit_log`, and return `ToolResult(ok=False)`.
  2. **Confine** (`lines 221–237`): `confine_step()` resolves all `DEFAULT_PATH_KEYS | tool.path_parameters` via `WorkspaceGuard.resolve_inside()`. `PathEscape` is caught, hinted, logged, and returned as `ok=False`.
  3. **Permission** (`lines 239–254`): `permission_step()` consults `PermissionPolicy.decide()`. Denied calls are hinted, logged, and returned as `ok=False`.
  4. **Execute** (`lines 256–257`): `execute_step()` wraps `tool.execute()` in `try ... except Exception`, returning `ok=False` on any crash.
  5. **Cap** (`lines 259–264`): `cap_step()` truncates `result.output` to `tool.max_output_chars` and sets `truncated_from`; `inject_error_hint()` runs afterward only on `not final_result.ok`.
  6. **Log** (`lines 266–273`): `log_step()` appends an immutable `AuditEntry` for every path (lookup failure, validate failure, confine failure, permission denied, executed).
- **No bypasses found:** `Select-String` across `src/butter/**/*.py` confirms `src/butter/tools/executor.py:120` is the **only** call site of `tool.execute()`.
- **Minor observation:** `confine_step()` returns early if `ToolExecutor` is instantiated with `guard=None`; in production (`cli.py` and `Agent`), `WorkspaceGuard` is always provided.

---

## 4. Live Hardware Check `[HW]` (`PARTIAL — 1/3 PASS on 3B`)

Executed 3 representative CLI tasks against `D:\butter` with `qwen2.5-coder:3b` (Ollama 0.20.7, GTX 1650 Ti), recorded in `docs/benchmarks.md`:

| # | Category | Prompt | Status | Turns | Calls | Wall (s) | Observation |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | Exploration | "What does this project do? Answer in 3 sentences." | **FAIL** | 1 | 0 | 29.49s | Answered from system prompt text without calling tools |
| 2 | Search | "Find where WorkspaceGuard is defined and used." | **FAIL** | 4 | 3 | 15.19s | Called `list_files('./')` twice and `read_file('./src/WorkspaceGuard.py')`; never used `search_files` |
| 3 | Read-and-explain | "Read pyproject.toml and explain its build and test settings." | **PASS** | 2 | 1 | 34.66s | Read `pyproject.toml` (74 lines) and accurately explained all build/test sections |

---

## 5. Session Persistence (`PASS`)

Tested interactive `butter chat` end-to-end in an isolated workspace with `qwen2.5-coder:3b`:
1. `butter chat --new`: started session `20261203_144206_95471f`, stored secret `BUTTER-M1-7492`, exited cleanly (`Goodbye!`), wrote `20261203_144206_95471f.json` (1,568 bytes).
2. `butter chat` (restart without `--new`): printed `[session] Resumed session 20261203_144206_95471f (3 messages).` and accurately recalled `BUTTER-M1-7492`.

---

## 6. Roadmap Sweep (`PASS-WITH-CONDITION`)

| Session | Commit | Devlog Entry | Status |
| :--- | :--- | :--- | :--- |
| 0.1 – 0.6 | `71577ae` .. `2053c99` | Yes (`docs/devlog.md`) | Committed |
| 1.1 | `0f3cb87` | Yes | Committed |
| 1.2 | `e98373e` | Yes | Committed |
| 1.3 | `6d5b166` | Yes | Committed |
| 1.4 | `1bc094a` | Yes | Committed |
| 1.5 | `1fbe618` | Yes | Committed |
| 1.6 | `745ede7` | Yes | Committed |
| 1.7 | `f4985bd` | Yes | Committed |
| 1.8 | `15484be` | Yes | Committed |
| 1.9 | `02ffadb` | Yes | Committed |
| 1.10 | `3b2a8ac` | Yes | Committed |
| 1.11 | `c3aa0b4` | Yes | Committed |
| 1.12 | **Uncommitted** | Yes | Modified in working tree (6 files) |

---

## 7. Honest Failure Inventory

1. **Zero-tool answers on open-ended exploration (`3B` and `7B`):** Both `qwen2.5-coder:3b` and `qwen2.5-coder:7b-instruct-q4_K_M` answer `"What does this project do?"` in 1 turn with 0 tool calls, paraphrasing the system prompt or guessing from the workspace directory name.
2. **Poor `search_files` selection on `3B`:** When asked to locate a symbol (`handle_*`, `WorkspaceGuard`), `qwen2.5-coder:3b` falls back to `list_files('./')` and guessing file paths rather than invoking `search_files`.
3. **3B non-determinism & post-hint apology on Task 4:** Session 1.12's repeat-call detector successfully broke the 8-repeat loop (stopping at 3 calls / 4 turns in 27.77s), but the 3B model replied with an apology instead of summarizing the `search_files` matches.
4. **Raw JSON tool-call leak during streaming:** When `qwen2.5-coder:3b` emits tool calls as plain JSON text, `on_delta` streams the raw JSON tokens to stdout before `OllamaProvider.chat()` runs `_extract_fallback_tool_calls()` at end-of-stream.
5. **Part 4 Exit Gate (`7B` Tasks 1–4) incomplete:** Only Task 1 was run on `qwen2.5-coder:7b-instruct-q4_K_M` (FAIL, 0 tool calls); Tasks 2–4 have not yet been benchmarked on `7B`.
6. **Session 1.12 uncommitted:** Session 1.12 code/test/doc changes are still uncommitted in the working tree.

---

## Final Gate Decision: `PASS-WITH-CONDITIONS`

Phase 1's architecture, safety pipeline, coverage floors, static checks, and session persistence all pass cleanly. Proceeding to Phase 2 is approved **subject to these conditions**:

1. Commit Session 1.12's pending changes cleanly before opening Session 2.1.
2. Add prompt/few-shot nudges for exploration (`list_files`/`read_file` first) and symbol search (`search_files` first), and buffer/suppress raw JSON tool-call text during `on_delta` streaming.
3. Run the full validation suite (Tasks 1–4) on `qwen2.5-coder:7b-instruct-q4_K_M` to verify the Part 4 M1 exit gate criterion.
