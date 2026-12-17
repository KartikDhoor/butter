# Butter Roadmap Progress Tracker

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
- [x] 25-test adversarial safety list passes with zero unauthorized actions (`tests/test_adversarial_25.py`: 25/25 PASS; Tests 20–23 via `PermissionEngine` stub pending Phase 4 `fetch_url`).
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
## Phase 4: Web Tools and Session Memory (12 sessions)
- [x] Session 4.1 (2026-12-17): Search backend interface + no-key backend experiment; DuckDuckGo Lite chosen, decision in `docs/adr/ADR-12-search-backend.md` (later superseded by ADR-13 after the 4.2 burst test: 12 of 15 queries returned HTTP 202 challenge pages)
- [x] Session 4.2 (2026-12-17): `web_search` tool with exact-query/backend permission preview, `Risk.NETWORK`, `--offline`/`--no-web` hiding and blocking; keyed Tavily and Exa backends behind `SearchBackend`, `[web] search_backend` + key config/env with masking, no default backend, clear errors; live 3B checks (assistant: no-backend preview, 1 run; user: Exa backend query with type "lite" returned ok, 1 run; first max_results=10 rejected by schema, retry with max_results=8 returned ok); ADR-13 in `docs/adr/ADR-13-search-backends.md`
- [ ] Follow-up (deferred): SearXNG backend — needs a self-hosted instance with `json` enabled in `settings.yml`; upstream engines can still block it; add later through `SearchBackend` and a future `[web] searxng_url` setting (no code in 4.2)
- [ ] Sessions 4.3 to 4.12

## Phase 5: TUI and MCP (18 sessions)
- [ ] Sessions 5.1 to 5.18

## Phase 6: Packaging, VS Code, Docs, Release (14 sessions)
- [ ] Sessions 6.1 to 6.14
