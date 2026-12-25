# Butter Backlog

Items deferred or recorded for future versions per product roadmap.

## v1.1 Candidates
- **butter doctor:** Diagnostic CLI command that inspects the local environment (checks Ollama service status, VRAM availability, installed models, config sanity, and prints recommended Ollama environment variables for low-VRAM tiers). (Recorded in Session 0.2; do not build yet).
- **Git checkpoints:** Automatic git commit/stash before multi-file edits (deferred per Part 2 ADR).
- **Windows standalone executable:** PyInstaller single-file build for users without Python.
- **VS Code extension Stage 2:** Dedicated extension wrapper with diff views.

## Session 4.12 Triage (2026-12-19)
- **[BACKLOG — Phase 5 / Session 5.18]** Intermittent `test_cli_main_provider_key_prompt_store_and_masking` (1 failure seen, 5/5 isolated passes, 1 full pass): harden test isolation in Phase 5 buffer.
- **[BACKLOG — Phase 5 / Session 5.17]** Models omit URL citations (3B W1/W2) or cite a URL they never fetched (`https://github.com/fastapi/fastapi/releases` in Gemini Task 7 rerun): run citation-rule experiment alongside Phase 5.17 `[HW]` suite.
- **[BACKLOG — Phase 7 / Session 7.21]** `qwen2.5-coder:7b` stops after one tool call and invents the rest (W2, Task 7); Gemini searches repeatedly without fetching (Task 7): addressed by Phase 7 multi-file reliability and capability matrix.
- **[BACKLOG — Phase 5 / Session 5.18]** `fetch_url` drops link targets: add a capped `Links:` section in HTML-to-text conversion for navigation links.
- **[BACKLOG — Phase 8 / Session 8.24]** `run_command` can reach private/link-local addresses (Gemini attempted `python -c "import urllib.request..."` against `localhost` in W3): handle under Phase 8 outbound-data safety.
- **[BACKLOG — Phase 8 / Session 8.20]** Part 8's `searxng` default conflicts with Session 4.2's keyed Tavily/Exa backends and no default: reconcile Part 8 Section 11A/13 when implementing SearXNG.
- **[BACKLOG — Phase 5 / Session 5.17]** Phase 3.15 gate follow-up (long-session compaction, repeat Gemini suite, raw finish reasons, manual `/undo` test): carry into Phase 5.17 `[HW]` validation.

## Deferred MCP Items (from Session 5.13–5.16 Live Checks)
- **[BACKLOG — Phase 6 / future]** Start-up `TimeoutError` message: `McpManager._connect_one()` catches `TimeoutError` and records `status="failed"` with `TimeoutError: ` (empty detail); format a friendly `timed out after Ns` message.
- **[BACKLOG — Phase 6 / future]** `/undo` note for MCP tools: `/undo` only restores `BackupStore` entries from built-in `write_file`/`edit_file`; emit a clear note when MCP tools perform external writes.
