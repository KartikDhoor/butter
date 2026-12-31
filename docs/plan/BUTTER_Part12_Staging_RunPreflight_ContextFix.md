# Butter — Part 12 (Revised v2): Baseline Review + Per-Hunk Staging, Dynamic Context, Repo Map & Context Breakdown Fix

> **Status:** Approved Plan — Ready for Step 1 (Plan Only, no code written yet)
>
> **Confirmed Decisions:**
> - **Review model:** Write to the real workspace file + keep a **baseline snapshot** of the original (works with or without Git, and `run_command` tests immediately see the new code). Reject restores the baseline; Accept drops it. Optional **Safe Mode (git worktree)** available when a repo uses Git.
> - **Git availability:** Projects do **not** always have Git — baseline snapshots are the universal default.
> - **Cloud + Local models:** **Gemini**, **DeepSeek**, plus local **Ollama / `llama.cpp`**.
> - **Repo scale:** Small to medium (<500 files), with a **compact repo map** included in Phase 12 to cut `list_files` churn on small local models.

---

## Changes in This Revision (new)
- Added explicit handling and performance caps for files modified by `run_command` (pre/post metadata+hash snapshot).
- Defined rules for deleted, renamed/moved, new, binary, and large files (`256 KB` / `5,000 lines` hunk cap).
- Specified content+context hunk matching, live hunk recomputation, conflict detection, and 3 per-hunk regression tests.
- Specified baseline storage layout, retention/cleanup (`14 days` / `200 MB`), VS Code restart recovery, and tool/prompt exclusions.
- Added Permission Modes table (`Ask`, `Auto`, `Full`, `Locked`) and `WorkspaceGuard` / sensitive-path guarantees on restores.
- Made compaction ratios, repo map budget, and `plan_state` budget tunable in config, with a measurement task on `qwen2.5-coder:3b` and `7b`.
- Added byte-identical cache-prefix and deterministic rules/skills ordering tests.
- Replaced implementation order with the 6-step sequence and per-step "Done when" checks, plus assumptions and pre-Step-2 questions.

---

## 1. Git-Like Accept / Reject with Baseline Snapshots & Per-Hunk Review

### 1.1 Universal Baseline Engine (No Git Required)
- Before `write_file` or `edit_file` modifies a file during a chat turn (`message_id`), capture a **baseline snapshot** in `.butter/baselines/<session_id>/`:
  - Stores `before_text` (or `existed=false` for newly created files), `before_hash`, `message_id`, and `created_at`.
  - Multiple edits to the same file within one chat keep the original pre-chat baseline (and record per-message checkpoints so **revert to message** works like Kilo's per-step snapshots).
- **Edits while pending:** Before rejecting/restoring a file, check its current SHA-256 against the last AI-written hash; if the user edited the file manually in the meantime, warn and ask before overwriting user edits.
- **Optional Safe Mode (Git Worktree):** When `git` is present and the user enables **Safe Staging** in Settings, run edits & `run_command` inside an isolated `.butter/worktree/<session_id>` and merge back on Accept (or delete the worktree on Reject).

### 1.2 Changes Made by `run_command` (new)
- **Chosen approach — Option (a): Cheap pre/post workspace snapshot around `run_command`:**
  - *Trade-off:* Option (b) ("not reviewable" notice) leaves formatters (`ruff format`, `black`), code generators, or `npm run build` changes unreviewable and un-revertable. Option (a) lets the Pending Changes Bar track command-modified files uniformly alongside `write_file`/`edit_file`.
  - Before `run_command` executes, scan non-ignored workspace files (honouring `.gitignore`, `.butter/`, `node_modules/`, `.venv/`, `venv/`, `dist/`, `build/`, `__pycache__/`) recording `(rel_path, size, mtime_ns)`.
  - After `run_command` finishes, re-scan; only files whose `(size, mtime_ns)` changed or that are newly created/missing are hashed (`sha256`) and added to the session's baseline manifest (copying pre-command content for modified/deleted files if not already baselined).
  - **Performance limits & Git fast-path (updated):** `max_snapshot_files = 5000` and `max_snapshot_ms = 1500` are configurable settings under `[baselines]` in `config.toml`. In a Git repo, use `git ls-files --cached --others --exclude-standard` for speed; compare `(size, mtime_ns)` first and hash only files that changed. If either cap is hit, skip tracking and emit: `"Large repo (>5,000 files or >1.5s scan): command-side file changes were not tracked for review."`

### 1.3 Deleted, Renamed, Binary, and Large Files (new)
- **Deleted file:** Shown in Pending Changes Bar as `deleted` (red). **Reject** restores the file from its baseline snapshot (recreating parent directories inside `WorkspaceGuard`). **Accept** drops the baseline.
- **Renamed / moved file:** Detected when a file disappears and a new file with identical `sha256` (or >=85% similarity for small text files) appears in the same turn/command; shown as a single `renamed: old -> new` entry rather than separate delete + create. **Reject** restores `old` and deletes `new`.
- **New file (`existed=false`):** Shown as `new` (green). **Reject** deletes the file and prunes any **empty directories** created by the AI during that session (never deleting pre-existing non-empty directories).
- **Binary or very large file (`> 256 KB` or `> 5,000 lines`, or NUL byte in first 1 KB):** Shown as `changed (<size>)` with **no inline hunks** and no `vscode.diff` text preview. **Accept / Reject** works at the **whole-file level** only.

### 1.4 VS Code Pending Changes Bar & Per-Hunk Editor Review (updated)
- **Pending Changes Bar (above the composer input):**
  - Summary header: `N file(s) changed (+A -R)` with **Accept All** and **Reject All** buttons.
  - Per-file rows grouped/tagged by message: `<path> +A -R [Diff] [Accept] [Reject]`.
  - **Accept** drops the baseline for that file/message/chat; **Reject** restores the baseline (or deletes newly created files).
- **Inline Per-Hunk Review + Side-by-Side Diff:**
  - Show **both** red removed lines (`-`) and green added lines (`+`) together (never hiding deleted lines).
  - Add VS Code `TextEditorDecorationType` + **CodeLens** (`Accept Hunk` / `Reject Hunk`) directly in the editor, plus `vscode.diff` for side-by-side comparison.
- **Per-Hunk Accept / Reject Correctness (new):**
  - Hunks are **not** keyed by line numbers alone. Each hunk stores `(hunk_id, old_lines, new_lines, context_before[3], context_after[3])` computed from `difflib.SequenceMatcher` between baseline and current file.
  - Accepting a hunk updates the **baseline** in-place by applying that hunk's `new_lines` into the baseline text; Rejecting a hunk replaces `new_lines` with `old_lines` in the **working file**.
  - After every single hunk Accept or Reject, remaining hunks are **recomputed** from `(updated_baseline, current_file)` so line shifts never corrupt subsequent hunks.
  - If a hunk can no longer be matched (e.g., the user manually edited inside or adjacent to that hunk), mark it `conflicted`, disable one-click hunk Reject, and prompt the user to resolve via `vscode.diff` or whole-file Accept/Reject.
  - **Required hunk tests:**
    1. Reject the 1st of 3 hunks -> verify hunks 2 and 3 shift lines cleanly and remain valid.
    2. Accept the middle (2nd) of 3 hunks -> verify baseline updates and hunks 1 and 3 remain accurate.
    3. Reject the last hunk after the user edits a nearby line -> verify context matching either applies cleanly or flags a conflict without corrupting the user's edit.

### 1.5 Baseline Storage, Persistence & Cleanup (updated)
- **Unified store & `/undo` alias:** Use one `.butter/baselines/` store shared by VS Code and the CLI. Make CLI `/undo` an alias for "reject the last message's changes" so both tools behave identically. Keep reading legacy `BackupStore` entries (`.butter/backups/`) during a short transition window so existing backups still work.
- **Location & naming:** `<workspace>/.butter/baselines/<session_id>/manifest.json` + `<sha256_or_slug>.orig` (per-message checkpoints stored as `msg_<message_id>.json`).
- **Per-file baseline cap:** `max_baseline_file_mb = 5` (configurable under `[baselines]`). Files larger than this cap are not copied into `.butter/baselines/`; they show in the Pending Changes Bar as `changed (<size>, no baseline)` with no hunks.
- **Restart recovery:** Pending baselines are persisted on disk after every file change. If VS Code closes or restarts, `GET /baselines` reloads all pending files into the Pending Changes Bar on reconnect.
- **Cleanup triggers:**
  - **Accept All / Reject All** on a session: marks baselines resolved / deletes that session's baseline folder.
  - **Chat deleted:** deletes that session's baseline folder.
  - **Automatic GC (resolved only):** On startup, prune **resolved** baseline folders older than `max_age_days = 14` or oldest-first if total `.butter/baselines/` exceeds `max_disk_mb = 200` (configurable under `[baselines]`). **Never delete a baseline that is still `pending`**, whatever its age; if the `200 MB` cap is reached while changes are still pending, warn the user and delete nothing.
- **Strict exclusions:** `.butter/baselines/` is excluded from `@` file autocomplete, `list_files`, `search_files`, `repo_map`, and any prompt text sent to a model.

### 1.6 Permission Modes Table (new)

| Mode | When file is written | Prompt before write? | Pending Changes Bar shown? |
|---|---|---|---|
| **Ask** | After user clicks Allow (`y`) | **Yes** (before write) | **Yes** (second-step review / Undo) |
| **Auto** | Immediately when tool runs | No | **Yes** |
| **Full** | Immediately when tool runs | No | **Yes** |
| **Locked** | **Blocked** (never written) | N/A (always denied) | No |

- **Security invariant:** `WorkspaceGuard` and `is_sensitive_path` are enforced on **every** write path — including `write_file`, `edit_file`, `run_command` snapshot restores, and baseline **Reject** restores.

---

## 2. Dynamic Context Profiles, Prompt-Cache Ordering & Repo Map

### 2.1 Model Profiles & Tunable Settings (updated)
Replace `win <= 8192` heuristics with a `ModelProfile` registry configurable in `~/.butter/config.toml` under `[models."<provider>:<model>"]` and `[context]`:
- `provider`, `model`
- `effective_window_tokens`: for **Ollama**, read the actual `num_ctx` Butter sends (not the model's theoretical max); for **DeepSeek** / **Gemini**, use their real configured/API limits.
- `compact_at_ratio`: configurable setting (starting defaults: `0.65` for local Ollama/`llama.cpp`, `0.85` for DeepSeek/Gemini cloud).
- `repo_map_budget_tokens`: configurable setting (starting default: `400` for small local windows, up to `1024` for large windows).
- `plan_state_budget_tokens`: configurable setting (starting default: `200` for small local models, `800` for large cloud models).
- `supports_prompt_cache`: `True` for DeepSeek (disk cache) & Gemini, `False` for local.
- `tool_reliability`: `"high" | "medium" | "low"`.
- **Measurement task (new):** Run a scripted evaluation on real `ollama:qwen2.5-coder:3b` and `ollama:qwen2.5-coder:7b` at `50%`, `65%`, `75%`, and `85%` context fill (and repo map budgets `400` vs `800` vs `1024`), recording tool-call accuracy and instruction adherence to replace starting guesses with measured defaults in `docs/progress.md`.

### 2.2 Cache-Friendly Prompt Ordering & Tests (updated)
Order prompt sections from **most static** to **most variable** so DeepSeek's prefix disk cache hits across steps and turns:
1. System prompt (static)
2. Tool schemas (static)
3. Workspace rules (semi-static, sorted deterministically by `(priority, name)`)
4. Context-adaptive skills (semi-static, sorted deterministically by `name`)
5. Repo map + `<runtime>` preflight (cached per session/turn)
6. `<plan_state>` (changes per step — **placed near the end**, never at the top!)
7. Attached `@files` & user message / step instruction (variable)

- **Required cache-order tests (new):**
  1. Build prompts for Step 1 and Step 2 of the same Plan run and assert the static prefix (`system + tools + rules + skills + repo_map + runtime`) is **byte-identical**, and only `plan_state`, attached files, and the step/user message differ.
  2. Assert that rules and skills maintain identical ordering across repeated prompt builds even if filesystem iteration order varies.

### 2.3 Compact Repo Map + `<runtime>` Preflight + Scaled `<plan_state>`
- **Compact Repo Map:** Lightweight symbol/signature index (`file.py: def add, def divide`), re-ranked by files mentioned in the prompt/chat, capped at `repo_map_budget_tokens`.
- **Workspace `<runtime>` Preflight (~40 tokens, cached per session):** Probes `python` vs `python3`, `pytest` vs `unittest`, `node`/`npm`/`npx`/`tsx`, and `git` once so `run_command` never guesses missing binaries.
- **Scaled `<plan_state>`:** Bounded by `plan_state_budget_tokens` (`files_created`, `files_edited`, `last_command -> exit_code + 1-line error`).

---

## 3. Fix `Context Breakdown` Popover (`0 tok` Bug)

- Define shared zone-name constants in `src/butter/agent/budget.py` (`ZONE_SYSTEM`, `ZONE_RULES`, `ZONE_SKILLS`, `ZONE_TOOLS`, `ZONE_FILES`, `ZONE_HISTORY`) and import them in `src/butter/serve.py` (`emit_context_budget`) so names can never drift again.
- Expose `tools` alongside `system`, `rules`, `skills`, `files`, and `history` in the `context_budget` SSE payload and render all 6 in the VS Code `Context Breakdown` popover.
- **Regression test:** Verify `emit_context_budget()` reports non-zero `system`, `tools`, and `history` whenever the agent has a system prompt, tools, and messages.

---

## 4. Implementation Order & Done-When Checks (updated)

1. **Step 1 — Shared zone constants + Context Breakdown `"0 tok"` fix + regression test**
   - *Done when:* `budget.py` and `serve.py` share zone constants, VS Code `Context Breakdown` shows non-zero live counts for System, Tools, Rules, Skills, Files, History, and the regression test fails if any non-empty zone reports `0`.
2. **Step 2 — Baseline snapshots + Pending Changes Bar (file / message / chat level)**
   - *Done when:* Edits from `write_file`, `edit_file`, and `run_command` create persistent `.butter/baselines/<session_id>/` snapshots (with `MAX_SNAPSHOT_FILES`/`MAX_SNAPSHOT_MS` guard, deleted/renamed/binary/large-file handling, and `14d`/`200MB` GC); Pending Changes Bar survives VS Code restart; Accept/Reject works per file, per message, and per chat while respecting `Ask / Auto / Full / Locked` and `WorkspaceGuard`.
3. **Step 3 — Per-hunk inline diff with CodeLens Accept / Reject**
   - *Done when:* Opening a pending file shows red/green hunk decorations and CodeLens `Accept Hunk` / `Reject Hunk` actions; remaining hunks recompute cleanly; manual-edit conflicts are flagged; all 3 hunk tests pass.
4. **Step 4 — `ModelProfile` + cache-friendly prompt ordering + runtime preflight**
   - *Done when:* `ModelProfile` reads Ollama's actual `num_ctx` and tunable `compact_at_ratio` from config; `<runtime>` preflight is cached; both cache-prefix byte-identical and deterministic rules/skills order tests pass.
5. **Step 5 — Repo map + scaled `plan_state` + 3B/7B measurement**
   - *Done when:* Compact repo map and scaled `<plan_state>` are injected in cache-safe order, and real `qwen2.5-coder:3b`/`7b` measurements are recorded to tune defaults.
6. **Step 6 — Optional Git worktree Safe Mode**
   - *Done when:* Enabling Safe Staging in Settings (when Git is present) runs edits and `run_command` inside `.butter/worktree/<session_id>` and merges/discards cleanly.

---

## 5. Assumptions & Pre-Step-2 Questions (new)

### Assumptions About Current Butter Code
- `BackupStore` (`src/butter/tools/backups.py`) already tracks per-task pre-write backups for `write_file` and `edit_file`, which we can either extend or pair with `.butter/baselines/<session_id>/` rather than duplicating file-copy logic.
- `ServeState` (`src/butter/serve.py`) already tracks `_turn_changed_files` and emits `file_changed` and `auto_review_needed`, so Pending Changes Bar events (`baselines_updated`) fit into the existing SSE stream.
- `compute_context_budget()` (`src/butter/agent/budget.py`) already computes `System prompt`, `Rules`, `Skills`, `Tool schemas`, and `Conversation` zones accurately; only `serve.py`'s zone-name lookup is mismatched.
- `chatView.ts` runs inside a VS Code Webview, while inline editor decorations and CodeLens (`Accept Hunk` / `Reject Hunk`) live in the VS Code extension host (`vscode-extension/src/`) communicating with `butter serve` via `ButterServeClient`.

### Pre-Step-2 Decisions (Confirmed)
1. **Unified `.butter/baselines/` store + `/undo` alias:** Confirmed — CLI `/undo` maps to rejecting the last message's changes, with legacy `BackupStore` read fallback during transition.
2. **`run_command` snapshot limits:** Confirmed — `max_snapshot_files = 5000` and `max_snapshot_ms = 1500` as config settings, `(size, mtime_ns)` pre-filter, Git `ls-files` fast-path when in a Git repo.
3. **Retention & per-file cap:** Confirmed — `14 days` / `200 MB` GC only prunes **resolved** baselines (never pending ones; warn if cap hit while pending), plus `max_baseline_file_mb = 5` per-file cap.
