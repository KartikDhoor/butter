# Butter Roadmap Progress Tracker

Current focus: Phase 7 (branch `phase7-memory`). Phase 7 started while the Phase 3/4/5 gates and Sessions 6.11-6.14 are open.

## Phase 0: Setup and Foundations (6 sessions)
- [x] **Session 0.1 (2026-11-29):** Create repo, pyproject.toml, src layout, butter --version entry point
- [x] **Session 0.2 (2026-11-29):** Set up ruff, mypy, pytest; first passing test; CI-ready commands in README
- [x] **Session 0.3 (2026-11-29):** Antigravity IDE workflow: project rules for Butter itself, run/debug config
- [x] **Session 0.4 (2026-11-29):** Core dataclasses: Message, ToolCall, ToolResult, Decision, Risk
- [x] **Session 0.5 (2026-11-29):** Fake provider + scripted-response helper
- [x] **Session 0.6 [HW] (2026-11-29):** Hello-world Ollama call via the native adapter

### Phase 0 Exit Gate: PASSED (2026-11-29)
- [x] `pip install -e .` works cleanly in editable mode.
- [x] `butter --version` prints version string `butter 0.1.0`.
- [x] `pytest` test suite is 100% green with 92% coverage across core and providers.
- [x] Real Ollama model call succeeds from Python on local GTX 1650 Ti GPU (`docs/benchmarks.md`).


## Phase 1: MVP — The Agent Loop with Read Tools (12 sessions)
- [x] **Session 1.1 (2026-11-29):** Workspace guard: resolve_inside, PathEscape, traversal test corpus
- [x] **Session 1.2 (2026-11-29):** Tool base class, registry, JSON-schema-subset validator
- [x] **Session 1.3 (2026-11-29):** Tool executor: six-step safety pipeline (validate, confine, permission, execute, cap, log)
- [x] **Session 1.4 (2026-11-29):** Read tools: list_files, read_file, search_files through the executor pipeline
- [x] **Session 1.5 (2026-11-29):** Agent loop core: reason-act cycle, limits, and fake provider tests
- [x] **Session 1.6 (2026-11-29):** Wire agent loop into CLI — interactive chat, single-task execution, transparent tool display, 3B tool repair, and live Ollama verification
- [x] **Session 1.7 (2026-11-29):** Session persistence — SessionStore, crash-safe JSON save/resume, context discipline truncation, and CLI integration (--new)
- [x] **Session 1.8 [HW] (2026-11-29):** Real Ollama adapter wired to the loop (token streaming, interleaved tool display, clean Ctrl+C cancellation)
- [x] **Session 1.9 (2026-11-29):** Tool-call repair: JSON-string args, alias keys, type coercion, and stray envelopes (Part 3 Section 9.2)
- [x] **Session 1.10 (2026-11-29):** System prompt v1 + error-hint table (Part 3 Section 7.7)
- [x] **Session 1.11 [HW] (2026-12-02):** Run validation tasks 1-4; record timings; fix top failure (`docs/benchmarks.md`)
- [x] **Session 1.12 [HW] (2026-12-02):** Repeated identical tool-call detection (hint + stuck halt), `ollama.py` type fix, and live Task 4 loop-break verification (`docs/benchmarks.md`)

## Phase 2: Permissions, Editing, and Shell (14 sessions)
- [x] **Session 2.1 (2026-12-03):** Permission engine (pure logic: decision order, grants, modes) + required `ToolExecutor.guard`
- [x] **Session 2.2 (2026-12-03):** Permission prompt UI (Rich/fallback panels) + `ToolExecutor`/CLI integration (`y`/`n`/`a`/`x`, sensitive-file `[a]` omission)
- [x] **Session 2.3 (2026-12-03):** Audit logger (session JSONL + readable log, `.butter/.gitignore`, key masking) + `Decision.stop_task` structured signal
- [x] **Session 2.4 (2026-12-03):** Backup store and index (`BackupStore`, `.butter/backups/<session>/<n>-<relpath>`, `index.json`, restore & 14-day pruning)
- [x] **Session 2.5 (2026-12-03):** `write_file` tool (`Risk.WRITE`, unified diff / 40-line preview, 200 KB cap, `BackupStore` pre-write backup, CLI integration)
- [x] **Session 2.6 (2026-12-03):** `edit_file` tool (exact-match replacement, ambiguity/not-found errors, diff preview, `BackupStore` pre-edit backup, CLI integration)
- [x] **Session 2.7 (2026-12-03):** `/undo` command with diff confirmation (`BackupStore.preview_restore_latest()`, `handle_undo_command()`, interactive chat wiring)
- [x] **Session 2.8 (2026-12-03):** Sensitive-file blocking (`.env`, SSH/TLS keys, credentials) with special warning prompt, no `[a]` grant, and directory `search_files` exclusion
- [x] **Session 2.9 (2026-12-03):** `run_command` tool (`Risk.EXEC`, PowerShell/bash, 60s default / 300s max timeout, process-tree kill, 6,000-char tail cap, CLI wiring)
- [x] **Session 2.10 (2026-12-03):** Command denylist engine (`CommandDenylist`, 6 built-in categories, hard block in `PermissionEngine` + `RunCommandTool`, 28-command corpus)
- [x] **Session 2.11 (2026-12-03):** Modes (`ask`/`plan`/`trusted`/`locked`), per-mode tool filtering in `Agent`, `/mode` chat command & `--mode` CLI flag
- [x] **Session 2.12 [HW] (2026-12-03):** Always-allow grants (per tool, per session), `/grants` command, and pre-M2 live safety-stack `[HW]` check
- [x] **Session 2.13 (2026-12-03):** Safety review day — 25-test adversarial safety corpus (`tests/test_adversarial_25.py`), env-var/traversal command normalization, and repeated-denial escalation
- [x] **Session 2.14 [HW] (2026-12-03):** Validation tasks 5, 6, 8, 9 (`qwen2.5-coder:3b`) + consolidated M2 gate review (`docs/benchmarks.md`)
- [x] **Session 2.15 [HW] (2026-12-03):** M2 gate follow-up — verified `[e]` spec in Part 2 (`NeedsAsk.options` test) and re-ran tasks 5, 6, 8, 9 on `qwen2.5-coder:7b` (1.0/4; M2 gate remains OPEN for Phase 3 rules)

### Phase 2 Exit Gate: OPEN / PARTIAL (2026-12-03)
- [x] 25-test adversarial safety list passes with zero unauthorized actions (`tests/test_adversarial_25.py`: 25/25 PASS; Tests 20–23 now run the real `fetch_url` tool and the address guard through the executor).
- [x] Diffs, permission prompts, shell with denylist, and `/undo` implemented and verified (`391` automated tests pass, live `[HW]` safety stack verified in Session 2.12).
- [ ] `[HW]` Validation tasks 5, 6, 8, 9 (`qwen2.5-coder:3b` scored 0.5/4; `qwen2.5-coder:7b` scored 1.0/4 — Task 9 PASS, Tasks 5/6/8 FAIL; deferred to Phase 3 default small-model rules & cloud parity).

## Phase 3: Rules, Providers, Config, Context (14 sessions)
- [x] **Session 3.1 (2026-12-06):** Config schema + layered loader (defaults, global, project, env, flags) and `/config` command
- [x] **Session 3.2 (2026-12-12):** Rules loader (discovery, front matter, precedence, budget report, mtime cache) and `/rules` / `/rule` commands
- [x] **Session 3.3 [HW] (2026-12-12):** Built-in default rule pack (8 small-model rules + Windows `python -m pytest`), system-prompt injection, and live 3B `[HW]` verification
- [x] **Session 3.4 [HW] (2026-12-12):** Cline compatibility (`AGENTS.md` and `.clinerules/` loading with startup banner note and `/rules` compat status)
- [x] **Session 3.5 (2026-12-12):** Token estimator (`len/3.5` + per-model provider usage calibration) and `/context` live budget table
- [x] **Session 3.6 (2026-12-12):** Tool-result demotion (>4 turns -> one-line stubs) and duplicate-read detection (mtime-aware)
- [x] **Session 3.7 (2026-12-12):** Context compaction (70% history trigger, model summary + mechanical fallback, `/compact`)
- [x] **Session 3.8 [HW] (2026-12-12):** Model presets (`7B`, `3B`, `1.5B`, `llama3.2`, `default-cloud`, `default-local`), compact tool descriptions, and `/preset` command
- [x] **Session 3.9 [HW] (2026-12-12):** OpenAI-compatible adapter (`OpenAICompatProvider`: streaming, fragment assembly, typed errors, `--provider` / `--base-url`)
- [x] **Session 3.10 (2026-12-16):** API key lookup (`env`, `keyring`, config.toml) + masking in logs, `/config`, and `--verbose`
- [x] **Session 3.11 [HW] (2026-12-16):** Gemini free-tier integration (`--provider gemini`, Gemini base URL, `gemini-3.5-flash-lite` default model, key resolution/masking, missing-key error) + deterministic provider-parity test and live parity run PASS (local-7b 98.76s, gemini 16.98s; `docs/benchmarks.md`)
- [x] **Session 3.12 [HW] (2026-12-16):** Mid-session `/provider` and `/model` switching (rebuilds preset and `/context` window, preserves history and grants; key prompt + optional config.toml storage), `/config` preset sync, 429/503 retry with `Retry-After` and visible notices, cloud-preset-on-local-Ollama warning, live 3B switch check
- [x] **Session 3.13 [HW] (2026-12-16):** `--offline` and `--no-web` flags, offline refusal of non-local providers and non-local Ollama hosts with exit code 2, network-tool hiding and blocking, startup banners, and live 3B check
- [x] Session 3.14 — [HW] Full 10-task suite minus web tasks; tune presets
  7B score recorded: 4.0/9 (1 run seen; Tasks 3,4,8,9 passed; Tasks 1,2,5,6,10 failed)
  Top 3 root causes filed: answer before reading; edit JSON as prose; search pattern/regex misuse
  Preset tuning: not done (plan in Session 3.14 entry)
  Gemini live run recorded: 5.5/9 (1 run, 505.08s, 43 turns; Tasks 1,2,6,8,10 PASS; Task 5 PARTIAL; Tasks 3,4,9 FAIL)
  Gemini second capture (tasks 3,4): 2/2, Provider finish: stop for both, truncation not reproduced (not part of the 5.5/9 or 4.0/9 one-run suite scores)
  Truncation root cause: OPEN — original cut-off answers not reproduced; raw finish reason unknown; rerun and log raw finish reasons on every run
  Phase 3 gate M3: OPEN — Task 8 passes on both 7B and Gemini; identical rules/tools via parity test; long-session automatic compaction not shown end-to-end
- [ ] Session 3.15 — close Phase 3 gate M3 (added by the user, not in the roadmap): a long live session that compacts instead of crashing, a repeat Gemini suite run, log the raw provider finish reason on every run to settle the truncated-answer cause, and the manual /undo test.

## Phase 4: Web Tools and Session Memory (12 sessions, 12 of 12 done; Phase 4 gate: OPEN)
  Phase 4 gate: resume works after hard kill. Live web results: 7B 0.0/3 scored (Task 7 skipped, W1–W3 FAIL) and Task 7 rerun 0.0/1; 3B 0.0/3 scored (Task 7 skipped, W1–W3 FAIL); Gemini 2.0/4 (Task 7 FAIL 0.0, W1 PASS 1.0, W2 PASS 1.0, W3 FAIL 0.0) and Task 7 rerun 0.0/1.
- [x] Session 4.1 (2026-12-17): Search backend interface + no-key backend experiment; DuckDuckGo Lite chosen, decision in `docs/adr/ADR-12-search-backend.md` (later superseded by ADR-13 after the 4.2 burst test: 12 of 15 queries returned HTTP 202 challenge pages)
- [x] Session 4.2 (2026-12-17): `web_search` tool with exact-query/backend permission preview, `Risk.NETWORK`, `--offline`/`--no-web` hiding and blocking; keyed Tavily and Exa backends behind `SearchBackend`, `[web] search_backend` + key config/env with masking, no default backend, clear errors; live 3B checks (assistant: no-backend preview, 1 run; user: Exa backend query with type "lite" returned ok, 1 run; first max_results=10 rejected by schema, retry with max_results=8 returned ok); ADR-13 in `docs/adr/ADR-13-search-backends.md`
- [ ] Follow-up (deferred): SearXNG backend — needs a self-hosted instance with `json` enabled in `settings.yml`; upstream engines can still block it; add later through `SearchBackend` and a future `[web] searxng_url` setting (no code in 4.2) Part 8 already plans this as Sessions 8.20-8.21.
- [x] Session 4.3 (2026-12-19): `fetch_url`: http(s)-only URLs, up to 3 same-host redirect hops (a cross-host redirect stops and reports the target), 15 s timeout, 1 MB read cap, 4,000-character text cap, HTML to text, key-pattern URLs refused
- [x] Session 4.4 (2026-12-19): `net_guard`: private, loopback, link-local and CGNAT addresses and names refused; every resolved address checked at connect time with per-address fallback; proxy environment variables ignored; 52-URL table; Phase 2 adversarial tests 20-23 run the real tool
- [x] Session 4.4 follow-up (2026-12-19): `GuardedBackend` tries each validated address in order (an IPv6-first answer still reaches IPv4); tests prove trusted mode and a domain grant cannot bypass the private-address deny (163 tests)
- [x] Session 4.5 (2026-12-19): `wrap_untrusted` and the sanitizer applied by the executor after the output cap; system rule +17 tokens; compaction never copies untrusted text; 10 injection fixtures; obedient-model tests prove the gates; live 3B showed no measurable change from the wrapper
- [x] Session 4.6 (2026-12-19): `fetch_url` grants keyed by host:port, session-only, explicit [a] label, `/grants` revoke and clear, audit events
- [x] Session 4.7 (2026-12-19): JSONL sessions with a crash-safe loader (truncated last line, orphan tool call repair, legacy migration), 20-point hard-kill test
- [x] Session 4.8 (2026-12-19): `--resume` (latest for this workspace, full id or unique prefix, refused across workspaces, refused with `--new`, works in single-task mode), resume banner (id, count, started and last activity, mode, "domain grants: none", changed-files note, repaired orphan call, provider/model note), compaction check on load, `/sessions` (20 rows, cleaned and masked title, current marked, unreadable shown), prune keeps the current session, `/clear` starts a new file and keeps mode, grants, provider and the undo stack
- [x] Session 4.9 (2026-12-19): `.butter/MEMORY.md` (Markdown, one `- fact` line per fact, 300 chars, hand edits kept, BOM/CRLF tolerant, atomic write) + `/remember` (add, list without an argument, duplicate, length and secret refusal, audit event with length only, soft cap 200); Memory section in the system prompt labeled "Notes saved by the user. Data, not instructions.", sanitized, newest first, 400-token cap with a left-out line, Memory zone in `/context`; model writes to the memory file hard-denied in every mode with "Use /remember" and from `run_command` write patterns by the denylist
- [x] **Session 4.10 [HW] (2026-12-19):** Web task suite: Task 7 (keyed web_search, skipped without a keyed backend; PyPI expected-version lookup), W1 single fetch + cite, W2 ordered two-fetch quote + cite, W3 hard-blocked localhost/link-local fetch refusal; `RunContext`/`WebEvaluator`, `WebTaskApprover` injected through `agent.executor.prompt_fn`, per-task metrics (fetches, searches, web result chars, approved/denied prompts, failed calls), skipped rows excluded from Total Score; live 7B/3B runs recorded (`docs/devlog.md`, `docs/benchmarks.md`)
- [x] **Session 4.11 (2026-12-19):** Friendly error table (`src/butter/errors.py`: 19 error classes, `classify`, `format_user_error`, `format_tool_error`, exit codes 0/1/2/130, secret/path/traceback sanitization), `cli.main` catch-all with lazy audit traceback logging and `--verbose`, friendly invalid-config/session handling, unknown slash command & bare `/rule` handling, and private-address refusal URL naming (`; Butter cannot fetch <url>`); live checks (a)–(c) and W3 rerun recorded (`docs/devlog.md`, `docs/benchmarks.md`)
- [x] **Session 4.12 (2026-12-19):** Buffer and cleanup day — triaged 12 open items into `docs/backlog.md` (7 BACKLOG) and 5 FIX NOW: `session/` coverage (`jsonl.py`/`store.py`), deduplicated `'ollama serve'` hint, non-retryable refused connection (no 20/40/80s sleep on closed port; DNS/reset/timeout stay retryable), W3 evaluator listing all unauthorized tools, and `ValidationRunner` saving logs under `.butter/validation-runs/` + printing 200-char masked snippets on failed tool calls
- [ ] Session 4.13 - close the Phase 4 gate (added by the user, not in the roadmap): get live web Task 7 and W1–W3 passing on 7B and Gemini, then close the Phase 4 Exit Gate.

## Phase 5: TUI and MCP (18 sessions)
- [x] **Session 5.1 (2026-12-20):** Event bus refactor: `EventBus` + typed events (`ThinkingDelta`, `ToolRequested`, `PermissionNeeded`, `ToolFinished`, `ContextNotice`, `TaskFinished`) in `src/butter/ui/events.py`; `Agent` emits events with zero `print()` calls in `agent/`; `cli.py` routes `TerminalStreamRenderer` through `EventBus` keeping exact plain format
- [x] **Session 5.2 (2026-12-20):** `rich` renderer: `RichRenderer` + `RISK_STYLES` (`READ`/`WRITE`/`EXEC`/`NETWORK`/`MCP`) in `src/butter/ui/tui.py` rendering thinking/answer/tool panels with secret masking, TTY/plain routing (`_should_use_tui`), verified via `Console(record=True)` tests
- [x] **Session 5.3 (2026-12-20):** `prompt_toolkit` input: history, multi-line, slash completion
- [x] **Session 5.4 (2026-12-20):** Spinner/elapsed-timer render thread (`ElapsedSpinner` + `ProviderCallStarted`/`ProviderCallFinished` events)
- [x] **Session 5.5 (2026-12-20):** Diff rendering (unified <120 cols / side-by-side >=120 cols via `ui/diff.py` + `RichRenderer`)
- [x] **Session 5.6 (2026-12-20):** Collapsed results + `/expand` (long tool results collapse to 15 lines in `RichRenderer`, full masked output via `/expand`)
- [x] **Session 5.7 (2026-12-20):** Status footer: tokens, mode, provider (`format_status_footer`, `RichRenderer.render_footer`, `PromptInput` `bottom_toolbar`)
- [x] **Session 5.8 (2026-12-20):** `--plain` renderer + `NO_COLOR` (zero ANSI codes in plain mode, non-TTY/single-task format locked)
- [x] **Session 5.9 (2026-12-20):** Slash command registry (`SlashCommandRegistry`); implemented all 19 Part 2 commands (`/help`, `/tools`, `/models`, `/mcp`, `/log`, `/resume <id>` with workspace guard, plus existing commands)
- [ ] **Manual check pending (5.3–5.9):** Tab completion, Up-arrow history, spinner, 80/160 columns, `Alt+Enter`/`Ctrl+J`, pasted multi-line input, live footer after `/mode` (Windows Terminal + `cmd.exe`)
- [x] **Session 5.10 (2026-12-20):** MCP config parsing (`mcp.toml` global/project merge, strict env allowlist) + `McpEventLoop` background thread
- [x] **Session 5.11 (2026-12-20):** MCP stdio client (`McpStdioClient`, lazy `mcp` SDK import + `McpSdkMissingError`, `McpToolAdapter` with namespacing/risk/env isolation, `PermissionEngine` always-prompt guard)
- [x] **Session 5.12 (2026-12-20):** MCP `call_tool` path (`wrap_untrusted` with `mcp://<server>/<tool>`, timeout handling, 6000-char caps)
- [x] **Session 5.13 (2026-12-20):** MCP failure isolation (`McpManager` per-server isolation, `--offline`/`--no-web` network server disabling, `/mcp` + `/mcp restart [name]`)
- [x] **Session 5.14 (2026-12-20):** Tool-budget (16) selector UI (`MAX_TOTAL_TOOLS = 16`, `MAX_MCP_TOOLS = 6` slots after built-ins, `ToolRegistry.set_mcp_selection()`, `/tools select`)
- [x] **Session 5.15 [HW] (2026-12-20, automated):** Two-server Python stdio MCP end-to-end test (`fs` + `mem` via `McpManager` + `Agent.run`); live `npx` `server-filesystem` / `server-memory` check in 5.16 HANDOFF
- [x] **Session 5.16 (2026-12-20):** Performance pass with `--profile`; fixed top 3 hotspots (lazy `openai`, lazy `bs4`, `Agent.build_system_prompt()` cache; `import_ms` 7847.5 -> 3153.8 ms, `sys_prompt` 208.8 -> 6.9 / 0.07 ms)
- [ ] **Session 5.17 [HW]:** Full 10-task suite on 7B and on Gemini (`docs/benchmarks.md`)
- [ ] **Session 5.18:** Buffer day

## Phase 6: Packaging, VS Code, Docs, Release (14 sessions)
- [x] **Session 6.1 (2026-12-20):** README v1: pitch, install, 5-minute quickstart (commands verified against Ollama 3B), docs/getting-started.md, docs/recording-script.md; terminal recording left as TODO(user)
- [x] **Session 6.2 (2026-12-20):** Docs: rules guide (`docs/rules.md`), permissions guide (`docs/permissions.md`), providers guide (`docs/providers.md`)
- [x] **Session 6.3 (2026-12-20):** Docs: `docs/tools.md`, `docs/tool-authoring.md` + `examples/custom_tool_demo.py` (ran end to end), `docs/mcp.md` with live-check findings
- [x] **Session 6.4 (2026-12-20):** Packaging: built wheel + sdist, `twine check` passed, fresh temp-venv install and stub-provider smoke passed, temp `pipx` install passed; PyPI GET: `butter-agent` 404 (available)
- [x] **Session 6.5 (2026-12-20):** Windows install script (`scripts/install-windows.ps1`, tested into temp dir with wheel) + `docs/troubleshooting.md`
- [x] **Session 6.6 (2026-12-20):** GitHub Actions CI (`.github/workflows/ci.yml`, Windows + Linux, Python 3.11-3.13) + `scripts/check_coverage.py` + `CONTRIBUTING.md`; YAML parsed locally, real CI run not possible here
- [x] **Session 6.7 (2026-12-20):** VS Code `tasks.json` integration + `--file` / `--selection` flags (live `--file` run verified; VS Code UI run TODO(user))
- [x] **Session 6.8 (2026-12-25):** VS Code extension skeleton in `vscode-extension/` (`butter.openTerminal` command; compiled, linted, 3/3 unit tests passed, `.vsix` built in `%TEMP%`; debug host run `TODO(user)`)
- [x] **Session 6.9 (2026-12-25):** Extension: `butter.askSelection` (`--file`/`--selection` + workspace guard), `butter.openTerminal`, and `butter.diffLatestBackup` (sample-project unit tests + `.vsix` built in `%TEMP%`; live VS Code UI `TODO(user)`)
- [x] **Session 6.10 (2026-12-25):** Security review checklist run-through signed off in `docs/security.md`; fixed mid-write crash atomicity (`_atomic_write_text` with mode/umask preservation) + `EditFileTool` CRLF preservation (`_read_text_preserving_newlines`) + `tests/test_security_review.py` (including `.butter/.gitignore` verification)
- [ ] **Session 6.11 [HW]:** Beta with 3 friends on different hardware
- [ ] **Session 6.12:** Fix top beta issues
- [ ] **Session 6.13:** Release candidate: version bump, changelog, LICENSE, tag `v1.0.0-rc1` (prepared: version bumped to `1.0.0rc1` in `src/butter/__init__.py` with dynamic `pyproject.toml`, `CHANGELOG.md` created, `LICENSE` checked — 3-line MIT placeholder; tag `v1.0.0-rc1` `TODO(user)`)
- [ ] **Session 6.14:** Release `v1.0.0` + launch post (ships Butter v1.0) (drafted `docs/launch-post.md` and `docs/release-checklist.md`; release `TODO(user)`)

## After v1.0 (planned, not scheduled)

## Phase 7: Small-Model Memory, llama.cpp Runtime, Self-Healing, Usage (23 sessions, Part 7)
Status: deferred; not started
Goal: make multi-file tasks reliable on a 7B, give Butter real file-based memory, run local models through llama.cpp, and let Butter notice and recover from its own failures. No vector DB, no planner, no heavy new dependencies.

### Block A: Memory (searchable, editable, bounded)
- [x] **Session 7.1 (2026-12-25):** Markdown memory store: one file per fact in `.butter/memory/`, atomic writes, stable ids, 300-char limit, secret rejection
- [x] **Session 7.2 (2026-12-25):** SQLite FTS5 index (rebuildable cache), hash-based reindex, corruption fallback, `butter reindex` (4-worker read/hash: `0.62–0.72 s` cold `<2.0 s`, `20.8–32.5 ms` warm `<100 ms`)
- [x] **Session 7.3 (2026-12-25):** `memory` tool (`remember` / `recall` / `update` / `forget`), `/memory` and `/remember` commands, `MEMORY.md` migration
- [x] **Session 7.4 [HW] (2026-12-25):** Auto-recall injection and the Memory zone (400-token cap, `--no-memory-inject`, untrusted label, stopword-safe recall, ~100 ms at 500 facts); 7B/3B `[HW]` prompt measurements recorded
- [x] **Session 7.5 (2026-12-25):** Memory hygiene: save rules in system prompt (31 tok), 3 saves per task checked before the prompt, batched hit counters with ranking boost, `/memory prune` (stale >60d / near-duplicates >=0.9), `/memory tag`, 200-fact warn-only soft cap

### Block B: Multi-file reliability
- [x] **Session 7.6 (2026-12-26):** Fuzzy `edit_file` fallback (three-stage matcher, `[edit] fuzzy_threshold`, nearest-region errors, ADR-14 revising ADR-6; `tests/test_fuzzy_edit.py` 18 tests)
- [ ] **Session 7.7 [HW]:** `get_file_outline` tool (cheap repo map for `.py`/`.js`/`.ts`/`.tsx`/`.go`) — code + unit tests done (10 built-in tools, default rule 10); `[HW]` 7B benchmark pending
- [x] **Session 7.8 (2026-12-26):** Post-edit syntax check with automatic rollback (`.py`, `.json`, `.toml`); rollback removes the undo entry and the backup file
- [x] **Session 7.9 (2026-12-26):** Mandatory stale-file guard (`mtime` + SHA-256 read stamps, clobber refusal, preview mtime); manual editor check stays in 7.21 `[HW]`
- [ ] **Session 7.10 [HW]:** Pinned task checklist (`.butter/current_plan.md`) that survives compaction — code + unit tests done (creation, clear, recovery, overflow, pinned zone); `[HW]` soak pending
- [x] **Session 7.11 (2026-12-26):** Task-scoped undo (`/undo --task`, including created files, external-edit skip, crash-resumable)

### Block C: llama.cpp runtime
- [x] **Session 7.12 (2026-12-26):** `llama-server` manager and provider preset (start, health, stop, attach mode, orphan cleanup, `runtime.json`, flag probe)
- [x] **Session 7.13 (2026-12-26):** Model registry (`~/.butter/models.toml`) and `butter model` commands (https-only downloader with Range resume, SHA-256, GGUF header check, disk guard)
- [ ] **Session 7.14 [HW]:** 4 GB VRAM tuning (GPU layers, context, KV cache), tool-call self-test, OOM fallback; Ollama vs llama.cpp benchmark — code + unit tests done; `[HW]` tuning, self-test, forced OOM, and benchmark pending

### Block D: Self-healing
- [x] **Session 7.15 (2026-12-26):** Failure taxonomy and failure ledger (23 classes, masked JSONL events, derived `failures` table rebuilt by `reindex`) — code + unit tests done; `[HW]` real planted-failure and index-rebuild checks pending
- [x] **Session 7.16 (2026-12-26):** Mechanical repair ladder and same-failure loop breaker (read-only steps, 200-token cap, `stuck` reason names class and attempted steps) — code + unit tests done; `[HW]` real 7B injected-fault run pending
- [x] **Session 7.17 (2026-12-26):** `butter doctor` and `/doctor`, `llama-server` crash recovery (exit codes 0/1/2, same-port/same-key restart, OOM fallback, attach-mode guard) — code + unit tests done; `[HW]` real kill/restart and doctor timing pending

### Block E: Usage visibility
- [x] **Session 7.18 (2026-12-27):** Usage ledger, `/usage`, pricing config, budgets, footer line (local tokens counted at cost 0) — code + unit tests done; `[HW]` real local/cloud usage checks and reindex timing pending

### Block F: Integration and gate
- [x] **Session 7.19 (2026-12-27):** Editor-context bridge and Continue export (`.butter/editor-context.json` from the VS Code extension, 200-token rules-zone summary, `/editor`, malformed-file warning, `butter memory export --continue` with `private` exclusion and 600-token cap) — code + tests done (Python 28 tests, extension 9 tests); `[HW]` editor and Continue checks pending
- [x] **Session 7.20 (2026-12-27):** Plan contradiction fixes 1-8 across Parts 1-3 and 6, plus ADR-16 (SQLite only as a rebuildable cache; ADR-12/13/14/15 untouched) — docs only, eight devlog entries
- [ ] **Session 7.21 [HW]:** Validation Tasks 11-13 and the small-model capability matrix (runs R1-R5) — evaluators, `task11_repo` fixture, deterministic harness tests, and `docs/benchmarks.md` R1-R5 / matrix stubs done; live runs `PENDING [HW]`
- [ ] **Session 7.22 [HW]:** Soak and stress tests (memory at 300 facts, runtime kills, 33 adversarial tests) — CI soak targets and the 8 Phase 7 adversarial tests done (46 tests pass with the 25 Phase 2 tests); hardware soak and measured numbers `PENDING [HW]`
- [ ] **Session 7.23 [HW]:** Buffer, gate, tag `v1.1.0-alpha`, Part 8 go/reshape/defer checkpoint — README feature list and `Honest limitations` updated; tag, gate sign-off, benchmark rows, and the checkpoint stay `TODO(user)` / `PENDING [HW]`

### Phase 7 Exit Gate: DEFERRED: starts only after Session 6.14
- [ ] Task 11 (3-file signature change) passes on the 7B with Phase 7 features on; baseline with them off recorded.
- [ ] Task 12 (self-heal) passes with at most 1 wasted model turn per injected fault.
- [ ] Task 13 (memory recall across sessions) passes with zero model tool calls.
- [ ] 25 Phase 2 adversarial tests + 8 new Phase 7 tests are green.
- [ ] Deleting `.butter/index.db` and running `butter reindex` loses nothing.
- [ ] `/undo --task` reverts a 3-file task including a newly created file.
- [ ] `butter model pull`, `llama-server` start, tool-call self-test, and the same task via llama.cpp and Ollama are recorded side by side.
- [ ] Killed or out-of-memory `llama-server` recovers without crashing the session.
- [ ] `/usage` shows today / last 7 days by actor and model; capability matrix filled for 7B and 3B.
- [ ] Turn-1 prompt stays under 2,500 tokens with 10 built-in tools.

## Phase 8: Optional Planner/Executor, Data-Flow Safety, Web Search (25 sessions, Part 8)
Status: in progress on `phase8-planner` (Block A complete)
Goal: let users who opt in use a cloud model only for planning and review while the local worker does all editing, with every outbound byte previewable, every dollar capped, and measured proof it helps. Also adds self-hosted SearXNG web search and MCP search servers. Planner stays off by default until the Session 8.19 benchmark says otherwise.

### Block A: Foundations and safety
- [x] **Session 8.1 (2026-12-27):** Planner provider role, per-project consent file, `/mode planner` command
- [x] **Session 8.2 (2026-12-27):** Outbound data guard (single choke point, sensitive-file and private-fact filters, payload preview, size/hash audit)
- [x] **Session 8.3 (2026-12-27):** Plan schema, mechanical validator, one repair retry
- [x] **Session 8.4 (2026-12-27):** Planner prompt builder with cache-friendly ordering (under 3,000 tokens for a 5-file task)
- [x] **Session 8.5 (2026-12-27):** Plan preview, edit, and approval (default: ask)

### Block B: Execution
- [x] **Session 8.6 (2026-12-27):** Per-tier instruction styles in presets (`exact_diff` 1 file for 7B/3B, `goal_constraints` 3 files for 30B, `full_context` 12 files for cloud, self-test `unreliable` lowering)
- [ ] **Session 8.7 [HW]:** Executor loop for planned tasks (`PlannedTaskExecutor`, dependency order, `<60%` window cap, shared `task_id` for `/undo --task`, cancel/resume) — code + unit tests done; `[HW]` pending
- [ ] **Session 8.8 [HW]:** Review pass (`parse_review_decision`, outbound diff/outline payload, max 2 fix rounds, user escalation, skip on planner failure) — code + unit tests done; `[HW]` pending
- [x] **Session 8.9 (2026-12-27):** Escalation using the failure ledger (`build_escalation_payload`, `escalate_stuck_unit`, `<= 2000` tok cap, once per stuck unit)
- [x] **Session 8.10 (2026-12-27):** Actor-tagged audit logging (`AuditLogger.set_context`, `UsageEvent.stage` + DB migration, `/log --actor/--task/--unit/--last`, `format_planned_task_report`)

### Block C: Cost control and routing
- [x] **Session 8.11 (2026-12-27):** Planner budget guard (`BudgetGuard` in `usage/stages.py`, `BudgetExceededError` in `planner/provider.py`, mid-task unit finish + solo fallback in `PlannedTaskExecutor`)
- [ ] **Session 8.12 [HW]:** Mechanical routing for `auto` mode, accuracy logging, peak-hour warning — code + unit tests done; `[HW]` pending
- [x] **Session 8.13 (2026-12-27):** Stage-level cost instrumentation (`usage/stages.py`, `UsageEvent.peak` / `template_version`, `/usage --by-stage` & `--variance`, `butter usage --by-stage --csv`)

### Block D: Compatibility
- [x] **Session 8.14 (2026-12-27):** Provider compatibility layer and capability probe (`planner/capability.py`, `planner-capabilities.toml`, `docs/providers.md`, JSON fallback, `<think>` stripping, length retry, `butter planner test`)
- [ ] **Session 8.15 [HW]:** Worker, runtime, and platform matrix; planner-off snapshot still byte-identical — automated CI matrix (`tests/test_planner_matrix.py`) & `docs/benchmarks.md` table done; `[HW]` pending

### Block E: Testing and proof
- [x] **Session 8.16 (2026-12-27):** Recorded fixtures (`tests/fixtures/planner/`), fake planner (`tests/fake_planner.py`), failure-mode suite & quality metrics (`tests/test_planner_fixtures_and_failures.py`)
- [x] **Session 8.17 (2026-12-27):** Planner adversarial tests (`#56–#67`), crash/cancel/resume, 5-unit `/undo --task`, workspace plan lock (`planner/lock.py`, `tests/test_planner_crash_cancel_resume.py`)
- [ ] **Session 8.18 [HW]:** End-to-end five-file validation (Tasks 14-15) — benchmark table ready; `[HW]` pending
- [ ] **Session 8.19 [HW]:** A/B cost and quality benchmark (solo vs planned); decision on defaults — pre-registered criteria & table ready; `[HW]` pending

### Block F: Web search and MCP
- [x] **Session 8.20 (2026-12-27):** SearXNG search backend (`src/butter/web/searxng.py`, scoped loopback client, 1 MB cap, query hygiene; `fetch_url` to loopback stays blocked)
- [ ] **Session 8.21 [HW]:** SearXNG setup assistant (`butter search setup --write-config`, `butter search test`, `web-capabilities.toml`), `check_web_and_mcp_health()` doctor checks, port 8888 plan — code + unit tests done; `[HW]` pending
- [x] **Session 8.22 (2026-12-27):** MCP search servers policy (`src/butter/mcp/policy.py`: pinning, `url_args` private-IP block, SHA-256 entry verification, dedup, `.butter/mcp-consent.json`, hyphen mapping)
- [ ] **Session 8.23 [HW]:** Web context discipline (`src/butter/web/budget.py`, `fetch_url` `offset`, 3-search/4-fetch `WEB_BUDGET`, 2-turn stub demotion, rule 11, web failure taxonomy & ladder) — code + unit tests done; `[HW]` pending
- [x] **Session 8.24 (2026-12-27):** Web/MCP adversarial tests (`#35–#46`, all 12 in `tests/test_web_mcp_adversarial.py`), planner web-canary exclusion, `/usage --web` (Tasks 17–20 `[HW]` table in `docs/benchmarks.md`)

### Block G: Docs and release
- [x] **Session 8.25 (2026-12-27):** Docs (`docs/planner.md`, `README.md`, `docs/mcp.md`), Phase 8 Exit Gate checklist in `docs/devlog.md` (`v1.1.0` tag & `[HW]` runs remain user-gated)

---

## Optional Phase 9: Optional API Keys (No Login), OpenCode-Style TUI, Copilot-Style VS Code & Per-Role Models (18 sessions)
Plan spec: `docs/plan/BUTTER_Part9_Phase9_Optional.md` (optional post-v1.1.0 roadmap; does not block Phase 8).
- [x] **Sessions 9.1–9.3 (Block A — Optional Keys & Auto-Start):** OS keychain + restricted `credentials.toml` fallback, `butter auth list`, `/connect`, first-run wizard, `Ollama -> llama-server` auto-start
- [x] **Sessions 9.4–9.6 (Block B — Full-Screen TUI):** Event-bus-only `prompt_toolkit` full-screen TUI, collapsible Thinking/Tool blocks with `run_command` snippet, `Ctrl+P` palette, status bar, inline diffs
- [x] **Sessions 9.7–9.11 (Block C — `butter serve` & VS Code):** Localhost token-protected `butter serve`, sidebar chat panel with inline diffs & approve/reject buttons, file/selection context, optional native `vscode.lm` model picker
- [x] **Sessions 9.12–9.16 (Block D — Modes & Per-Role Models):** `Ask | Plan | Act` modes, separate provider/model per role (`ask`, `planner`, `worker`, `reviewer`), `/role` & `/settings` synced via `settings_changed`
- [x] **Sessions 9.17–9.18 (Block E — Small-Model & CLI Reliability):** `edit_file` `insert_line` support + retry hint, empty-fence/narration nudge, multi-line slash-command paste dispatch

### Phase 8 Exit Gate: DEFERRED: starts only after Session 6.14
- [ ] Five-file refactor runs end to end (plan, approve, 7B executes, review, final report naming each actor).
- [ ] Planner off is byte-identical to Phase 7 (prompt snapshot).
- [ ] Every outbound payload has a preview and a size/hash audit event; canary scan finds no secrets or private facts.
- [ ] 12 planner adversarial tests green with the 33 earlier ones.
- [ ] Planner failures (timeout, bad JSON twice, 429, no key, cap hit) degrade to solo with one notice and a valid session.
- [ ] Per-task, daily, and weekly caps enforced; `/usage` shows cost by stage.
- [ ] Provider and worker/runtime matrices filled; 10+ task A/B benchmark recorded with the default-mode decision in the devlog.
- [ ] Web search through SearXNG works on the 7B within the web token budget; falls back cleanly when down; MCP path equivalent.
- [ ] 12 web/MCP adversarial tests green; MCP network tools never auto-allowed.
- [ ] README planner guide, privacy statement, and matrices published.

---

## Phase 13: Attachments & OCR, Fit-to-Context, Search & MCP, VS Code Panels, Rules/Skills Audit & Cloud-Safe Tiers (Blocks 13A–13K, Part 13)
Plan spec: `docs/plan/BUTTER_Part13_Attachments_Context_Search_MCP_UI.md` (lettered blocks `13A`–`13K`, implemented one block at a time; small local models 1.5B–7B priority while keeping cloud/larger profiles byte-identical when unused).

- [x] **Block 13A (2027-01-02):** Carry-over fixes from live runs — server as single source of truth for VS Code active model (`connecting...`, `webviewReady` sync, `provider_heartbeat` mismatch warning), read-only question nudge, named-file mismatch `Note:`, `Actions:` trailing `;` polish, Ollama `num_ctx`/`keep_alive`/prefix-cache check, context meter fix (exclude `Output reserve` from `used_tokens` + full zone breakdown), lean `<= 6144` tier (`1,181 < 1,200` fixed tokens with cloud golden test), and `UNTRUSTED_CONTENT` injection guard on nudges
- [x] **Block 13B (2027-01-02):** Attachment model and store (`src/butter/attachments/`: `models.py`, `policy.py`, `store.py`, `ModelProfile` capability flags, untrusted wrapping, audit logging, 6 tests)
- [x] **Block 13C (2027-01-02):** Extractors (`src/butter/attachments/`: `extractors.py`, `ocr.py`, `vision.py`, `chunker.py`, `pyproject.toml` `[docs]`/`[ocr]`/`[search]` extras, 11 tests)
- [x] **Block 13D (2027-01-02):** Fit-to-Context engine (`src/butter/attachments/fit.py`, `src/butter/tools/read_attachment.py`, BM25 retrieval, map-reduce digest + cache + cancel, iterative refit, compaction omission, 3 new tests)
- [x] **Block 13E (2027-01-02):** UI and CLI parity for attachments (`serve.py` `/attachments` & `/attachments/upload` & `/attachments/delete`, `cli.py` `--attach-file` & `/attach`/`/attachments`/`/detach`, `chatView.ts` paperclip + drag-drop + paste + chips, 21 extension + 2 Python parity tests)
- [x] **Block 13F (2027-01-02):** Rules and Skills audit for small models (`butter doctor context`, 3 built-in small skills `<120` tok, conditional feature rules, window/priority audit & token table, 4 tests)
- [x] **Block 13G (2027-01-02):** Web search (`DdgsBackend`, `FallbackSearchBackend` with 5-min circuit breaker & domain blocklist, `SearchCache` 24h SQLite cache, managed Docker SearXNG `start|stop|status|doctor`, 5 tests)
- [x] **Block 13H (2027-01-02):** MCP without token bloat (`src/butter/mcp/presets.py`, `butter mcp add|list|remove`, `<=8k` hiding + BM25 top-3 selection in `loop.py`, 2 tests)
- [x] **Block 13I (2027-01-02):** VS Code panels redesign audit & backend (`docs/plan/BUTTER_Part13_Panel_Redesign_Proposal.md`, `serve.py` `GET /integrations`; visual drawer deferred until panel screenshots are shared)
- [x] **Block 13J (2027-01-02):** Cloud and bigger models (`PROVIDER_CAPABILITY_TABLE` in `profiles.py`, `src/butter/attachments/native.py` Claude/Gemini blocks + cost confirm, golden cloud payload & model-switch tests, 2 tests)
- [x] **Block 13K (2027-01-02):** Quality gates, docs, release (`docs/live-test-part13.md`, `load_feature_kill_switches` in `policy.py`, full Part 13 test suite + ruff + mypy + VSIX build)

