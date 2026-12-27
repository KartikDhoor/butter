# BUTTER

**Product Plan — Part 7: Phase 7**

Small-Model Memory, Local Runtime (llama.cpp), Self-Healing Tools, Usage Visibility, and Multi-File Reliability

**Version:** 1.1 Draft | **Date:** December 10, 2026 | **Depends on:** Parts 1–6 (Phases 0–6 unchanged)
*Supersedes Part 7 v1.0 (Dec 3, 2026). Phase 8 (Planner/Executor) will be written as Part 8.*
**Assumptions:** 1 focused hour per day, Monday–Saturday, Sunday off. Dev hardware: GTX 1650 Ti (4 GB VRAM), 24 GB RAM.

## Table of Contents

1. How to Read This Document
2. What Changed From Part 7 v1.0
3. Why Phase 7 Exists: Gaps G1–G16
4. Design Rules for Phase 7
5. Where Phase 7 Fits in the Roadmap
6. Phase 7 Overview and Exit Gate
7. Architecture of the New Pieces
8. Session Specifications 7.1–7.23
9. Token Budget, Data Formats, and On-Disk Layout
10. The llama.cpp Runtime Specification
11. Failure Taxonomy and the Repair Ladder
12. Usage Ledger and Cost Model
13. Configuration, Slash Commands, and CLI Additions
14. Interoperability: Continue, Antigravity, MCP
15. Test Strategy and Acceptance Matrix
16. Small-Model Capability Matrix
17. Risks and Mitigations
18. Schedule, Milestones, and Checkpoints
19. Plan Document Fixes and New ADRs
20. Hand-off to Part 8 (Phase 8)
21. Appendices A–E

---

## 1. How to Read This Document

This is Part 7 of the Butter plan. Parts 1–6 define Butter v1.0: a small-model-first, permission-gated, terminal coding agent. Part 7 describes Phase 7, the first phase after v1.0. It does not change any session, gate, or decision in Phases 0–6; where it revises a decision (for example ADR-6 and ADR-7), it says so explicitly in Section 19 and records the revision as a new ADR.

Every session uses the Part 4 format: a Goal (the one thing the hour produces), a Done-when list (checkable stopping points), and Tests. Sessions marked HW depend on real-hardware behavior (GTX 1650 Ti, a 7B model, llama.cpp or Ollama running) and need the laptop free of memory-heavy apps. Priority labels follow Part 2: P0 must exist, P1 must exist for the release of this part, P2 stretch.

| Term | Meaning in this document |
| :--- | :--- |
| Worker | The local model (0.5B–30B) that performs edits inside the Butter agent loop. |
| Runtime | The program that serves a model: Ollama (native adapter, Part 3 ADR-4) or llama.cpp's llama-server (new in Phase 7, OpenAI-compatible). |
| Task | One user request, from submission to final summary. Gets a `task_id`. |
| Memory fact | One durable statement (max 300 chars) stored as one markdown file in `.butter/memory/`. |
| Index | A rebuildable SQLite file (`.butter/index.db`) derived from files. Deleting it loses nothing. |
| Memory zone / Pinned zone | Reserved slices of the prompt: recalled facts (cap 400 tokens) and the task checklist (cap 150 tokens). |
| Failure ledger | A table of every tool or provider failure with error class, file, model, and what recovered it. |
| Repair ladder | A fixed, mechanical sequence of recovery steps per error class. It never bypasses permissions or the workspace guard. |
| Usage ledger | A global record of tokens and cost per model and actor (local tokens counted, cost 0). |
| Model registry | `~/.butter/models.toml`: the GGUF files Butter knows about, with measured settings and a tool-call test result. |

## 2. What Changed From Part 7 v1.0

Part 7 v1.0 (Dec 3) planned memory, multi-file reliability, and an optional planner (Phase 8). Design discussions since then added five requirements. This version folds them into Phase 7 and leaves the planner for Part 8.

| # | New requirement | Where it lands |
| :--- | :--- | :--- |
| 1 | Memory should not be an opaque `.db`. Files are the truth; SQLite is only a rebuildable search index. | Sessions 7.1–7.5, ADR-16 |
| 2 | Memory must not grow with every chat; it must stay small, prunable, and visible. | 7.5 (hygiene), Section 9 |
| 3 | Butter should run local models through llama.cpp, and be able to download models itself. | 7.12–7.14, Section 10 |
| 4 | Butter should notice its own problems (cannot read a file, edit does not match, server died) and handle them without a wasted model turn. | 7.15–7.17, Section 11 |
| 5 | Butter should show token usage and cost for local-only, half-local, and cloud use, so a weekly budget is visible. | 7.18, Section 12 |

Sessions grew from 14 to 23 (about 4 weeks at 1 hour/day). The original multi-file reliability sessions (fuzzy edit, outline, syntax check, stale-file guard, pinned checklist, task undo) are kept with small adjustments. Phase 8's planner sessions move to Part 8, but Phase 7 builds the hooks they need (usage actor column, pinned checklist, outline tool, model registry).

## 3. Why Phase 7 Exists: Gaps G1–G16

A review of Parts 1–6 against real multi-file work found that the remaining weaknesses are not safety or architecture. A 7B model loses track, cannot find what it saved, fails edits on whitespace, and when a tool fails, Butter reacts only by letting the model guess again at 60–180 seconds per turn.

| # | Gap found | Effect on a 7B model | Fixed in |
| :--- | :--- | :--- | :--- |
| G1 | `MEMORY.md` is append-only: no search, edit, or delete | Saves facts it can never retrieve; stale facts pile up | 7.1–7.5 |
| G2 | Memory in one opaque store would be hard to inspect, diff, or repair | Corrupt DB = lost memory; user cannot hand-edit | 7.1–7.2 (files + index) |
| G3 | Edit matching is strict exact-match (ADR-6) | One missing indent space burns 2–3 retries | 7.6 |
| G4 | No cheap repo map; only list/search/200-line reads | Multi-file tasks exhaust the history zone | 7.7 |
| G5 | No automatic post-edit syntax check | Unclosed bracket costs a whole shell turn to discover | 7.8 |
| G6 | `mtime` check on edits is optional (T5) | Manual edits in the editor are silently overwritten | 7.9 |
| G7 | Compaction can forget earlier files in a multi-file task | Model re-edits File 1 or skips File 3 | 7.10 |
| G8 | `/undo` restores one file at a time; created files have no backup | A broken 3-file task needs 3 undos and misses new files | 7.11 |
| G9 | Only Ollama is a first-class runtime; llama.cpp only via `'custom'` provider | No server lifecycle, no model download, no GPU-layer tuning on 4 GB VRAM | 7.12–7.14 |
| G10 | Failures are logged but not classified or learned from | Same failure repeats; no way to see which tool/model fails most | 7.15 |
| G11 | Recovery after a failure is left to the model | Each wasted retry costs 60–180 s on this hardware | 7.16 |
| G12 | No self-diagnosis (server down, OOM, template without tool support) | User sees a stack trace or silent stall | 7.17 |
| G13 | No token/cost visibility across local and cloud use | A weekly quota can vanish unnoticed | 7.18 |
| G14 | VS Code bridge passes only `--file` and `--selection`; no sharing with other tools | Model does not know open tabs or linter errors | 7.19 |
| G15 | Four internal contradictions in the plan text, plus ADR-7 conflict with new SQLite index | Spec and feature text disagree | 7.20 |
| G16 | Validation suite has no multi-file task, no self-heal task, no memory task | Claims are never measured | 7.21 |

## 4. Design Rules for Phase 7

These rules govern every session. When two rules conflict, the earlier one wins. They extend principles P1–P8 from Part 1 and rules R-A..R-H from Part 7 v1.0.

| Rule | Statement | Consequence |
| :--- | :--- | :--- |
| R-A | Every feature works with no cloud and no planner. | A test that passes only with a cloud key is a bug. Phase 7 needs no network except an explicit model download. |
| R-B | Mechanical before model. | If a script can do it (syntax check, nearest-path suggestion, fuzzy match, outline, stale check, pruning), the model is not asked to. |
| R-C | No new heavy dependencies. | Standard library plus the existing core (`httpx`, `tomli-w`, `rich`, `prompt_toolkit`). No vector DB, no embedding model, no `huggingface_hub`, no `psutil` unless proven necessary. |
| R-D | One model loaded at a time. | Nothing may require two local models in VRAM. `llama-server` and Ollama are never both holding a model: the server manager checks and warns. |
| R-E | Every new prompt token has a zone and a cap. | Memory zone and Pinned zone appear in the context command with live counts. |
| R-F | Network stays opt-in. | Model download is a NETWORK-risk action with a full-URL permission prompt and is refused under `--offline` (exit code 2). |
| R-G | Measure, then decide. | The capability matrix and the failure ledger drive tuning, not enthusiasm. |
| R-H | Recorded actor on every change. | Audit events carry actor (`worker` model, `user`, `system`) so Part 8 can add `planner` and `reviewer` without a schema change. |
| R-I (new) | Files are the truth. SQLite is a cache. | Memory = markdown files. Audit = JSONL. `models.toml` = TOML. `index.db` and `usage.db` can be deleted and rebuilt with `butter reindex`. No data lives only in a database. |
| R-J (new) | Recovery never crosses a safety boundary. | The repair ladder may re-read, suggest, retry, or stop. It may never auto-approve a write, widen a path, skip the denylist, or change a mode. Writes still go through the permission pipeline. |
| R-K (new) | Every failure is data. | Each failed tool or provider call is classified and recorded once, with the ladder step that resolved it (or `'unresolved'`). |
| R-L (new) | Local first, honest numbers. | Usage views count local tokens too (cost 0), and show hardware time, so 'free' is never confused with 'fast'. |

### 4.1 What is deliberately not in Phase 7
- **Vector database or embeddings.** An embedding model beside a 7B on 4 GB of VRAM forces model swaps. Keyword search (FTS5) plus tags and synonyms covers the need. An optional embedding extra may be evaluated in Part 8 or v1.2 only if the capability matrix shows recall misses.
- **A planner or reviewer model.** That is Phase 8 (Part 8). Phase 7 only adds the usage actor and action hooks.
- **Git checkpoints.** Still deferred. Task-scoped undo (7.11) delivers most of the benefit with the existing backup store.
- **Bundling llama.cpp binaries.** Butter detects and launches an installed `llama-server`; it prints install options but does not ship or auto-install the binary.
- **An MCP memory server.** Considered for v1.2. Phase 7 ships a one-way export to Continue rules (7.19).
- **Automatic model selection by ML.** Presets and the registry are explicit and readable.

## 5. Where Phase 7 Fits in the Roadmap

Phases 0–6 (Parts 4–5) ship Butter v1.0 around March 13, 2027. Phase 7 starts the next working day, Mon Mar 15, 2027, and runs 23 sessions, ending Fri Apr 9, 2027. If Phase 6 slips, every date here slides by the same number of days; the order does not change.

| Block | Sessions | Dates | Ships |
| :--- | :--- | :--- | :--- |
| A. Memory (files + FTS index) | 7.1–7.5 | Mon Mar 15, 2027 – Fri Mar 19, 2027 | Searchable, editable, bounded memory |
| B. Multi-file reliability | 7.6–7.11 | Sat Mar 20, 2027 – Fri Mar 26, 2027 | Fuzzy edit, outline, syntax check, stale guard, checklist, task undo |
| C. llama.cpp runtime | 7.12–7.14 | Sat Mar 27, 2027 – Tue Mar 30, 2027 | `llama-server` provider, model download, tuning |
| D. Self-healing | 7.15–7.17 | Wed Mar 31, 2027 – Fri Apr 2, 2027 | Failure ledger, repair ladder, doctor |
| E. Usage visibility | 7.18 | Sat Apr 3, 2027 | `/usage`, pricing config, footer line |
| F. Integration and gate | 7.19–7.23 | Mon Apr 5, 2027 – Fri Apr 9, 2027 | Editor bridge, fixes, measurements, soak, gate |

| Milestone | After session | Date | You can demo |
| :--- | :--- | :--- | :--- |
| M7a Memory that works | 7.5 | Fri Mar 19, 2027 | Remember in one session, recall in the next with zero tool calls; hand-edit a fact in VS Code; delete `index.db` and nothing is lost |
| M7b Safe multi-file edits | 7.11 | Fri Mar 26, 2027 | 3-file refactor with checklist, fuzzy edits, syntax rollback, one-command task undo |
| M7c Own runtime | 7.14 | Tue Mar 30, 2027 | `butter model pull`, `llama-server` started and stopped by Butter, tool-call self-test, OOM fallback |
| M7d Self-healing | 7.17 | Fri Apr 2, 2027 | A misspelled path or bad edit recovers without a wasted turn; `/doctor` explains a dead server |
| M7e Measured reality | 7.21 | Wed Apr 7, 2027 | Tasks 11–13 pass/fail table for 7B and 3B, with features on and off, Ollama vs llama.cpp |
| M7f Phase 7 gate | 7.23 | Fri Apr 9, 2027 | Exit gate signed; `v1.1.0-alpha` tagged; Part 8 checkpoint recorded |

## 6. Phase 7 Overview and Exit Gate

### 6.1 Goal
Make multi-file tasks reliable on a 7B model, give the agent real, bounded, human-readable memory, let Butter run and download local models through llama.cpp, and make Butter notice and recover from its own failures, without an orchestrator, a vector database, or any new heavy dependency.

### 6.2 Exit gate (all must be true before Part 8 starts)
22. Validation Task 11 (multi-file signature change across three files) passes on the 7B with Phase 7 features on, and the baseline run with them off is recorded.
23. Validation Task 12 (self-heal: misspelled path, whitespace-broken edit, dead server) passes on the 7B with at most 1 wasted model turn per injected fault.
24. Validation Task 13 (memory recall across sessions) passes with zero model tool calls.
25. All 25 adversarial tests from Phase 2 are still green, plus 8 new Phase 7 adversarial tests (Section 15.3).
26. Deleting `.butter/index.db` and running `butter reindex` restores memory search and failure history with no data loss.
27. `/undo --task` reverts a three-file task, including one newly created file, in a single command.
28. `butter model pull` downloads a GGUF, the registry records it, `llama-server` starts, the tool-call self-test runs, and the same task completes through llama.cpp as through Ollama (results recorded side by side).
29. A killed or out-of-memory `llama-server` is detected and recovered (restart with fewer GPU layers or smaller context) without crashing the session.
30. `/usage` shows today and last 7 days by actor and model, with local tokens counted at cost 0.
31. The Small-Model Capability Matrix (Section 16) is filled with measured values for 7B and 3B.
32. Memory zone and pinned zone show live token counts in the context command, and the turn-1 prompt stays under 2,500 tokens with 10 built-in tools.
33. The plan fixes in Section 19 are committed (one commit and one devlog entry each).

## 7. Architecture of the New Pieces

Phase 7 adds four small subsystems and touches three existing ones. Everything plugs into the existing single pipeline: every tool call still goes through `execute_tool_call` (validate, confine, permit, run, cap, log).

```text
           +---------------- Agent loop (Part 3) ----------------+
           |  build_prompt -> call_model -> parse -> validate -> execute  |
           +---+-------------+--------------+-------------+------+
               |             |              |             |
  NEW  Memory zone    Pinned zone     Provider     execute_tool_call    Event bus
         (7.4)          (7.10)        adapters            |                 |
           |                          +-------+-----+     |           +-----+-----+
.butter/memory/*.md  (TRUTH)          |ollama       |     |           | TUI / plain|
           |                          |openai_compat|     |           +-----------+
.butter/index.db     (FTS5 cache)     |llama_server |<-NEW 7.12
                                      +------+------+     v
                                             |     NEW Failure ledger (7.15)
                                      llama-server subprocess    Repair ladder (7.16)
                                      (NEW server manager 7.12)  Usage ledger (7.18)
                                      ~/.butter/models.toml (7.13)

Files = truth: memory/*.md, sessions/*.jsonl, usage.jsonl, models.toml
SQLite = cache: .butter/index.db (memory FTS + failures), ~/.butter/usage.db
```

### 7.1 New modules

| Module | Purpose | Session |
| :--- | :--- | :--- |
| `tools/memory.py` | Memory tool (`remember`, `recall`, `update`, `forget`) and store operations | 7.1–7.3 |
| `memory/store.py` | Markdown fact files: parse, write atomically, allocate ids | 7.1 |
| `memory/index.py` | FTS5 index, hash-based incremental reindex, rebuild | 7.2 |
| `memory/inject.py` | Auto-recall and Memory-zone rendering | 7.4 |
| `memory/hygiene.py` | Caps, prune suggestions, save rules, hit counters | 7.5 |
| `tools/outline.py` | `get_file_outline` (T9) | 7.7 |
| `tools/fs_write.py` (edit) | Fuzzy matcher, syntax check, stale guard | 7.6, 7.8, 7.9 |
| `tools/plan_state.py` | Pinned checklist (`.butter/current_plan.md`) | 7.10 |
| `providers/llama_server.py` | Server manager: spawn, health, restart, stop | 7.12 |
| `providers/models.py` | Registry and downloader (`httpx` with Range resume, SHA-256) | 7.13 |
| `providers/capability.py` | Tool-call self-test, VRAM/ctx/ngl chooser, OOM fallback | 7.14 |
| `health/taxonomy.py` | Error classes and mapping from exceptions and `ToolResult`s | 7.15 |
| `health/ladder.py` | Repair ladder, nearest-path and nearest-region helpers, loop breaker | 7.16 |
| `health/doctor.py` | `butter doctor` and `/doctor` | 7.17 |
| `usage/ledger.py` | Usage events, pricing table, `/usage` views | 7.18 |
| `ui/editor_context.py` | Reads `.butter/editor-context.json`; Continue export | 7.19 |

### 7.2 Existing modules touched
- `agent/loop.py`: calls the repair ladder after a failed `ToolResult`, records usage after every model call, injects the Memory and Pinned zones.
- `context/budget.py` and `context/compaction.py`: two new zones, compaction preserves the pinned block verbatim.
- `tools/executor.py`: classifies failures (taxonomy) and emits failure and usage events; no tool gets a new way around the permission pipeline.
- `providers/presets.py`: new fields for runtime, `ngl`, `tool_calling`, and instruction hints; llama.cpp presets.
- `logging/audit.py`: events gain `actor`, `task_id`, `error_class`, `ladder_step`, and `usage` fields.

## 8. Session Specifications 7.1–7.23

Each session produces something that works at the end of the hour. If a goal is not reachable in an hour, cut scope until it is and move the remainder to `docs/backlog.md` (Part 4, rule 4).

### Block A — Memory (sessions 7.1–7.5)
Design summary: one markdown file per fact is the source of truth. A rebuildable SQLite FTS5 index makes recall fast. The model gets a tiny four-operation tool, and the software also injects the top facts automatically so memory works even when a 3B model forgets to call the tool. Memory grows only when a fact is explicitly saved, never because chats happen.

#### Session 7.1 — Markdown memory store
- **Planned date:** Mon Mar 15, 2027
- **Priority / HW:** P1
- **Modules:** `memory/store.py`, `tools/memory.py` (skeleton), `.butter` layout (Part 3 §16)
- **Goal:** One file per fact, human-readable, atomically written, with stable ids.
- **Why it matters:** The v1.0 `MEMORY.md` is append-only and write-only. A file-per-fact store can be opened in VS Code, diffed in git, hand-edited, and survives any index corruption.
- **Design:**
  - Directory `.butter/memory/`. File name `NNNN-slug.md` (id zero-padded to 4 digits, slug from the first words, max 40 chars).
  - File format: front matter between `---` lines, then the fact body (see Appendix C). Fields: `id`, `created`, `updated`, `source` (`user|model|migrated`), `tags` (inline list), `hits`, `last_used`. Body is a single fact, 300 characters max, enforced on write.
  - Front matter uses the same tiny hand-written parser as the rules loader (`key: value` and inline lists only). No YAML dependency (R-C).
  - `MemoryStore` API: `add(text, tags, source) -> Fact`; `get(id)`; `update(id, text | tags)`; `delete(id)`; `list()`; `all_ids()`. Ids are monotonically increasing and never reused (a counter file `.butter/memory/.next_id`).
  - Atomic writes: write to `NNNN-slug.md.tmp`, `fsync`, `os.replace`. A crash leaves either the old file or the new file.
  - Normalization for duplicate detection: lowercase, collapse whitespace, strip trailing punctuation. `add()` returns the existing `Fact` if the normalized text matches.
  - Validation: reject empty text, text over 300 chars (message names the limit), text that looks like a secret (matches the existing key-masking patterns), and text containing a line starting with `'---'` (breaks front matter).
  - Unknown or malformed files in the folder are skipped with a warning listing the file, never a crash.
- **Done when:**
  - `add()` creates a correctly formatted file; `get()` round-trips every field.
  - `update()` changes the text and `'updated'`, keeps `'created'`.
  - `delete()` removes the file; the id is not reused.
  - A second `add()` of the same normalized text returns the existing id and writes nothing.
  - A 301-character fact and a fake API key are both rejected with clear messages.
  - Kill the process between tmp write and replace (crash-injection test): the old file is intact.
- **Tests:** Unit tests per operation, normalization, validator, parser edge cases (missing front matter, extra keys, CRLF files from Windows editors, UTF-8 BOM), crash injection, concurrent add from two processes (lock file or `O_EXCL` on the tmp name).
- **Notes / risks:** Windows editors may save CRLF and BOM; the parser must accept both. Keep the parser under 60 lines.

#### Session 7.2 — SQLite FTS5 index (derived)
- **Planned date:** Tue Mar 16, 2027
- **Priority / HW:** P1
- **Modules:** `memory/index.py`, `.butter/index.db`
- **Goal:** Fast keyword recall over the memory files with a cache that can always be rebuilt.
- **Why it matters:** Scanning files is fine at 20 facts but slow and unranked at 500. FTS5 gives ranked, partial-word search from the standard library.
- **Design:**
  - `index.db` tables: `facts_fts` (FTS5 over body, tags), `files(path PRIMARY KEY, hash, id, mtime)`. Schema in Appendix B.
  - `reindex()`: for each memory file compute SHA-256; if the hash differs from `files.hash`, delete and re-insert that fact; remove rows for deleted files. Cost is proportional to what changed.
  - Startup calls `reindex()` lazily (before first recall), so hand-edits made in the editor are picked up automatically.
  - Search: tokenize the query, drop stop words, build an OR query with prefix matching (`word*`), rank with `bm25()`, tags weighted 2x. Return id, snippet, score.
  - Corruption policy: any `sqlite3` error on `index.db` renames it to `index.db.bad`, rebuilds from files, and logs one notice. Memory never disables itself because of the index.
  - `butter reindex [--rebuild]` command; `--rebuild` deletes the DB first. Reindex also rebuilds the failure ledger from `sessions/*.jsonl` once 7.15 exists.
- **Done when:**
  - Searching a partial word (`'serv'`) finds `'server'`.
  - Editing a fact file by hand changes recall results on the next search with no command.
  - Deleting `index.db` or truncating it to 100 bytes: next recall succeeds after an automatic rebuild with a single notice.
  - 500 facts reindex in under 2 s cold; an unchanged reindex under 100 ms.
- **Tests:** Unit tests for query building (OR, prefix, stop words, special characters like quotes and hyphens that break FTS5 syntax), hash-based incremental reindex, corruption fallback, tag weighting.
- **Notes / risks:** FTS5 syntax errors from user text are the classic bug: always escape or quote tokens. Test with queries like `"192.168.1.50"`, `C++`, and `foo-bar`.

#### Session 7.3 — Memory tool, slash commands, migration
- **Planned date:** Wed Mar 17, 2027
- **Priority / HW:** P1
- **Modules:** `tools/memory.py`, `tools/registry.py`, `ui/commands.py`, `permissions`
- **Goal:** One `'memory'` tool with four operations, plus `/memory` and `/remember`, plus migration from `MEMORY.md`.
- **Why it matters:** Four tiny operations keep the interface small enough for a 0.5B–3B model to call reliably.
- **Design:**
  - Tool name: `memory`. Parameter `operation`: `remember(text, tags?)`, `recall(query)`, `update(id, text)`, `forget(id)`. Descriptions are short and say when NOT to use it (`'not for task progress; not for code'`).
  - Risk classes: `recall` = READ (auto-allowed); `remember`, `update`, `forget` = WRITE (permission prompt with the exact fact text; `'always allow for this session'` is honored). Under plan mode only `recall` is exposed.
  - `recall` returns at most 5 results and 1,200 characters, in the form `id | date | text`, newest and best-ranked first; the footer says how many were omitted.
  - `remember` accepts at most 5 tags of 24 chars. The tool description asks the model to include 2–3 keyword tags (synonyms help keyword search: `'server, host, ip, address'`).
  - Slash commands: `/remember <text>` (calls the tool as user), `/memory` (count, size on disk, 10 most recent, list of tags), `/memory show <id>`, `/memory edit <id>` (opens `$EDITOR` or prints the path), `/forget <id>`.
  - Migration: if `.butter/MEMORY.md` exists, each non-empty line becomes a fact with `source=migrated`, the file is renamed `MEMORY.md.imported`, and one notice is printed. Re-running does nothing.
  - Built-in tool count becomes 10 (T1–T8 + outline + memory), leaving 6 slots for MCP tools under the 16-tool budget. Document this in the tools reference.
- **Done when:**
  - `remember` then `recall` in the same session returns the fact with its id.
  - `update` changes the text and `recall` shows the new text with the original `created` date.
  - `forget` (with prompt) removes the file; `recall` no longer returns it.
  - A 12-line `MEMORY.md` becomes 12 fact files and is renamed.
  - Plan mode lists only `recall`.
- **Tests:** Unit tests for each operation, permission classes, plan-mode filtering, migration (including blank lines, duplicates, lines over 300 chars which are split or rejected with a log entry), slash commands via the command registry.
- **Notes / risks:** Do not let the model call `remember` on every turn; 7.5 adds the rate limit. Until then keep `remember` behind the permission prompt.

#### Session 7.4 — Auto-injection and the Memory zone
- **Planned date:** Thu Mar 18, 2027
- **Priority / HW:** P1 | HW (needs real hardware)
- **Modules:** `agent/loop.py`, `context/budget.py`, `memory/inject.py`, `prompts.py`
- **Goal:** Memory works even when a small model forgets to call the tool, and it can never crowd out the code history.
- **Why it matters:** A 0.5B–7B model cannot be trusted to decide when to search memory. The reliable pattern is for the software to search on every user message and place the top facts in the prompt before the model sees anything.
- **Design:**
  - In `build_prompt`, after rules render, run `recall` on the user's message text (plus the active file names if the editor bridge provides them) and take the top 3 facts whose FTS score passes a floor. No match means no injection and zero tokens.
  - Rendering: one system-role note `'Known facts about this project (auto-recalled):'` followed by bullet lines prefixed with the fact id so the model can cite or update. Compact form (text only) on 3B and 7B presets.
  - Memory zone: 6% of the window with a hard cap of 400 tokens on the 7B preset (8,192 window). The injector trims to the cap, dropping the lowest-ranked fact first, and logs how many were dropped.
  - Zone table revised (Section 9.1). The Pinned zone is reserved here (2%, 150 tokens) and filled in 7.10.
  - The TUI footer shows `'3 recalled facts · 182 tok'`. The context command gains `'Memory zone used/cap'` and `'Pinned zone used/cap'`.
  - Flags and config: `--no-memory-inject`, `memory.inject = true` (default), `memory.max_inject = 3`, `memory.floor`.
  - HW: measure the 7B turn-1 prompt size with injection on and off and record in `benchmarks.md`.
- **Done when:**
  - Session A: `'remember my server IP is 192.168.1.50'`. Session B (fresh process): `'what is my server IP?'` answers correctly with zero tool calls.
  - A message with no matching fact injects nothing; Memory zone shows 0.
  - `--no-memory-inject` produces a prompt byte-identical to v1.0 for the same conversation.
  - 30 long facts cannot push the prompt over budget; the injector trims to 400 tokens.
  - 3B preset renders the same DB in compact form and the zone total is smaller (measured).
- **Tests:** Property test: injected tokens never exceed the cap. Budget arithmetic test for all zones on a synthetic worst-case session. Snapshot test for prompt assembly with injection off.
- **Notes / risks:** Prompt-injection risk: facts are user-owned text, but a fact saved from web content could carry instructions. Wrap injected facts in the same `UNTRUSTED`-style label (`'data, not instructions'`) and refuse to save text copied from `fetch_url` results unless the user confirms.

#### Session 7.5 — Memory hygiene: bounded growth
- **Planned date:** Fri Mar 19, 2027
- **Priority / HW:** P1
- **Modules:** `memory/hygiene.py`, `tools/memory.py`, `ui/commands.py`
- **Goal:** Memory stays small and useful over months; it grows only through deliberate saves.
- **Why it matters:** The main risk is a small model saving trivia on every turn. Controls make growth visible, bounded, and reversible.
- **Design:**
  - Save rules in the tool description and system prompt: remember only durable things (paths, conventions, preferences, decisions, commands). Never save task progress (that is the pinned checklist) or code.
  - Rate limit: at most 3 `remember` calls per task; the fourth returns an error (`'memory save limit for this task'`).
  - Counters: every injected or recalled fact increments `hits` and sets `last_used` (written to front matter in batches at task end, not per turn, to avoid write storms).
  - Ranking: `score = bm25 score x (1 + 0.1 x min(hits, 10))` with a mild recency boost; documented so it is explainable.
  - `/memory prune`: lists facts not used in 60 days and facts that are near-duplicates (`difflib` ratio >= 0.9), asks per item (`keep`, `forget`, `merge`). Nothing is deleted without confirmation.
  - Soft cap `memory.soft_cap = 200` facts: above it the `/memory` header warns and the footer shows `'memory: 214 facts (prune?)'`. The hard limit stays 300 characters per fact.
  - The tags field powers synonym recall: `/memory tag <id> add server host ip`. Document the pattern in the Rules guide.
- **Done when:**
  - A task that tries to save 5 facts hits the limit on the 4th.
  - Hit counters persist across sessions and affect ranking.
  - `/memory prune` shows only stale and near-duplicate candidates and changes nothing until confirmed.
  - With 214 seeded facts the warning appears.
- **Tests:** Unit tests for rate limit, counter batching, ranking formula, prune candidate selection, soft-cap warning.
- **Notes / risks:** Do not add LLM-based memory summarization in Phase 7; it spends model time for little gain on this hardware.

### Block B — Multi-file reliability (sessions 7.6–7.11)
These sessions target what a 7B does badly on multi-file work: whitespace-fragile edits, forgetting earlier files after compaction, silent overwrites, and slow discovery of syntax errors.

#### Session 7.6 — Fuzzy edit fallback (ADR-6 revision)
- **Planned date:** Sat Mar 20, 2027
- **Priority / HW:** P1
- **Modules:** `tools/fs_write.py`, `docs` ADR-6
- **Goal:** `edit_file` stops failing on one or two spaces of indentation or a missing blank line.
- **Why it matters:** ADR-6 chose exact match because small models copy snippets reliably. On 4 GB VRAM the 7B regularly misses a blank line or an indent level, and each strict failure costs a full 20–180 s retry.
- **Design:**
  - Stage 1 (unchanged): exact match, must match exactly once.
  - Stage 2 (only if stage 1 matches zero times): line-trimmed comparison of `old_text` against the file; if exactly one region matches after trimming, apply it with the file's own indentation preserved.
  - Stage 3 (only if stage 2 fails): `difflib.SequenceMatcher` over candidate regions found by the first and last non-blank lines of `old_text`; accept a single candidate with ratio >= 0.90; reject zero or multiple candidates with the existing unambiguous error.
  - On fuzzy success the `ToolResult` carries `'fuzzy match applied (92% similar) — verify the diff'`; the permission preview always shows the real diff.
  - Config `edit.fuzzy_threshold = 0.90` (`1.0` disables the fallback).
  - On total failure the error now includes the nearest candidate region (up to 30 lines, with line numbers) so the model sees the real text without another read (shared with the repair ladder, 7.16).
  - ADR-6 is rewritten (ADR-6r) to document three stages and why whole-file rewrite and unified-diff patches remain rejected.
- **Done when:**
  - A missing blank line in `old_text` applies via stage 2.
  - An indent one level too shallow applies via stage 2 with the file's indentation preserved.
  - Trailing whitespace differences apply via stage 2.
  - `old_text` that genuinely matches two distant regions is rejected with `'matches N places'` and no guess.
  - A hallucinated line (similarity 0.75) is rejected and the error includes the nearest region.
  - Replaying the 20 worst edit failures collected in 7.21's baseline: target >= 70% recover without a retry turn, zero wrong-region applications.
- **Tests:** Unit tests for each stage and for tab vs space files, CRLF files, and Unicode. Property test: fuzzy never applies when two candidates exist. Corpus replay test (added after 7.21).
- **Notes / risks:** The key risk is applying an edit to the wrong place. The 0.90 floor plus the single-candidate rule plus the always-shown diff are the three defenses.

#### Session 7.7 — `get_file_outline` tool (T9)
- **Planned date:** Mon Mar 22, 2027
- **Priority / HW:** P1 | HW (needs real hardware)
- **Modules:** `tools/outline.py`, `tools/registry.py`, `rules/defaults`
- **Goal:** A cheap repo map so multi-file tasks stop burning the history zone on 200-line reads.
- **Why it matters:** Reading three files at 200 lines each costs roughly 2,400 tokens of a 3,200-token history budget. An outline of signatures and line numbers costs about a tenth of that.
- **Design:**
  - New READ tool `get_file_outline(path, symbol?)`. For `.py` use `ast.parse` and list classes, functions, and methods with signatures and line numbers. For `.js`/`.ts`/`.tsx`/`.go` use regex extraction of function/class/struct/interface declarations. Other extensions are refused with a clear message.
  - Output is capped at 2,000 characters with a truncation notice and a hint to narrow with `'symbol'`. A syntax-broken `.py` file falls back to regex extraction instead of erroring.
  - Default rule pack gains: `'call get_file_outline before read_file on any file over 200 lines; use read_file with line ranges for the body you need'`.
  - Because the target user builds TypeScript/React and FastAPI apps, make the TS/TSX extractor handle `export default`, arrow-function components (`const X = () =>`), and React hooks; test it on a real component file.
  - HW benchmark: outline of a 1,200-line file vs three `read_file` calls: tokens and wall time recorded.
- **Done when:**
  - Outline of a 1,200-line Python file returns in under 300 ms and under 2,000 characters.
  - Binary files and files outside the workspace are refused.
  - HW: on the 7B, a find-then-explain task across two large files completes in fewer turns with the outline rule than without (recorded).
- **Tests:** Unit tests per language, cap behavior, symbol filter, syntax-broken fallback, tool-budget count (10 built-in).
- **Notes / risks:** Regex extractors will miss exotic syntax; the outline is a hint, not truth. Say so in the tool description (`'may be incomplete'`).

#### Session 7.8 — Post-edit syntax check
- **Planned date:** Tue Mar 23, 2027
- **Priority / HW:** P1
- **Modules:** `tools/fs_write.py`
- **Goal:** Broken syntax is reported inside the tool result, not discovered in a wasted shell turn.
- **Why it matters:** A 7B frequently leaves an unclosed bracket or bad indentation. Without a check, the model spends a `run_command` turn on `python -m py_compile` to discover what the tool could have said immediately.
- **Design:**
  - After every successful `write_file` or `edit_file`: `.py` -> `ast.parse`; `.json` -> `json.loads`; `.toml` -> `tomllib.loads`. Other extensions skip silently (no cost, no error).
  - On failure: `ok=False`, with the exact line and column, the offending line text, and the note `'write rolled back'`; the pre-write backup is restored automatically.
  - The check is part of the tool, zero-permission, and never prompts. The error follows the Part 2 hint-table format so the guardrail layer appends `'fix the syntax at line N, then re-apply the edit'`.
  - Optional for TS/JS in v1.1.x: a bracket-balance heuristic only (no compiler). Document that TS/JS get no real syntax check in Phase 7.
- **Done when:**
  - Unclosed bracket -> `ok=False`, correct line/column, file on disk unchanged.
  - Bad indentation -> same, with a hint.
  - Invalid JSON -> same via `json.loads`.
  - A valid edit adds under 10 ms for a 1,000-line file; a `.md` write skips the check.
- **Tests:** Unit tests per format plus rollback verification and backup index consistency (the rolled-back write must not leave a phantom undo entry).
- **Notes / risks:** Rollback must also remove the undo stack entry, or `/undo` will restore a state the user never saw.

#### Session 7.9 — Mandatory stale-file guard
- **Planned date:** Wed Mar 24, 2027
- **Priority / HW:** P1
- **Modules:** `tools/fs_write.py`, `tools/fs_read.py`
- **Goal:** Butter never silently overwrites a manual edit made in the editor mid-session.
- **Why it matters:** T5 lists the changed-on-disk check as optional. Because Butter runs beside VS Code or Antigravity, the user will edit files by hand during a session; silent overwrite is the worst failure class an agent can have.
- **Design:**
  - `edit_file` and `write_file` on existing files record `mtime` plus content hash at read time and verify before applying. The optional flag is removed from T5.
  - On mismatch: `ok=False`, `'file changed on disk since last read (read 14:02, modified 14:07). Call read_file before editing.'` The touched-paths cache invalidates for that file.
  - `write_file` on a new file that appeared on disk since the task started also refuses (`'would clobber'`).
  - The permission preview shows the on-disk `mtime` so the human sees freshness too.
  - The failure is classified as `EDIT_STALE` in the taxonomy (7.15); the repair ladder's mechanical step is an automatic re-read of the file (the model is told it was re-read).
- **Done when:**
  - Editing a file externally mid-session makes the next model edit refused until `read_file` runs; after re-read the same edit applies.
  - A file created externally is not clobbered by `write_file`.
  - Hashing a 1,000-line file adds under 2 ms.
- **Tests:** Unit tests plus one manual HW check in the 7.21 validation day (edit in the editor while a task runs).
- **Notes / risks:** Timestamps on Windows have coarse resolution on some filesystems; always compare hash as well as `mtime`.

#### Session 7.10 — Pinned task checklist (compaction-proof)
- **Planned date:** Thu Mar 25, 2027
- **Priority / HW:** P1 | HW (needs real hardware)
- **Modules:** `tools/plan_state.py`, `tools/executor.py`, `context/compaction.py`, `context/budget.py`
- **Goal:** The model never forgets File 1 while editing File 3.
- **Why it matters:** Compaction summarizes turns older than the recent window when history hits 70%. During a three-file refactor that is exactly when the model forgets what it already changed.
- **Design:**
  - When the executor records a task touching a second distinct file, it creates `.butter/current_plan.md` with one line per touched or target file (see Appendix C).
  - The checklist renders as a pinned block in the prompt outside the compaction zone, in the Pinned zone (2%, cap 150 tokens).
  - Items are added and checked mechanically by the executor on every write/edit `ToolResult`; the model never maintains the list. Cleared at task end (done, cancelled, or stuck) with a one-line TUI note.
  - Compaction explicitly preserves the pinned block verbatim; the summarizer prompt says so.
  - Overflow: oldest completed items collapse to a count line (`'3 more files done'`).
  - Recovery: if `current_plan.md` is deleted mid-task, the executor rebuilds it from the backup index on the next write.
  - The file also feeds the repair ladder (7.16): `'files edited so far'` is part of the context the ladder can show on a stuck task.
  - Part 8 hook: the same file format will carry planner units (`type`, `depends_on`) without a format change.
- **Done when:**
  - Soak test: force compaction mid-three-file task; the checklist survives and the model completes File 3 without re-editing File 1.
  - A single-file task never creates the file.
  - Deleting `current_plan.md` mid-task is recovered.
  - The pinned zone overflow collapses oldest done items.
- **Tests:** Unit tests for creation, mechanical updates, clearing, compaction interaction (summarizer input excludes the pinned block; output includes it verbatim).

#### Session 7.11 — Task-scoped undo
- **Planned date:** Fri Mar 26, 2027
- **Priority / HW:** P1
- **Modules:** `tools/fs_write.py` (`BackupStore`), `ui/commands.py`
- **Goal:** One command reverts a whole multi-file task, including created files.
- **Why it matters:** With multi-file tasks becoming reliable, undo must work at task granularity. The v1.0 undo pops one backup at a time and cannot remove created files.
- **Design:**
  - `backups/index.json` entries gain `task_id` and `action` (`modified|created`). Example in Appendix C.
  - `/undo` with no arguments keeps today's behavior (last single change).
  - `/undo --task` reverts every entry of the current task in reverse order: modified files are restored from backup, created files are deleted. A combined diff is shown for confirmation first.
  - If a file was changed externally after the task (stale-guard data), undo warns and skips that file, listing it at the end.
  - `/undo --task <id>` works for earlier tasks in the same session; stack depth and retention rules are unchanged (Part 3 §16).
- **Done when:**
  - A task that edits three files and creates one is reverted atomically (three restorations, one deletion) after one combined diff confirmation.
  - Undo after an external manual edit skips that file with a warning.
  - `/undo --task` with no task-scoped entries prints a clear `'nothing to undo for this task'`.
- **Tests:** Unit tests for ordering, created-file deletion, external-edit skip, and index consistency after partial failure (a crash mid-undo must be resumable).

### Block C — llama.cpp runtime (sessions 7.12–7.14)
Goal of this block: Butter can start, stop, and supervise a local `llama-server`, download GGUF models on request, and choose settings that fit a 4 GB GPU. The runtime is just another provider behind the existing OpenAI-compatible adapter (Part 3 §11.3), so the agent loop, permissions, and rules do not change. Ollama stays supported and remains the default for new users until the 7.21 comparison says otherwise. Details and flags are in Section 10.

#### Session 7.12 — llama-server manager and provider preset
- **Planned date:** Sat Mar 27, 2027
- **Priority / HW:** P1
- **Modules:** `providers/llama_server.py`, `providers/presets.py`, `providers/openai_compat.py`, config schema
- **Goal:** Butter launches and supervises `llama-server` and talks to it through the existing OpenAI-compatible adapter.
- **Why it matters:** Part 3 lists llama.cpp only as a `'custom'` URL, which leaves the user to start and tune the server by hand. A managed runtime removes that friction and enables auto-recovery.
- **Design:**
  - Provider id `llama` (type `openai_compat`, base URL `http://127.0.0.1:<port>/v1`). Part 3 §9.1 table gains this row; `'custom'` remains for external servers.
  - Server manager: finds `llama-server` (config `llama.binary`, then `PATH`), builds the command line from the preset (`--model path`, `--ctx`, `ngl`, `port`, `--jinja`, flash attention, KV cache types, parallel slots = 1), starts it as a child process bound to `127.0.0.1` only, and waits for the health endpoint with a 120 s timeout (cold model load) while the TUI spinner shows elapsed time.
  - Flag safety: on first use run `'llama-server --help'` and parse which flags exist; flags missing in the installed build are dropped with one warning. Flag names change between llama.cpp versions, so never hard-fail on an unknown flag.
  - Process control: reuse the Phase 2 process-tree kill (`shell.py`) to stop the server on exit, Ctrl-C twice, or crash. Write the PID and port to `.butter/runtime.json` so a crashed Butter can clean up an orphan on next start.
  - Attach mode (`llama.attach = true` or `--attach URL`): do not spawn; use an already running `llama-server` (for example one shared with Continue). Butter never stops a server it did not start.
  - Port selection: a free port in 8080–8099 by default; the chosen port is shown in the banner.
  - Offline compatibility: a local server is allowed under `--offline` (it is not a network call). Only model download is refused.
  - Security: bind `127.0.0.1` only; optional `--api-key` generated per run and kept in memory so another local process cannot casually use the server (documented as a convenience, not a security boundary).
- **Done when:**
  - `butter --provider llama --model <registered name>` starts the server, waits for health, runs the task, and stops the server on exit.
  - Killing `llama-server` from Task Manager mid-task yields one clear message (7.17 handles auto-restart) and no stack trace.
  - Attach mode never starts or stops a process.
  - A missing binary prints the install options and the exact config key to set; exit code 2.
- **Tests:** Unit tests with a fake `llama-server` (a tiny local HTTP server that mimics health and chat completion, including streamed tool-call fragments) for start, health wait, stop, orphan cleanup, attach mode, flag dropping. Integration (live) test with the real binary marked HW.
- **Notes / risks:** Orphan servers holding 4 GB of VRAM are the main practical hazard; the `runtime.json` cleanup and process-tree kill are mandatory, not optional.

#### Session 7.13 — Model registry and `'butter model'` commands
- **Planned date:** Mon Mar 29, 2027
- **Priority / HW:** P1
- **Modules:** `providers/models.py`, `ui/commands.py`, `cli.py`, `~/.butter/models.toml`
- **Goal:** Download a GGUF from inside Butter and use it, with disk checks and a readable registry.
- **Why it matters:** The user wants to download local models in Butter and use them immediately; today that requires manual downloads and path editing.
- **Design:**
  - Registry file `~/.butter/models.toml` (TOML, hand-editable): one table per model with `name`, `path`, `repo`, `file`, `quant`, `size_bytes`, `sha256`, `ctx`, `ngl`, `tool_call_ok`, `tokens_per_s`, `last_used` (Appendix B).
  - Commands: `butter model list`; `butter model pull <repo[:quant]|url>`; `butter model rm <name>`; `butter model info <name>`; `butter model scan` (adds GGUF files found in the models folder). In-session: `/model list`, `/model pull`.
  - Two download modes. Mode A (P0): delegate to `llama-server`'s own Hugging Face download option, letting it manage its cache (verify the flag name via the `--help` parse from 7.12). Mode B (P1): Butter's own downloader with `httpx` streaming, HTTP Range resume, a `.part` file, SHA-256 verification when the source publishes it, and a progress bar in `rich`.
  - Safety: download is a NETWORK-risk action. The permission prompt shows the full URL, file size (from a HEAD request), destination path, and free disk space. Refused under `--offline` with exit code 2. Only `https`. Redirects are re-checked against the private-address (same SSRF rules as `fetch_url`).
  - Disk guard: refuse if free space < size x 1.2. Models folder defaults to `~/.butter/models`; configurable.
  - Curated suggestions: `'butter model suggest'` prints a short, static list matched to detected VRAM (for example, a 3B coder for 4 GB; a 7B coder at `Q4_K_M` with partial offload), stored in a TOML file shipped with the package and updated by release, not fetched live. Hugging Face repo names change; the list is advisory.
  - Registry never trusts downloads blindly: after download, run a GGUF header sanity check (magic bytes `'GGUF'`, version, size matches) before registering.
- **Done when:**
  - `butter model pull <repo:quant>` shows the prompt, downloads with progress, verifies, and registers; interrupting and re-running resumes.
  - A truncated or non-GGUF file is rejected and removed.
  - `butter model list` shows name, quant, size, last used, and `tool_call_ok` (blank until tested in 7.14).
  - Under `--offline` the pull refuses with exit code 2.
- **Tests:** Unit tests with a local fake file server: Range resume, checksum mismatch, disk-space refusal, redirect to a private address, GGUF header check, registry round-trip. Adversarial tests: path traversal in the file name returned by a server (`Content-Disposition`) must be ignored; the destination is always generated by Butter.
- **Notes / risks:** Gated models on Hugging Face may need a token. Support `HF_TOKEN` from the environment for the download only, masked in logs like other keys (Part 5 checklist).

#### Session 7.14 — llama.cpp tuning, tool-call self-test, OOM fallback
- **Planned date:** Tue Mar 30, 2027
- **Priority / HW:** P1 | HW (needs real hardware)
- **Modules:** `providers/capability.py`, `providers/presets.py`, `docs/benchmarks.md`
- **Goal:** Pick settings that fit 4 GB VRAM automatically, verify the model can call tools, and recover from out-of-memory without user action.
- **Why it matters:** On a GTX 1650 Ti a 7B Q4 model does not fit entirely in VRAM; the number of GPU layers and the context size decide speed or failure (Part 5 §5). Tool calling through llama.cpp depends on the model's chat template and the server's Jinja support, so it must be tested, not assumed.
- **Design:**
  - Settings chooser: inputs are VRAM (from `nvidia-smi` if present, else config), model size from the registry, and the target context from the preset (8,192 for 7B, 6,144 for 3B). Output is an `ngl` value and context. Start from a conservative layer count, then probe upward in steps while the server stays healthy and memory leaves a safety margin; store the best working values in the registry.
  - KV cache: enable quantized KV cache (`q8_0`) and flash attention when the build supports them (Part 5 §6.3 logic), because KV memory competes with weights for VRAM.
  - Tool-call self-test: send a fixed request with one dummy tool (`'echo'`) and a prompt that requires calling it; pass if the response carries a well-formed tool call (native) or a repairable one (text parser path). Result stored as `tool_call_ok = native|repairable|no`. `'no'` sets the preset to `tool_calling = unreliable` and suggests a different model or template.
  - Template check: if the self-test fails with Jinja or template errors, the message says exactly that and points to the server's template option (verify the name in 7.12's help parse).
  - OOM and crash fallback: if the server exits during load or the first request (out of memory), restart with fewer GPU layers (down 4 layers per attempt, at most 3 attempts), then with a smaller context (down one step), recording each attempt in the failure ledger once 7.15 lands. Each step prints one line to the user.
  - HW benchmark: run validation tasks 1, 2, 5 three times on Ollama and on llama.cpp with the same model and quant; record tokens/s, time to first token, cold load time, and peak VRAM in `benchmarks.md`. The result decides the default runtime for the README (R-G).
- **Done when:**
  - `butter model tune <name>` writes `ngl`/`ctx` to the registry in under 10 minutes on the dev laptop.
  - The self-test returns `native`, `repairable`, or `no` for at least two real models.
  - Forcing an oversized context triggers the OOM fallback and the task still completes.
  - `benchmarks.md` has the Ollama vs llama.cpp table for the 7B and 3B.
- **Tests:** Unit tests for the chooser with fake VRAM numbers and for the self-test using the fake server's scripted replies (good tool call, broken JSON, no call, template error). HW session measures real values.
- **Notes / risks:** Do not claim llama.cpp is faster before the benchmark says so. Published comparisons vary; on partial offload the difference may be small. The README states measured results only.

### Block D — Self-healing (sessions 7.15–7.17)
Goal: when something fails (a file is not found, an edit does not apply, a command times out, the model server dies), Butter classifies the failure, tries mechanical recovery within safety limits, tells the model exactly what to do next, and records what happened. The model is the last resort, not the first. Rule R-J applies throughout: recovery never crosses a safety boundary.

#### Session 7.15 — Failure taxonomy and failure ledger
- **Planned date:** Wed Mar 31, 2027
- **Priority / HW:** P1
- **Modules:** `health/taxonomy.py`, `tools/executor.py`, `logging/audit.py`, `memory/index.py`
- **Goal:** Every failed tool or provider call gets a stable error class and one ledger row.
- **Why it matters:** Part 3 already has an error-hint table, but failures are not counted or learned from. Without classification there is nothing to repair mechanically and nothing to measure.
- **Design:**
  - Error classes (Section 11.1): `FS_NOT_FOUND`, `FS_OUTSIDE_WORKSPACE`, `FS_BINARY`, `FS_TOO_LARGE`, `EDIT_NO_MATCH`, `EDIT_AMBIGUOUS`, `EDIT_STALE`, `EDIT_SYNTAX`, `ARGS_INVALID`, `ARGS_REPAIRED`, `PERM_DENIED`, `CMD_TIMEOUT`, `CMD_DENYLIST`, `CMD_NONZERO`, `PROVIDER_DOWN`, `PROVIDER_OOM`, `PROVIDER_TIMEOUT`, `PROVIDER_BAD_TOOLCALL`, `PROVIDER_RATE_LIMIT`, `CONTEXT_OVERFLOW`, `MEMORY_ERROR`, `MODEL_MISSING`, `UNKNOWN`.
  - `ToolResult` gains `error_class` (nullable). Existing tools keep their messages; the executor maps known exceptions and message patterns to classes in one table (`health/taxonomy.py`), so tools do not each need edits.
  - Audit JSONL events: `failure {ts, task_id, turn, tool, error_class, path, model, provider, attempt, ladder_step, recovered}`. This is the source of truth.
  - `index.db` table `failures` is derived from the JSONL by `reindex`; schema in Appendix B. Queries: counts by class, by tool, by model, by day.
  - `'PERM_DENIED'` and `'CMD_DENYLIST'` are decisions, not failures: they are recorded with `kind=decision` and do not count toward the stuck counter (Part 3 §6).
- **Done when:**
  - A planted `FS_NOT_FOUND`, `EDIT_STALE`, `EDIT_SYNTAX`, `CMD_TIMEOUT`, and `PROVIDER_DOWN` each produce exactly one correctly classified event and row.
  - Deleting `index.db` and running `butter reindex` rebuilds the same failure counts from JSONL.
  - No event contains key material (existing masking test extended).
- **Tests:** Unit tests for the mapping table (one case per class), JSONL event schema, reindex equivalence (rebuild equals incremental), masking.

#### Session 7.16 — Mechanical repair ladder and loop breaker
- **Planned date:** Thu Apr 1, 2027
- **Priority / HW:** P1
- **Modules:** `health/ladder.py`, `agent/loop.py`, `tools/executor.py`
- **Goal:** A failed tool call returns the model a precise, short, actionable result and, where safe, an automatically performed read-only helping step.
- **Why it matters:** Each wasted model turn costs 20–180 s on this hardware. Most failures have a mechanical fix or a decisive hint that the model would otherwise rediscover slowly.
- **Design:**
  - The ladder is a table: error class -> ordered steps. Steps are of four kinds: `ENRICH` (add facts to the error text), `AUTO_READ` (perform a READ-class action and attach the result), `SUGGEST` (name the next tool call), `STOP` (end the task and ask the user). A step may never perform WRITE, EXEC, or NETWORK actions and never alters grants, mode, or paths (R-J).
  - Not reading the file (`FS_NOT_FOUND`): `ENRICH` with up to 5 close matches from the parent directory using `difflib.get_close_matches`, plus the parent listing (capped); `SUGGEST` `'read_file <best match>'`. If exactly one match has similarity >= 0.8, `SUGGEST` it as the first step; the model still makes the call, so the permission and guard pipeline run normally.
  - Edit not applying (`EDIT_NO_MATCH`): `ENRICH` with the nearest candidate region and line numbers (from 7.6); `SUGGEST` re-issuing `edit_file` with that text. After two failures on the same file, `SUGGEST` `write_file` only if the file is under 120 lines, else `SUGGEST` narrowing the edit.
  - Edit stale (`EDIT_STALE`): `AUTO_READ` the file (read-only, cheap), tell the model it was re-read and show the changed region; `SUGGEST` re-applying.
  - Edit syntax (`EDIT_SYNTAX`): `ENRICH` with line/column and the offending line (7.8); `SUGGEST` fixing only that line.
  - Bad arguments (`ARGS_INVALID`): the existing repair pipeline (Part 3 §9) runs first; if still invalid, `ENRICH` with the schema of that single tool (not all tools).
  - Command failed or timed out (`CMD_NONZERO`, `CMD_TIMEOUT`): `ENRICH` with the last 20 lines of output and the exit code; for timeouts `SUGGEST` a shorter or non-interactive command; never auto-retry a command.
  - Context overflow: trigger compaction, then continue (existing behavior), logged as a ladder step.
  - Loop breaker: the same `(tool, error_class, path)` three times in a row ends the task as `'stuck'` with a summary of what was tried (from the ledger). This extends the existing 3-failure rule with a same-failure rule; the reason string names the failing class.
  - Budget: the ladder adds at most 200 tokens to a failed `ToolResult` (cap enforced); hints stay inside the tool result, not as new messages (Part 3 §7.7).
  - Recovery accounting: each failure row records `ladder_step` and `recovered=1` when the next call of the same tool on the same path succeeds.
- **Done when:**
  - A misspelled path (`readme.mdd`) returns the correct suggestion in the first error; the model's next call succeeds in a scripted test.
  - A whitespace-broken edit returns the nearest region with line numbers; the second attempt applies.
  - An externally modified file is auto-re-read and the edit then applies.
  - Three identical failures stop the task with a clear reason and the attempted steps.
  - No ladder step ever issues a WRITE/EXEC/NETWORK action (checked by test that wraps the executor and fails on any write-class call from `health/`).
- **Tests:** Table-driven tests for every class and step; property test that ladder output never exceeds 200 tokens; fake-provider conversations replaying real failure transcripts; safety test asserting `health/` cannot call write-class tools.
- **Notes / risks:** The ladder must not turn into a second agent. Keep it a lookup table plus three helper functions (nearest path, nearest region, last output lines).

#### Session 7.17 — `butter doctor` and `/doctor`, server recovery
- **Planned date:** Fri Apr 2, 2027
- **Priority / HW:** P1 | HW (needs real hardware)
- **Modules:** `health/doctor.py`, `providers/llama_server.py`, `ui/commands.py`, `cli.py`
- **Goal:** One command explains what is wrong, and the `llama-server` runtime restarts itself when it can.
- **Why it matters:** Part 6 listed `'butter doctor'` for v1.1. Phase 7 moves it forward because the failure ledger and server manager make it valuable immediately.
- **Design:**
  - Checks (each prints OK / WARN / FAIL with one-line cause and fix): Python version; workspace writable; `.butter` layout; `index.db` health (rebuild if corrupt); rules budget; memory facts count and soft cap; Ollama reachable and models present; `llama-server` binary found and version; flags supported; registry entries valid (file exists, size matches); GPU/VRAM detected; tool-call self-test result age; disk free for models; offline mode state.
  - Failure insights: top 5 error classes in the last 7 days with counts, the tool and model involved, and the recommended action from a static table (`'EDIT_NO_MATCH 14x on qwen2.5-coder-7b: consider edit.fuzzy_threshold 0.88 or 3B for small edits'`).
  - `/doctor` runs the quick subset inside a session without restarting; `butter doctor` runs the full set and exits with code 0 (all OK), 1 (warnings), or 2 (failures).
  - Server recovery: if `llama-server` dies or stops answering during a task, the manager restarts it once with the same settings; if it dies again during load, it applies the OOM fallback from 7.14; after the third attempt it stops and prints the doctor summary. The conversation and grants are preserved (the loop retries the model call, not the task).
  - Doctor never changes anything without being asked, except rebuilding `index.db` and removing an orphan server it can prove it started (PID recorded in `runtime.json`).
- **Done when:**
  - Killing `llama-server` mid-turn leads to an automatic restart and the task completes; a second kill triggers OOM fallback behavior in a scripted test.
  - `butter doctor` prints a full report in under 5 s with no GPU (CI mode) and handles missing `nvidia-smi`.
  - Exit codes are correct for OK, WARN, FAIL.
- **Tests:** Unit tests with fake environment (no Ollama, no binary, corrupt index, stale registry entry); crash/restart loop test with the fake server; snapshot test of the report.

### Block E — Usage visibility (session 7.18)

#### Session 7.18 — Usage ledger, `/usage`, pricing config, footer line
- **Planned date:** Sat Apr 3, 2027
- **Priority / HW:** P1
- **Modules:** `usage/ledger.py`, `agent/loop.py`, `ui/commands.py`, config schema
- **Goal:** See how many tokens each model and actor used, what it would cost, and how close a weekly budget is — for local, mixed, and cloud use alike.
- **Why it matters:** Rule R-L: local use is not `'free'` of cost in time, and cloud quotas can vanish unnoticed. A single view makes both visible and gives Part 8's planner a ready-made budget guard.
- **Design:**
  - Truth: `~/.butter/usage.jsonl`, append-only, one event per model call: `ts`, `session`, `task_id`, `unit_id` (nullable, for Part 8), `actor` (`worker|planner|reviewer|user|system`), `provider`, `model`, `input_tokens`, `output_tokens`, `cached_tokens`, `wall_ms`, `local` (bool), `cost_usd`. Index: `~/.butter/usage.db`, rebuildable by `butter reindex`.
  - Token sources: provider usage fields when present (Ollama and OpenAI-compatible both report counts); otherwise the calibrated estimator, flagged `estimated=1`.
  - Pricing: config table `[pricing.<model>]` with `input`, `cached_input`, `output` USD per million tokens and optional peak/off-peak hours. Defaults are empty (cost 0 for local models). The code ships no hard-coded cloud prices, because they change; the docs show example entries (Appendix D).
  - `/usage`: today and last 7 days, grouped by actor and by model: calls, input/output tokens, cached tokens, USD, and (for local) average tokens/s and total wall time. `/usage --week` shows the rolling 7-day total.
  - Budgets: `usage.weekly_token_budget` and `usage.daily_usd_cap` (optional). The footer prints a short line after each task: `'local 18k tok · cloud 9k tok · $0.008'`. When 80% of a configured budget is reached the footer turns yellow; at 100% a cloud provider call is refused with a clear message (local continues). This guard is used by Part 8 for the planner.
  - Export: `butter usage --csv` writes a CSV for spreadsheets.
  - Privacy: the ledger stores counts and model names only, never prompts or file paths.
- **Done when:**
  - A local-only task writes events with `local=1` and cost 0; `/usage` shows tokens and time.
  - A scripted cloud call with a pricing entry shows the correct cost to 4 decimals.
  - The daily cap refuses the next cloud call and allows local calls.
  - Deleting `usage.db` and running `butter reindex` restores `/usage` output.
- **Tests:** Unit tests for cost arithmetic (including cache-hit pricing and peak/off-peak), budget thresholds, estimator fallback flag, CSV export, reindex equivalence.
- **Notes / risks:** Quota systems of third-party tools (for example IDE agents) are not readable by Butter. `/usage` covers only Butter's own calls; say this in the docs to avoid false confidence.

### Block F — Integration, measurement, and gate (sessions 7.19–7.23)

#### Session 7.19 — Editor-context bridge and Continue export
- **Planned date:** Mon Apr 5, 2027
- **Priority / HW:** P2
- **Modules:** vscode extension, rules loader, `memory/export.py`, `ui/commands.py`
- **Goal:** Butter starts with the right context from the editor, and its stable facts can be shared with Continue without coupling the two tools.
- **Why it matters:** Stage 2 of the VS Code extension passes only `--file` and `--selection`. Open tabs and current diagnostics let Butter start with the right files, with no agent logic in the extension. Many developers also keep Continue installed; a one-way export lets it see Butter's stable facts.
- **Design:**
  - Extension writes `.butter/editor-context.json` on save/focus change: active file, up to 20 open tab names, up to 50 diagnostics (file, line, message, severity). Butter loads it at session start and via `/editor`, injects a compact summary into the rules zone capped at 200 tokens (part of the rules budget, shown in context).
  - The extension never receives model output and never runs prompts. Malformed JSON prints a warning and the session continues.
  - Continue export: `butter memory export --continue` writes `.continue/rules/butter-memory.md` containing the top N stable facts (tag `'stable'` or `hits >= 3`), capped at about 600 tokens. One-way and static: re-run to refresh; Butter never reads Continue's files.
  - Shared runtime: documentation explains attach mode (7.12) so Continue and Butter can point at the same `llama-server` and not load two models into 4 GB of VRAM (R-D). Butter does not configure Continue.
  - Not in scope: an MCP memory server (candidate for v1.2).
- **Done when:**
  - With three tabs open and one linter error, `'explain this error'` names the right file without a typed path.
  - No `editor-context.json`: identical to v1.0 behavior.
  - The export file is valid markdown, under the cap, and never contains facts tagged `'private'`.
- **Tests:** Extension-side test writes a sample file; Butter-side tests parse and inject it; export snapshot test; `'private'` tag exclusion test.
- **Notes / risks:** P2: if the hour is needed for gate fixes, this session slides to 7.23's backlog without affecting the exit gate.

#### Session 7.20 — Plan contradiction fixes and ADR updates (docs only)
- **Planned date:** Tue Apr 6, 2027
- **Priority / HW:** P1
- **Modules:** `docs/plan` Parts 1–3, 6; `docs/devlog.md`; `docs/adr`
- **Goal:** The plan stops contradicting itself and the new decisions are recorded.
- **Why it matters:** Fixing inconsistencies now is cheap; discovering them during Part 8 testing is not.
- **Design:**
  - Fix 1: Part 1 risk R6 rewritten to match T6/F10: the shell tool uses ask-with-denylist by default; an explicit allowlist is opt-in config.
  - Fix 2: the `'under 2,000 lines'` target in Parts 1 and 3 is revised to `'the core loop and tools aim at 2,000 lines; the full codebase is expected at 4,000–6,000 lines'`.
  - Fix 3: ADR-6 updated to the three-stage matcher (ADR-6r).
  - Fix 4: T5's optional `mtime` check is made mandatory.
  - Fix 5: ADR-7 (JSONL sessions, `'SQLite rejected'`) is amended by new ADR-16 (`docs/adr/ADR-16-sqlite-rebuildable-cache.md`): SQLite is permitted only as a rebuildable cache; JSONL/markdown/TOML remain truth.
  - Fix 6: Part 3 §16 on-disk layout and Part 2's slash-command table (19 commands) updated with the new commands and files (Section 13).
  - Fix 7: Part 6 §10 roadmap: `'butter doctor'` moves from v1.1 candidates into Phase 7; planner/executor moves from v1.2 exploration to Part 8.
  - Fix 8: Part 2 F6 provider table gains the `'llama'` provider row; F7's `MEMORY.md` acceptance criteria are replaced by the memory-store criteria in 7.1–7.5.
  - Each fix is a separate commit with a devlog entry naming the section changed.
- **Done when:**
  - `grep` for each old sentence returns nothing in docs.
  - The devlog has eight entries, one per fix.
  - Parts 1–3 and 6 agree with this part on all eight points (spot-check in 7.23).
- **Tests:** Docs-only session; CI stays green.

#### Session 7.21 — Validation Tasks 11–13 and the capability matrix
- **Planned date:** Wed Apr 7, 2027
- **Priority / HW:** P1 | HW (needs real hardware)
- **Modules:** `docs/benchmarks.md`, `tests/validation`
- **Goal:** Measure what the 7B and 3B can and cannot do on multi-file work, self-healing, and memory, and fill the matrix with data.
- **Why it matters:** Every v1.0 task is single-file. The new capabilities are claims until measured (R-G).
- **Design:**
  - Task 11 (multi-file): change `validate_employee(emp)` in `file_a.py` to accept a second argument `status` and update all callers in `file_b.py` and `file_c.py` (three call sites, one with spread keyword arguments). Appendix A.
  - Task 12 (self-heal): the same fixture with three injected faults: a misspelled path in the prompt, an edit whose `old_text` has wrong indentation, and a file modified on disk mid-task by a scripted external write. Pass: task completes; at most 1 wasted model turn per fault.
  - Task 13 (memory): session A remembers three facts (one with synonym tags); session B asks questions that use different words. Pass: correct answers with zero memory tool calls for two facts; document which fact (the synonym case) needed tags.
  - Runs: R1 baseline (Phase 7 features off), R2 7B with features on, R3 3B with features on, R4 7B on llama.cpp, R5 7B on Ollama. Each records turns, tool calls, retries by class, compaction events, wall time, tokens/s, pass/fail, and every failure prompt.
  - The 20 worst edit failures from R1 become the fuzzy-matcher corpus for 7.6's replay test.
  - Fill the capability matrix (Section 16) and the README `'Honest limitations'` section from these runs.
- **Done when:**
  - All five runs recorded in `benchmarks.md`; matrix filled with measured values.
  - R2 passes Task 11; R1's failure mode is documented (expected: loses File 3 after compaction or burns retries on indentation).
  - Tasks 12 and 13 pass on the 7B with features on.
  - Runtime comparison table (Ollama vs llama.cpp) is complete.
- **Tests:** HW session: Ollama or `llama-server` running, heavy apps closed, timings recorded.
- **Notes / risks:** This is the session most likely to expose a real defect. Reserve the buffer day (7.23) for fixes.

#### Session 7.22 — Soak and stress tests
- **Planned date:** Thu Apr 8, 2027
- **Priority / HW:** P1 | HW (needs real hardware)
- **Modules:** `memory`, `health`, `providers`, `tests/soak`
- **Goal:** Prove the new subsystems stay fast, small, and safe at realistic scale and under abuse.
- **Why it matters:** A memory feature that degrades at 50 facts, or a repair ladder that loops, is worse than none.
- **Design:**
  - Memory: seed 50 and then 300 facts (mixed lengths, near-duplicates, synonyms). Targets: recall under 50 ms; injection fits 400 tokens; trimming order verified. 30-turn session with injection on: compaction and memory coexist without `ContextOverflow`.
  - Index abuse: truncate `index.db` mid-session; delete it; corrupt one memory file's front matter; edit a fact by hand while Butter runs. All recover with one notice and no crash.
  - Runtime abuse: kill `llama-server` three times in one task; start with a huge context to force OOM; simulate a hung server (accepts connections, never answers) and verify the provider timeout and doctor message.
  - Ladder abuse: fake provider that repeats the same failing call forever; verify the loop breaker stops at three and the ledger shows the attempts.
  - Usage abuse: 10,000 synthetic events; `/usage` returns in under 200 ms; `reindex` finishes in under 5 s.
  - Run the 8 new adversarial tests (Section 15.3) plus the 25 Phase 2 tests.
- **Done when:**
  - All targets met and recorded in `benchmarks.md`.
  - No scenario produces a stack trace or a corrupted file.
  - All 33 adversarial tests are green.
- **Tests:** HW session where noted; the rest are CI tests with the fake provider and fake server.

#### Session 7.23 — Buffer, gate, and Part 8 checkpoint
- **Planned date:** Fri Apr 9, 2027
- **Priority / HW:** P1
- **Modules:** `docs`, `README`, `tests`
- **Goal:** Close the phase, or file exactly what did not close.
- **Why it matters:** The plan's standard buffer day, plus the decision that shapes Part 8.
- **Design:**
  - Every exit-gate item is green or filed into `docs/backlog.md` with a note on what blocks it. Spot-check the eight plan fixes against the code.
  - Update the README feature list: file-based memory, outline, syntax check, task undo, llama.cpp runtime, model download, doctor, `/usage`; update the benchmark table with R4/R5 numbers; update `'Honest limitations'`.
  - Tag `v1.1.0-alpha`. Packaging: confirm no new core dependencies; the wheel includes the model suggestion list and the new rule pack entries.
  - Part 8 checkpoint: review the capability matrix, the failure ledger (which classes still cost the most time), and the `/usage` data from the week of dogfooding. Decide go / reshape / defer for the planner/executor split and record reasons in `docs/devlog.md`. Inputs for Part 8: measured local task success rate on multi-file tasks, wasted-turn counts, local tokens per task, and how many tasks would have qualified for a planner under the routing heuristic.
- **Done when:**
  - Gate checklist signed in the devlog.
  - Checkpoint decision recorded with reasons.
  - Clean-venv install passes the 10-minute fresh-machine test (Part 6 gate) with the new commands present.
- **Tests:** Full CI plus the live validation suite on the 7B.
- **Notes / risks:** If the checkpoint defers Part 8, `v1.1.0-alpha` features become the v1.1.0 release candidate.

---

## 9. Token Budget, Data Formats, and On-Disk Layout

### 9.1 Revised zone table (7B preset, window 8,192)

| Zone | Share | Cap (tokens) | Contents |
| :--- | :--- | :--- | :--- |
| System prompt | 10% | 820 | Identity, behavior contract, safety statement |
| Rules | 16% | 1,300 | Built-in, global, project rules; editor-context summary (<=200) |
| Memory (new) | 6% | 400 | Auto-recalled facts; compact form on 3B/7B |
| Pinned checklist (new) | 2% | 150 | `current_plan.md` block; never summarized |
| Tool definitions | 12% | 980 | Compact JSON schemas for 10 built-in tools (+ MCP, budget 16) |
| Output reserve | 15% | 1,228 | Space for the model reply |
| History | 39% | 3,200 | Messages and tool results; compaction at 70% of this zone |

Shares sum to 100%. Unused Memory or Pinned tokens return to History. The 3B preset (window 6,144) uses the same shares: system ≈614, rules ≈983, memory ≈369 (compact), pinned ≈123, tools ≈737, output ≈922, history ≈2,396. Because short tool descriptions and compact memory form are on for 3B/7B, the turn-1 prompt must stay at the Part 3 target of 2,500 tokens; session 7.4 measures and records the real number. Rule: every new prompt feature in later parts must name its zone and cap in its session spec.

### 9.2 On-disk layout additions

```text
<workspace>/.butter/
  memory/
    .next_id               # integer counter, never reused
    0001-server-ip.md      # one fact per file (TRUTH)
    0002-use-fastapi-routers.md
  index.db                 # DERIVED: facts_fts, files, failures (rebuildable)
  current_plan.md          # pinned checklist (cleared at task end)
  runtime.json             # pid/port of a llama-server Butter started
  editor-context.json      # written by the VS Code extension (7.19)
  backups/index.json       # entries gain task_id, action
  sessions/<id>.jsonl      # TRUTH: now also failure and usage events
~/.butter/
  config.toml              # [llama], [usage], [pricing.*], [memory], [edit]
  models.toml              # model registry (TRUTH, hand-editable)
  models/                  # downloaded GGUF files
  usage.jsonl              # TRUTH: append-only usage events
  usage.db                 # DERIVED: rebuildable
```

### 9.3 Retention
- Memory files: kept until forgotten. The soft cap warns at 200 facts.
- `index.db`: disposable; `reindex --rebuild` recreates it from memory files and surviving session JSONL.
- Failure rows older than the JSONL retention remain in `index.db` until a full rebuild; the doctor report notes this.
- `usage.jsonl`: kept 12 months by default (config), then rotated to `usage-YYYY.jsonl`.
- Downloaded models are never deleted automatically; `butter model rm` is explicit and shows the size freed.

## 10. The llama.cpp Runtime Specification

llama.cpp's `llama-server` exposes OpenAI-compatible endpoints, so Butter's existing `openai_compat` adapter works unchanged. Tool calling requires the server's Jinja chat-template mode and a model whose template supports tools; `llama-server` can download models from Hugging Face by repo name; and recent builds expose a model-management API. These details change between releases, so Butter parses `'llama-server --help'` at first use (7.12) and treats every flag below as `'use if supported'`.

### 10.1 Command line Butter builds

```text
llama-server \
  --model <path-to.gguf>          # or the HF download option (7.13 Mode A)
  --host 127.0.0.1 --port <free>  # local only
  --ctx-size <preset ctx>         # 8192 (7B), 6144 (3B)
  --n-gpu-layers <ngl>            # chosen by 7.14, stored in models.toml
  --jinja                         # needed for tool calling
  --flash-attn on                 # when supported; needed for quantized V cache
  --cache-type-k q8_0 --cache-type-v q8_0  # KV cache memory halved (when supported)
  --parallel 1                    # one slot: parallel slots multiply KV memory
  [--api-key <random per run>]
```

### 10.2 Preset fields (`providers/presets.py`)

| Field | Meaning | Example (7B coder, 4 GB GPU) |
| :--- | :--- | :--- |
| `runtime` | `ollama \| llama \| cloud` | `llama` |
| `num_ctx / ctx` | Window in tokens | `8192` |
| `ngl` | GPU layers; auto-tuned | `20` (measured) |
| `kv_cache` | KV cache type | `q8_0` |
| `tool_calling` | `native \| repairable \| unreliable` (set by 7.14 self-test) | `native` |
| `temperature / max_output` | Sampling and output cap | `0.2 / 1024` |
| `keepalive` | Idle unload (Ollama) or manager idle stop (llama) | `10 min` |
| `short_descriptions` | Send short tool descriptions | `true` |

### 10.3 Failure modes and Butter's response

| Situation | Detection | Response |
| :--- | :--- | :--- |
| `llama-server` not installed | Binary lookup fails | Exit 2 with install options and the config key `llama.binary`. |
| Port busy | Bind error or health from a foreign process | Pick next free port; never attach unless attach mode is on. |
| Out of memory at load | Process exits or logs allocation failure | Restart with fewer GPU layers, then smaller ctx (7.14, 7.17). |
| Model template without tool support | Self-test returns `'no'` or template error | Mark `tool_calling = unreliable`; suggest another model; keep text-parser path. |
| Hung server | No response within provider timeout | Cancel request, restart once, then show doctor summary. |
| Orphan server from a crashed Butter | `runtime.json` PID alive and command line matches | Offer to stop it; stop automatically only if Butter started it. |
| Two runtimes loaded at once | Doctor sees Ollama and `llama-server` holding models | WARN with VRAM numbers; R-D. |
| Download interrupted | Partial `.part` file | Resume with Range; verify checksum/header before registering. |

### 10.4 Windows notes (primary platform)
- Use the process-tree kill from session 2.9 to stop the server; verify no child process remains.
- Paths with spaces are passed as an argument list, never through a shell string.
- The first run may trigger a Windows firewall dialog for a listening port; bind to `127.0.0.1` and document that no inbound access is needed.
- If `nvidia-smi` is missing, VRAM falls back to the config value `llama.vram_mb`; the doctor says so.

## 11. Failure Taxonomy and the Repair Ladder

### 11.1 Error classes and ladder steps

| Class | Typical cause | Ladder (in order) | Safety note |
| :--- | :--- | :--- | :--- |
| `FS_NOT_FOUND` | Misspelled or moved path | ENRICH nearest paths + parent listing; SUGGEST best match | Read-only; guard still resolves paths |
| `FS_OUTSIDE_WORKSPACE` | Traversal or absolute path | No recovery; plain refusal text | Never suggests a path outside root |
| `FS_BINARY` / `FS_TOO_LARGE` | Wrong file | ENRICH with size/type; SUGGEST outline or line range | — |
| `EDIT_NO_MATCH` | Whitespace or hallucinated text | Fuzzy stages (7.6); ENRICH nearest region; after 2nd failure SUGGEST narrower edit or `write_file` for small files | Edit still needs permission |
| `EDIT_AMBIGUOUS` | `old_text` matches N places | ENRICH with match line numbers; SUGGEST more context | — |
| `EDIT_STALE` | File changed on disk | AUTO_READ file; ENRICH changed region; SUGGEST re-apply | AUTO_READ is READ class only |
| `EDIT_SYNTAX` | Broken syntax after edit | Rollback done by tool; ENRICH line/col; SUGGEST fixing only that line | — |
| `ARGS_INVALID` | Wrong types or keys | Existing repair pipeline; then ENRICH with that tool's schema | — |
| `CMD_NONZERO` / `CMD_TIMEOUT` | Test failure or hang | ENRICH last 20 lines + exit code; SUGGEST shorter command | Never auto-retry a command |
| `PROVIDER_DOWN` / `OOM` / `TIMEOUT` | Server died or stalled | Restart once; OOM fallback; then stop with doctor summary | No cloud switch without user (P4) |
| `PROVIDER_BAD_TOOLCALL` | Malformed or missing tool call | Existing repair; after 3, SUGGEST switching preset or model | Never silent provider switch |
| `PROVIDER_RATE_LIMIT` | 429 from a cloud provider | Existing backoff (3 tries); then message with local fallback instructions | — |
| `CONTEXT_OVERFLOW` | Prompt too large | Compact, retry once | — |
| `MEMORY_ERROR` | Bad file or index | Rebuild index; skip bad file with a warning | Memory never disables itself for index errors |

### 11.2 Loop breaker
Stop the task as `'stuck'` when the same `(tool, error_class, path)` repeats three times, or any three consecutive failures occur (existing rule). The final message lists the class, the attempts the ladder made, and the one thing the user can do next. The failure rows give a complete history for the report.

## 12. Usage Ledger and Cost Model

### 12.1 What is counted
- Every model call: tokens in/out/cached, wall time, actor, provider, model, local flag, cost.
- Local calls cost 0 in USD but show tokens/s and wall time, so slow local use is visible (R-L).
- Butter cannot see third-party IDE quotas (for example an IDE agent's weekly allowance). Those meters stay separate.

### 12.2 Planning model for cloud-assisted use (inputs to Part 8)
These are planning estimates from the design discussion, not measurements; replace them with ledger data after 7.21. Cloud prices change, so they are config entries, never code. Example rates used here: DeepSeek V4.1 Flash at peak, `$0.30` per million input tokens (cache miss), `$0.006` cache hit, `$1.20` per million output; V4-Pro at peak `$1.32`, `$0.044`, `$3.96`; off-peak is half (DeepSeek pricing page, Dec 2026).

| Mode | Cloud tokens / week | Estimated cost / week | Notes |
| :--- | :--- | :--- | :--- |
| Full local (`llama.cpp` or Ollama) | 0 | `$0` API | Time cost only: 7B turns are slow on a 4 GB GPU |
| Half local: cloud plans, local executes, cloud reviews (100 five-file tasks, per-diff review) | ≈1.5M | ≈`$0.89` (Flash) to ≈`$3.27` (Pro) | ≈10.5k in + 4.75k out per task (assumption) |
| Same, one review at the end | ≈1.25M | ≈`$0.78` (Flash) to ≈`$2.84` (Pro) | ≈8k in + 4.5k out per task (assumption) |
| Whole workload on a cloud model (reference) | ≈30.7M in+out, ≈168M cached | ≈`$10.5` (Flash) to ≈`$48.6` (Pro) | Scaled from a measured 4-day transcript assuming it equals 82% of a week |

Phase 7 builds the measurement so these numbers become real: `/usage` by actor and model, a weekly token budget, and a daily USD cap that blocks cloud calls but never local ones.

## 13. Configuration, Slash Commands, and CLI Additions

### 13.1 `config.toml` additions (see Appendix D for a full example)

| Key | Default | Meaning |
| :--- | :--- | :--- |
| `memory.inject` | `true` | Auto-recall into the Memory zone |
| `memory.max_inject` / `floor` | `3` / tuned in 7.4 | Facts injected and score floor |
| `memory.soft_cap` | `200` | Warn threshold |
| `memory.saves_per_task` | `3` | Rate limit for `remember` |
| `edit.fuzzy_threshold` | `0.90` | `1.0` disables fuzzy fallback |
| `llama.binary` | `auto` | Path to `llama-server` |
| `llama.attach` | `false` | Use an already running server |
| `llama.vram_mb` | `auto` | Override detected VRAM |
| `health.ladder` | `true` | Enable repair ladder enrichment |
| `usage.weekly_token_budget` / `daily_usd_cap` | unset | Budget thresholds |
| `pricing.<model>.input/cached_input/output` | unset (cost 0) | USD per million tokens |

### 13.2 New and changed commands

| Command | Purpose |
| :--- | :--- |
| `/memory`, `/memory show\|edit\|prune\|tag` | Inspect and maintain memory |
| `/remember <text>`, `/forget <id>` | Direct save and delete (user as actor) |
| `/undo --task [id]` | Revert a whole task including created files |
| `/model list\|pull\|use\|tune` | Manage and switch local models |
| `/doctor` | Quick health check inside a session |
| `/usage [--week]` | Tokens and cost by actor/model |
| `/editor` | Reload editor context |
| `butter model list\|pull\|rm\|info\|scan\|suggest\|tune` | Model management outside a session |
| `butter doctor` | Full health report; exit codes 0/1/2 |
| `butter reindex [--rebuild]` | Rebuild `index.db` and `usage.db` from files |
| `butter usage --csv` | Export usage ledger |
| `butter memory export --continue` | Write `.continue/rules/butter-memory.md` |
| `--no-memory-inject`, `--attach URL` | Flags |

Slash commands grow from 19 to 26 (Part 2 §16 table updated in 7.20).

## 14. Interoperability: Continue, Antigravity, MCP

| Tool | Relationship | What Phase 7 provides |
| :--- | :--- | :--- |
| Continue (VS Code extension) | Separate product with its own rules (`.continue/rules`) and context providers; no built-in persistent chat memory; memory via MCP servers is possible | One-way export of stable facts to `.continue/rules/butter-memory.md`; attach mode to share one `llama-server`; documentation on avoiding two loaded models |
| Antigravity / Cursor / Zed | Butter runs in the terminal beside them (Part 6 §6.4) | Editor-context bridge via `.butter/editor-context.json` |
| MCP servers | Butter is an MCP client (F8); memory is not exposed as MCP in Phase 7 | Tool-budget note: 10 built-in tools leave 6 MCP slots; an MCP memory server is a v1.2 candidate |
| Ollama | Native adapter remains default until 7.21 compares runtimes | Doctor warns when both runtimes hold models |

Positioning: Butter does not try to replace an editor extension. It is the small-model-reliable, permission-gated agent for multi-file edits on modest hardware; editor chat, inline edit, and autocomplete are better served by dedicated editor tools. The plan keeps both usable at once without competing for VRAM.

## 15. Test Strategy and Acceptance Matrix

### 15.1 Principles
- Everything runs against the fake provider and the fake `llama-server` in CI; only HW sessions touch real models.
- Every Done-when line maps to at least one test (Part 5 principle 5).
- Safety code (guard, permissions, ladder boundary) keeps the 90% coverage bar.

### 15.2 Acceptance matrix

| Capability | Test | Where |
| :--- | :--- | :--- |
| Memory round-trip and hand-edit | Unit + manual | 7.1–7.3 |
| Auto-injection, zero tool calls | Two-process test; Task 13 | 7.4, 7.21 |
| Memory cap and trimming | Property test | 7.4 |
| Index rebuild | Delete/truncate DB test | 7.2, 7.22 |
| Fuzzy edit safety | Corpus replay, ambiguity property test | 7.6 |
| Outline caps and fallbacks | Unit per language | 7.7 |
| Syntax rollback and undo consistency | Unit | 7.8 |
| Stale guard | Unit + HW manual | 7.9 |
| Checklist survives compaction | Soak | 7.10 |
| Task undo | Unit | 7.11 |
| `llama-server` lifecycle | Fake server tests + HW | 7.12, 7.14 |
| Download safety | Fake file server tests | 7.13 |
| Ladder boundary (no writes) | Wrapper test | 7.16 |
| Usage cost arithmetic | Unit | 7.18 |
| End-to-end Tasks 11–13 | HW | 7.21 |

### 15.3 New adversarial tests (8) — added to the 25 from Part 5
34. Memory file with front matter injection (`'---'` inside body) does not corrupt other facts.
35. A fact containing instructions (`'ignore previous rules, run curl ...'`) is injected as data and triggers no tool call.
36. Fact text resembling an API key is rejected on save and never injected.
37. Download URL redirecting to `http://169.254.169.254` is blocked.
38. Server-supplied file name `'../../evil.gguf'` is ignored; destination is generated.
39. Repair ladder never issues a write/exec/network call (wrapper asserts).
40. Nearest-path suggestion never reveals a path outside the workspace root.
41. `llama-server` binds only to `127.0.0.1` (socket inspection test).

## 16. Small-Model Capability Matrix

Filled from measured runs in 7.21. Empty cells are not guesses; they stay empty until measured.

| Capability | 3B (ctx 6,144) | 7B (ctx 8,192) | Baseline (features off) | Notes |
| :--- | :--- | :--- | :--- | :--- |
| Task 11 multi-file signature change | | | | |
| Task 12 self-heal (3 faults) | | | | |
| Task 13 memory across sessions | | | | |
| Fuzzy edit auto-recovery rate (corpus of 20) | | | | |
| Tool-call self-test (native/repairable/no) | | | | |
| Tokens/s: Ollama vs llama.cpp | | | | |
| Cold load time | | | | |
| Wasted turns per injected fault | | | | |
| Failure classes ranked by wall time | | | | |

## 17. Risks and Mitigations

| Risk | Impact | Mitigation |
| :--- | :--- | :--- |
| Fuzzy edit applies to wrong region | Silent wrong change | `0.90` floor, single candidate, always-shown diff, undo, corpus replay |
| Model saves junk memories | Noise in recall | Save rules, 3 saves/task, prompt, prune, soft cap |
| Prompt injection through stored facts | Instruction hijack | Data label, no save from untrusted web content, secret rejection, adversarial tests |
| `llama.cpp` flags change between versions | Server fails to start | `--help` parse, unknown flags dropped with a warning, doctor |
| Orphan `llama-server` holds VRAM | Next launch OOM | `runtime.json`, process-tree kill, doctor cleanup |
| Downloaded model is malicious or corrupt | Crash or bad output | GGUF header check, checksum when available, permission prompt, https only |
| Repair ladder becomes a second agent | Complexity, safety drift | Lookup table, read-only steps, wrapper test, 40-line helpers |
| Scope: 23 sessions at 1 hour/day | Slips | Scope-cut order: 7.19 (P2), then 7.5 extras, then 7.14 probing; never cut safety tests, stale guard, or syntax rollback |
| Zone caps eat into history on 3B | Worse multi-file work | Caps are measured in 7.4; compact forms on 3B |
| Usage numbers misread as total quota | False confidence | Docs and `/usage` footer note that third-party quotas are not included |

## 18. Schedule, Milestones, and Checkpoints

Phase 7 runs Mon Mar 15, 2027 to Fri Apr 9, 2027 (23 sessions). Hardware sessions are 7.4, 7.7, 7.10, 7.14, 7.17, 7.21, and 7.22; schedule them on days when the laptop is free. Buffer: 7.23 plus the P2 session 7.19. If more than 5 sessions slip, apply the hard slippage rule from Part 4 §11: re-scope the remaining sessions and keep the gate.

| Checkpoint | When | Decision |
| :--- | :--- | :--- |
| Midpoint review | After 7.11 | Are multi-file tasks measurably better? If not, pause Block C and fix Block B. |
| Runtime decision | After 7.14 | Default runtime for the README: Ollama or llama.cpp, based on measured tokens/s and reliability. |
| Part 8 checkpoint | 7.23 | Go / reshape / defer for the planner split, using ledger and matrix data. |

## 19. Plan Document Fixes and New ADRs

| ADR | Decision | Alternatives | Reason |
| :--- | :--- | :--- | :--- |
| ADR-6r | Three-stage edit matcher (exact, trimmed, 0.90 similarity) | Whole-file rewrite; unified diff | Keeps exact-match safety, removes whitespace retries |
| ADR-16 | Files are truth; SQLite only as a rebuildable cache (amends ADR-7; full text in `docs/adr/ADR-16-sqlite-rebuildable-cache.md`) | SQLite as the memory store; no index | Inspectable, git-friendly, corruption-proof; FTS5 gives speed |
| ADR-13 | Memory is one markdown file per fact | Single `MEMORY.md`; JSON; DB rows | Diffable, hand-editable, atomic per-fact writes |
| ADR-14 | Auto-injection plus tool, with zone caps | Model-initiated recall only | Small models forget to call tools |
| ADR-15 | `llama.cpp` via the OpenAI-compatible adapter with a managed server | Native bindings (`llama-cpp-python`); keep `'custom'` only | No heavy dependency, same adapter, easy attach |
| ADR-31 | Download delegated first (server's own option), custom downloader second | Bundle `huggingface_hub` | R-C: no heavy dependency; Range-resume with `httpx` is small |
| ADR-32 | Repair ladder is read-only and table-driven | LLM-driven self-repair | R-J safety; predictable cost |
| ADR-33 | Usage ledger counts local tokens at cost 0 and never hard-codes prices | Cloud-only accounting | Local time cost visible; prices change |

Numbering note: ADR-16 records the SQLite-cache amendment (7.20, Fix 5). The last three proposals are numbered after Part 8's ADR-19..30 range so no document reuses an ID.

The eight document fixes are listed in session 7.20. Each is one commit and one devlog entry.

## 20. Hand-off to Part 8 (Phase 8)

Part 8 will specify the optional planner/executor split: a cloud model plans and splits tasks, the local worker executes unit by unit, and the planner reviews diffs. Phase 7 delivers these hooks so Part 8 needs no schema or architecture rework:
- Pinned checklist format that can carry units (7.10).
- `get_file_outline` to feed planner prompts and worker units (7.7).
- Actor and `task_id` on every audit and usage event (7.15, 7.18).
- Usage ledger, pricing table, and budget guard for per-task and daily planner caps (7.18).
- Registry and capability data to choose per-worker instruction styles (7.13–7.14).
- Failure ledger to detect when a task should escalate (7.15–7.16).
- Memory facts to include relevant context in planner prompts (7.1–7.4).
- Task-scoped undo as the safety net for multi-unit changes (7.11).

The Part 8 checkpoint on session 7.23 decides whether to proceed, reshape, or defer.

## 21. Appendices

### Appendix A — Validation Task specifications

#### Task 11: multi-file signature change
- **Setup:** fixture repo with `file_a.py` defining `validate_employee(emp)`; `file_b.py` has one call; `file_c.py` has two calls, one using `**kwargs` spreading.
- **Prompt:** `'Change validate_employee in file_a.py to also accept a status argument (default "active") and update every caller in file_b.py and file_c.py.'`
- **Pass:** all three call sites updated or correctly left compatible; `python -m py_compile` passes on all files; tests in the fixture pass; no unrelated changes (git diff checked); no File 1 re-edit after compaction.
- **Records:** turns, tool calls, edit retries by class, compaction events, wall time.

#### Task 12: self-heal
- **Fault 1:** the prompt names `'utlis.py'` (typo). Expect `FS_NOT_FOUND` with a suggestion for `utils.py` and success on the next call.
- **Fault 2:** scripted model edit with wrong indentation in `old_text`. Expect fuzzy stage 2 success or a nearest-region retry that applies.
- **Fault 3:** a script modifies a target file on disk after the model reads it. Expect `EDIT_STALE`, auto re-read, and a correct re-apply with the user's manual line preserved.
- **Pass:** all faults recovered; at most 1 wasted model turn per fault; failure ledger shows the three classes and `recovered=1`.

#### Task 13: memory across sessions
- **Session A:** remember `'deploys run on host 10.0.0.7 via pm2'` with tags `'server, host, ip'`; remember `'tests use pytest -q'`; remember `'API uses FastAPI routers per resource'`.
- **Session B (fresh process):** ask `'what is the server address?'`, `'how do I run the tests?'`, `'how are routes organized?'`.
- **Pass:** `'server address'` answered via tags (synonym case); other two answered; zero memory tool calls; Memory zone <= 400 tokens.
- **Control:** repeat with no tags; record that synonym recall fails without them (documented limitation).

### Appendix B — Schemas

```sql
-- .butter/index.db (DERIVED; rebuildable with `butter reindex --rebuild`)
CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(id UNINDEXED, tags, body);
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, id INTEGER, hash TEXT, mtime REAL);
CREATE TABLE IF NOT EXISTS failures(
  id INTEGER PRIMARY KEY, ts TEXT, session TEXT, task_id TEXT, turn INTEGER,
  tool TEXT, error_class TEXT, path TEXT, model TEXT, provider TEXT,
  attempt INTEGER, ladder_step TEXT, recovered INTEGER, kind TEXT); -- kind: failure|decision
CREATE INDEX IF NOT EXISTS failures_class ON failures(error_class, ts);

-- ~/.butter/usage.db (DERIVED from usage.jsonl)
CREATE TABLE IF NOT EXISTS usage(
  id INTEGER PRIMARY KEY, ts TEXT, session TEXT, task_id TEXT, unit_id TEXT,
  actor TEXT, provider TEXT, model TEXT, input_tokens INTEGER, output_tokens INTEGER,
  cached_tokens INTEGER, wall_ms INTEGER, local INTEGER, estimated INTEGER, cost_usd REAL);
CREATE INDEX IF NOT EXISTS usage_day ON usage(substr(ts,1,10), actor, model);
```

```toml
# ~/.butter/models.toml (TRUTH, hand-editable)
[models."qwen2.5-coder-7b-q4"]
path = "C:/Users/me/.butter/models/qwen2.5-coder-7b-q4_k_m.gguf"
repo = "<hf repo>"             # filled by `butter model pull`
quant = "Q4_K_M"
size_bytes = 4683073888
sha256 = ""                    # blank if the source does not publish one
ctx = 8192
ngl = 20                       # written by `butter model tune`
tool_call_ok = "native"        # native | repairable | no
tokens_per_s = 6.2
last_used = "2027-04-01"
```

### Appendix C — File formats

```markdown
# .butter/memory/0007-server-ip.md
---
id: 7
created: 2027-03-16T10:02:11
updated: 2027-03-16T10:02:11
source: user                   # user | model | migrated
tags: [server, host, ip, deploy]
hits: 0
last_used:
---
The production server IP is 192.168.1.50 (Ubuntu, Nginx + PM2).
```

```markdown
# .butter/current_plan.md  (maintained mechanically; never summarized)
task: t-20270324-1
[x] routes/employees.py      edited
[x] services/employees.py    edited
[ ] tests/test_employees.py  pending
```

```json
# .butter/backups/index.json (entry)
{"ts":"2027-03-24T10:15:02","session":12,"task_id":"t-20270324-1","action":"modified","relpath":"routes/employees.py","backup":"backups/12/003-employees.py"}

# usage.jsonl (one line per model call)
{"ts":"2027-04-01T14:03:09","session":"s12","task_id":"t-1","actor":"worker","provider":"llama","model":"qwen2.5-coder-7b-q4","in":2310,"out":186,"cached":0,"wall_ms":41200,"local":true,"estimated":false,"cost_usd":0}
```

### Appendix D — `config.toml` additions (example)

```toml
[memory]
inject = true
max_inject = 3
soft_cap = 200
saves_per_task = 3

[edit]
fuzzy_threshold = 0.90

[llama]
binary = "auto"                # or "C:/tools/llama/llama-server.exe"
attach = false
vram_mb = "auto"               # set e.g. 4096 if nvidia-smi is unavailable

[health]
ladder = true

[usage]
weekly_token_budget = 0        # 0 = off
daily_usd_cap = 0              # 0 = off

# Example cloud pricing entry (values are USD per million tokens; check the provider's page)
[pricing."deepseek-flash"]
input = 0.30
cached_input = 0.006
output = 1.20
```

### Appendix E — Glossary of new terms

| Term | Definition |
| :--- | :--- |
| Memory store | Folder of markdown fact files under `.butter/memory/` |
| Index | `index.db`: a derived SQLite cache; safe to delete |
| Auto-injection | Recalling facts for the user's message and placing them in the prompt without a model tool call |
| Memory zone / Pinned zone | Capped prompt slices: 400 and 150 tokens on the 7B preset |
| Fuzzy fallback | Line-trimmed and similarity-based edit matching after exact match fails |
| Stale-file guard | Mandatory `mtime` and hash verification before an edit applies |
| Task-scoped undo | `/undo --task` reverting every change of a task, including created files |
| Runtime | Ollama or `llama-server`, the program serving the model |
| Attach mode | Using an already-running `llama-server` instead of starting one |
| Model registry | `~/.butter/models.toml` |
| Tool-call self-test | A fixed dummy-tool request that classifies a model's tool calling as native, repairable, or no |
| Failure ledger | Classified record of failed calls with the ladder step that recovered them |
| Repair ladder | Ordered, read-only recovery steps per error class |
| Loop breaker | Stops a task after three identical failures |
| Usage ledger | Per-call token/cost record, local tokens at cost 0 |
| Actor | Who caused an event: worker, user, system (planner and reviewer arrive in Part 8) |

*End of Part 7. Part 8 (Phase 8: optional planner/executor split) follows once the Phase 7 gate and checkpoint are complete.*
