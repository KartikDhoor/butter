# Changelog

All notable changes to Butter are documented in this file.

## [1.0.0rc1] - 2026-12-25

Release candidate for Butter v1.0.0 (prepared on branch `phase6-release`; tag `v1.0.0-rc1` pending user release sign-off).

### Added & Changed (Phases 0–6, verified against `git log`)
- **Phases 0–1 — Core Loop & Provider Foundation:** Minimal agent loop (`butter` CLI), `OllamaProvider` with streaming output, `FakeProvider` test harness, `read_file` / `list_files` / `search_files` tools through the six-step `ToolExecutor` pipeline, argument repair layer, workspace path guard, and initial session persistence.
- **Phase 2 — Write Tools, Permissions, & Undo:** `write_file` and `edit_file` with unified diff previews, `BackupStore` snapshots and `/undo`, sensitive-file protection, `run_command` (PowerShell execution, tail cap, process-tree timeout kill), `CommandDenylist` + evasion normalization, permission modes (`ask`, `plan`, `trusted`, `locked`) with `/mode`, session-scoped always-allow grants (`/grants`), `AuditLogger` with key masking, and a 25-test adversarial safety corpus.
- **Phase 3 — Rules, Context Budget, & OpenAI-Compatible Providers:** Layered TOML config (`/config`), rule loader with front matter + precedence (`/rules`) and built-in small-model rules, Cline compatibility (`AGENTS.md`, `.clinerules/`), calibrated `TokenEstimator` + `/context`, tool-result demotion and mtime-aware duplicate-read detection, `/compact` summarization, `7b`/`3b`/`cloud` presets (`/preset`), `OpenAICompatProvider` (`--provider`, `--base-url`), `/model`, `/provider`, 429/503 retry with backoff, and `--offline` / `--no-web` enforcement (exit `2`).
- **Phase 4 — Web Tools & Session Memory:** `web_search` (`Risk.NETWORK`, Tavily/Exa backends), `fetch_url` with BeautifulSoup extraction, `net_guard` SSRF/private-address blocking, `UNTRUSTED` content wrappers, per-domain `fetch_url` grants, crash-safe JSONL session persistence (`--resume`, `/sessions`, `/clear`), `MEMORY.md` + `/remember`, and friendly error table (`src/butter/errors.py`).
- **Phase 5 — TUI & MCP:** Rich/prompt_toolkit interactive terminal UI (`--plain`, `NO_COLOR`, slash-command autocomplete, elapsed-time spinner, dynamic footer, 15-line tool-result collapse + `/expand`, unified/side-by-side diff rendering, 19 Part 2 slash commands), `EventBus` refactor, stdio MCP client (`mcp` optional extra, deterministic tool ordering, `/tools select`, `is_error`/`isError` mapping, `Risk.NETWORK` enforcement, `/mcp restart`), and `--profile` startup optimizations.
- **Phase 6 — Packaging, VS Code, Docs, & Security:** `README.md`, user/contributor guides (`docs/getting-started.md`, `docs/rules.md`, `docs/permissions.md`, `docs/providers.md`, `docs/tools.md`, `docs/tool-authoring.md`, `docs/mcp.md`, `docs/troubleshooting.md`, `CONTRIBUTING.md`), Windows install script (`scripts/install-windows.ps1`), GitHub Actions CI (`.github/workflows/ci.yml`), `--file` / `--selection` flags, `vscode-extension/` (`butter.openTerminal`, `butter.askSelection`, `butter.diffLatestBackup`), security review checklist (`docs/security.md`), atomic file writes (`_atomic_write_text`), and single-source version `1.0.0rc1`.

### Pending Before Final `v1.0.0`
- Tag `v1.0.0-rc1` (`TODO(user)`).
- Replace 3-line MIT placeholder in `LICENSE` with full MIT License text if desired (`TODO(user)`).
- Live beta testing (Session 6.11) and any resulting fixes (Session 6.12).
