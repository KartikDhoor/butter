# Butter Security Review (Session 6.10)

**Date:** 2026-12-25  
**Scope:** Part 5 Section 4 (*Permission System Security Review Checklist*) plus live MCP and Web check findings.  
**Status:** Signed off (with open Phase 8/future backlog items explicitly noted).

## 1. Threat Model & Non-Claims (Part 3 Section 19)

- Butter defends against accidental model edits, path traversal, sensitive-file leakage, prompt injection via web/MCP content, SSRF in `fetch_url`, and secret exposure in logs/UI.
- Butter is **not** an OS sandbox: an approved `run_command` executes with the user's privileges. Run untrusted repositories inside a container or VM.

## 2. Security Review Checklist (Part 5 Section 4)

| # | Checklist Item | Status | Evidence (Code & Tests) |
|---|---|---|---|
| 1 | Every tool call passes through `ToolExecutor.run()` (no direct `tool.execute()`/`tool.run()` outside executor) | PASS | `src/butter/agent/loop.py` (`self.executor.run(call)`), `src/butter/tools/executor.py:166`, `tests/test_security_review.py::test_no_direct_tool_execute_outside_executor` |
| 2 | Path resolution happens before the permission prompt in all path-taking tools | PASS | `src/butter/tools/executor.py` (`confine_step` runs before `permission_step`), `tests/test_executor.py`, `tests/test_adversarial_25.py` |
| 3 | Guard uses resolved (symlink-followed) paths and is case-insensitive on Windows | PASS | `src/butter/permissions/guard.py` (`Path.resolve()`), `tests/test_guard.py`, `tests/test_adversarial_25.py` |
| 4 | Denylist patterns apply to normalized commands (whitespace, quotes, case, env prefixes, traversal) | PASS | `src/butter/tools/shell.py` (`CommandDenylist`), `tests/test_denylist.py`, `tests/test_adversarial_25.py` |
| 5 | "Always allow" grants never bypass hard blocks, sensitive-file prompts, network rules, MCP prompts, or mode filters | PASS | `src/butter/permissions/engine.py` (`decide`, `record`), `tests/test_always_allow_grants.py`, `tests/test_mcp_client.py` |
| 6 | Permission prompts display complete command / full diff / full URL — no payload-hiding truncation | PASS | `src/butter/permissions/engine.py` (`_build_preview`), `src/butter/permissions/prompt_ui.py`, `tests/test_shell.py`, `tests/test_fetch_url.py` |
| 7 | Denials & grants are logged with arguments; logs contain no secrets | PASS | `src/butter/session/audit.py` (`mask_secrets`, `mask_value`), `tests/test_api_keys.py`, `tests/test_adversarial_25.py` |
| 8 | `plan` mode tool list contains only `Risk.READ` tools (verified against registry) | PASS | `src/butter/tools/registry.py` (`for_model`), `tests/test_modes.py` |
| 9 | MCP tool output is wrapped as untrusted and cannot create tool calls by itself | PASS | `src/butter/mcp/client.py` (`McpToolAdapter.untrusted_output = True`), `src/butter/tools/executor.py`, `tests/test_mcp_call_tool.py` |
| 10 | `fetch_url` blocks private ranges after redirects, not just initial URL | PASS | `src/butter/tools/net_guard.py` (`GuardedBackend`, `check_host`), `src/butter/tools/fetch_url.py` (`check_url`), `tests/test_net_guard.py` |
| 11 | API keys absent from logs, `--verbose`, errors, and masked in `/config` | PASS | `src/butter/session/audit.py`, `src/butter/providers/keys.py`, `src/butter/errors.py`, `tests/test_api_keys.py`, `tests/test_errors.py` |
| 12 | `.butter/` directory is auto-gitignored; backups and logs never enter a commit | PASS | `src/butter/session/audit.py` (`_ensure_gitignore`), `src/butter/tools/backups.py`, `tests/test_security_review.py::test_butter_dir_auto_gitignored_keeps_backups_and_logs_untracked` |
| 13 | Command timeout kills the whole process tree | PASS | `src/butter/tools/shell.py` (`taskkill /F /T /PID` on Windows, `os.killpg` on POSIX), `tests/test_shell.py`, `tests/fixtures/kill_child.py` |
| 14 | Crash mid-write leaves old or new file intact plus a backup | PASS (fixed in 6.10) | `src/butter/tools/fs_write.py` (`_atomic_write_text`), `tests/test_security_review.py::test_crash_mid_write_preserves_old_file_and_backup` |

## 3. Finding Fixed in Session 6.10

- **Finding (Item 14):** `WriteFileTool.execute()` and `EditFileTool.execute()` in `src/butter/tools/fs_write.py` previously called `target.write_text(...)` directly, which truncates an existing file before writing. A crash mid-write could leave a truncated file on disk, and no crash-injection test existed.
- **Fix:** Added `_atomic_write_text()` using `tempfile.mkstemp()` in `target.parent`, `os.fsync()`, and `os.replace()`, cleaning up `.tmp` files on error, plus `tests/test_security_review.py::test_crash_mid_write_preserves_old_file_and_backup`.

## 4. Live MCP & Web Check Items

- **MCP live findings (resolved on `phase5-tui-mcp`):**
  - Default MCP selection is **none** (0 tools) unless `readonly_tools` is configured on a `network=false` server (`src/butter/tools/registry.py`).
  - `/tools select` applies immediately to both model schemas and `ToolExecutor.run()` dispatch, blocking inactive MCP tools before any prompt (`tests/test_mcp_live_fixes.py`).
  - `is_error=True` (Python `mcp` SDK Pydantic attribute) and `isError=True` both map to `ok=False` (`src/butter/mcp/client.py`).
  - Subprocess env isolation (`build_server_env` in `src/butter/mcp/config.py`) forwards only explicitly listed env vars (`tests/test_mcp_client.py`).
  - `--offline` / `--no-web` disables `network=true` MCP servers before spawning (`tests/test_mcp_manager.py`).
- **Web live findings & tracked backlog:**
  - `web_search` shows exact query/backend in `Risk.NETWORK` prompt and masks Tavily/Exa keys (`tests/test_web_search.py`).
  - `fetch_url` blocks SSRF/private addresses (`localhost`, `10.x`, `169.254.x.x`, DNS rebinding) before any prompt or request (`tests/test_net_guard.py`).
  - **Open Phase 8 item (`docs/backlog.md`):** In live Gemini Task W3, `run_command` attempted `python -c "import urllib.request..."` against `http://localhost:8000` (blocked by human `[n]` denial at the `Risk.EXEC` prompt; OS-level outbound filtering is deferred to Phase 8 / Session 8.24).
