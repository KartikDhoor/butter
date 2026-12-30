# Butter — Part 10: Orchestration, Context-Adaptive Skills, Per-Workspace Rules & `@` File Context

> **Status:** Approved Plan (Phase 10 — Plan Only, aligned to `D:\butter` codebase)  
> **Scope:** Custom multi-model orchestration modes (presets + user-editable), context-adaptive skills (`compact` vs `full` tiers + auto-trim), per-workspace rules UI, `@` file autocomplete in VS Code, detailed multi-call execution + final review reports, and **10F Chat UI & Agent Transparency** *(new)*.

### Changes in this revision *(new)*
- **Added Block 10F (`Chat UI & Agent Transparency`):** full specification for Plan card, grouped Activity timeline, inline Diff view with Accept/Reject, Command view with live output, Stage/Model status bar, Final report card, Context meter, Composer upgrades, Small-model tool-call pre-validation & recovery hints, Run history/resume, and VS Code theme/a11y polish.
- **Updated Blocks 10A–10E (`(updated)`):** aligned their UI touchpoints (Rules budget feed into Context meter, `@` chips in Composer, Mode dropdown cloud badge, Skills in Context meter, and 10E Report card rendering).
- **Added Event Stream Spec & Recovery:** full SSE event table (`plan_created`, `step_started`, `tool_call_started`, `tool_call_finished`, `file_changed`, `command_output`, `step_finished`, `review_started`, `report_ready`, `context_budget`, `error`) and reconnect/state-hydration flow.
- **Added 10F Implementation Order, Deterministic Replay Tests, Safety Mapping, and Codebase Assumptions.**

---

## 0. Alignment with Existing `src/butter/` Codebase

Phase 10 **builds on** existing Phase 7–9 modules rather than duplicating them:

| Existing Module | What Already Exists | What Phase 10 Adds |
| :--- | :--- | :--- |
| `src/butter/rules/loader.py` | `RulesLoader`, `format_rules_report`, token-budget trimming | Per-workspace CRUD/toggle (`<workspace>/.butter/rules/*.md`, `rules.md`), `butter serve` `/rules` endpoints, VS Code Rules drawer, CLI `/rules add\|edit\|on\|off\|rm` |
| `src/butter/agent/budget.py` | `TokenEstimator`, `ContextBudgetZone`, `ContextBudgetReport`, `compute_context_budget()` | Reuse `TokenEstimator` & budget zones for rules, `@` attachments, skills, and planner steps |
| `src/butter/permissions/guard.py` | `WorkspaceGuard`, `is_sensitive_path()` | Reused directly by `GET /files` and attachment validation |
| `src/butter/roles.py` | `RoleEndpoint`, `RoleSettings`, `save_role_settings()` | Extend with `CustomMode` (presets + user-editable `modes.toml`) |
| `src/butter/planner/` | `schema.py`, `executor.py`, `review.py`, `report.py`, `consent.py`, `outbound.py`, `router.py`, `provider.py` | Wire `CustomMode` + `butter serve` + VS Code into the existing planner/executor/reviewer/report pipeline instead of reinventing a new orchestrator |
| `src/butter/skills/` *(new)* | *(does not exist yet)* | New package for `.butter/skills/<name>/SKILL.md` with `compact` / `full` tiers & cache |
| `src/butter/tools/validator.py`, `repair.py`, `health/ladder.py` *(new)* | `validate_arguments()`, `repair_tool_arguments()`, `RepairLadder`, `LoopBreaker` | Extend pre-execution path/type validation (file vs directory, workspace confinement) and emit readable recovery steps to the 10F timeline |
| `src/butter/ui/events.py`, `serve.py` *(updated)* | `EventBus`, `serialize_event()` (`provider_started`, `tool_requested`, `tool_finished`, `plan_updated`, etc.) | Extend with 10F structured SSE events (`plan_created`, `step_started`, `tool_call_started`, `tool_call_finished`, `file_changed`, `command_output`, `step_finished`, `review_started`, `report_ready`, `context_budget`, `error`) |

- **Runtime:** Python 3.13, `.venv`, localhost-only `butter serve` with Bearer token auth.
- **Workspace isolation:** `<workspace>/.butter/` is the only place project-specific state is written.

---

## 1. Goals & Acceptance Criteria

### 1.1 Per-Workspace Rules Management (CLI + VS Code)
- Rules live **per workspace only**: `<workspace>/.butter/rules/*.md` (one rule per file) and `<workspace>/.butter/rules.md`.
- VS Code Rules drawer: view, create, edit, enable/disable, delete.
- CLI `/rules`: list, add, edit, on/off, rm, show.
- Injected rules are trimmed and prioritised using `RulesLoader` + `TokenEstimator` to fit the active model's context budget.
- **Accepted when:** a rule in project A is never visible or injected in project B; disabling a rule removes it from the next prompt; dropped rules are reported.

### 1.2 `@` File Picker in VS Code Chat
- Typing `@` opens an upward popup of workspace files, honouring `.gitignore`, `.butter/`, `node_modules/`, `.venv/`, build folders, and `is_sensitive_path()` (`.env`, keys, credentials).
- Fuzzy and substring ranking (`@calc` -> `calculator.py`, `test_calculator.py`).
- Selecting inserts `@relative/path` and attaches the file content to the prompt sent to `butter serve`.
- **Accepted when:** blocked files never appear and cannot be attached even by hand; large files truncate with a clear notice; works keyboard-only.

### 1.3 Custom Orchestration Modes (Planner -> Worker -> Reviewer)
- Users create and save **custom modes** pairing any provider/model with **Planner**, **Worker**, and **Reviewer**:
  - **Preset A (Local Duo):** `ollama:qwen2.5-coder:7b` writes a detailed per-file plan -> `ollama:qwen2.5-coder:3b` executes file-by-file writes/edits -> `7b` reviews.
  - **Preset B (Hybrid Cloud Plan):** `deepseek:deepseek-chat` (or `deepseek-reasoner`) plans -> `gemini:gemini-2.5-flash` or `ollama:qwen2.5-coder:3b` executes -> Reviewer verifies.
- Saved modes appear in the Mode dropdown in VS Code and the CLI TUI.
- **Accepted when:** a saved mode survives restart, runs all three stages through `src/butter/planner/` with the configured models, and obeys `Ask / Auto / Full / Locked`.

### 1.4 Context-Adaptive Skills
- Skills live in `<workspace>/.butter/skills/<name>/SKILL.md` (with optional `~/.butter/skills/<name>/SKILL.md` defaults).
- Each skill renders in tiers: **compact** (<= 400 tokens) for small-context models (`3b` / `4k–8k` `num_ctx`) and **full** (1,500+ tokens) for large-context models (`7b+`, DeepSeek, Gemini).
- Butter picks the tier from the active role model's `context_window_tokens` and trims/caches skills that lack a compact section.
- **Accepted when:** the same skill gives a compact prompt on a 3B/4k model and a full prompt on a large model, and a skill with no compact section still fits.

### 1.5 Detailed Plan, Multi-Call Execution & Thorough Final Review
- Replace brief 1-line steps in `butter serve` with `src/butter/planner/schema.py` structured per-file steps (target file, signatures, edge cases, verify command).
- Execute each step in its own focused worker call via `src/butter/planner/executor.py`.
- Run `src/butter/planner/review.py` + `report.py` after all steps finish: per-file diff review, test results, deviations, and open issues.
- **Accepted when:** a multi-file task produces a structured report with every planned step, real per-file diff summaries, test pass/fail counts, and open issues.

---

## 2. Implementation Blocks

| Block | Sessions | Focus | Key Files |
| :--- | :--- | :--- | :--- |
| **10A** | 10.1–10.2 | Per-Workspace Rules UI & Endpoints | `src/butter/rules/loader.py`, `src/butter/serve.py`, `src/butter/cli.py`, `vscode-extension/src/chatView.ts` |
| **10B** | 10.3–10.4 | `@` Workspace File Picker | `src/butter/serve.py`, `src/butter/permissions/guard.py`, `vscode-extension/src/serveClient.ts`, `vscode-extension/src/chatView.ts` |
| **10C** | 10.5–10.7 | Custom Orchestration Modes | `src/butter/roles.py`, `src/butter/planner/`, `src/butter/cli.py`, `src/butter/serve.py`, `vscode-extension/src/chatView.ts` |
| **10D** | 10.8–10.9 | Context-Adaptive Skills | `src/butter/skills/` *(new)*, `src/butter/agent/budget.py`, `src/butter/agent/prompts.py`, `src/butter/cli.py` |
| **10E** | 10.10–10.11 | Detailed Multi-Call Review & Report | `src/butter/planner/review.py`, `src/butter/planner/report.py`, `src/butter/serve.py`, `vscode-extension/src/chatView.ts` |
| **10F** *(new)* | 10.12–10.16 | Chat UI & Agent Transparency (VS Code) | `src/butter/serve.py`, `src/butter/tools/validator.py`, `src/butter/tools/repair.py`, `vscode-extension/src/chatView.ts`, `serveClient.ts`, `extension.ts` |

**Order & dependencies:** `10A -> 10B -> 10C -> 10D -> 10E` (with **10F** quick-win sessions `10.12`–`10.13` shippable immediately in parallel or right after 10B; see Section 2.1 for 10F's internal order).

---

### Block 10A — Per-Workspace Rules UI & Endpoints (Sessions 10.1–10.2)

- **10.1 Backend (`src/butter/rules/loader.py`, `src/butter/serve.py`):**
  - Extend `RulesLoader` for per-workspace-only CRUD (`<workspace>/.butter/rules/*.md` and `<workspace>/.butter/rules.md`) with front matter (`name`, `enabled`, `priority` 0–100).
  - Validate names (`[a-z0-9][a-z0-9-_]{0,63}`), size <= 20 KB, reject path escapes/symlinks via `WorkspaceGuard`.
  - Endpoints in `butter serve`: `GET /rules`, `GET /rules/{name}`, `POST /rules`, `PUT /rules/{name}`, `PATCH /rules/{name}`, `DELETE /rules/{name}`.
  - Budget rules to <= 10% of the active model's context window (capped at 1,500 tokens via `TokenEstimator`), returning `rules_applied` and `rules_dropped`.
- **10.2 UI (`vscode-extension/src/chatView.ts`, `src/butter/cli.py`):**
  - VS Code **Rules** drawer: list rules with enable/disable toggle, priority, token count, New/Edit/Delete buttons, and footer (`Applied: N of M rules (X tokens)`).
  - *(updated)* Emit `context_budget` updates whenever rules change so the **10F Context meter** reflects active/dropped rules live.
  - CLI `/rules [list|add|edit|on|off|rm|show]`.

---

### Block 10B — `@` Workspace File Picker (Sessions 10.3–10.4)

- **10.3 Backend (`src/butter/serve.py`):**
  - `GET /files?q=<text>&limit=<n>` (default 50, max 200), cached in memory and refreshed on file changes.
  - Honours `.gitignore`, skips `.git/`, `.butter/`, `node_modules/`, `.venv/`, `dist/`, `build/`, `__pycache__/`, and filters out all files blocked by `is_sensitive_path()`.
  - Ranks exact filename -> prefix -> substring -> path match -> fuzzy subsequence.
  - `POST /task` accepts `attachments: [{path}]`, re-validates every path with `WorkspaceGuard` + `is_sensitive_path()`, and injects `<file path="..." lines="...">...</file>` within a 25% attachment budget (head/tail truncation with notice if oversized).
- **10.4 VS Code `@` Popup (`vscode-extension/src/chatView.ts`, `serveClient.ts`):**
  - Typing `@` opens an upward popup (120 ms debounce, max 8 rows, keyboard `↑/↓/Enter/Tab/Esc`).
  - Selecting inserts `@relative/path ` and adds a removable attachment chip above the input.
  - *(updated)* Chips live inside the **10F Composer** row, update the **Context meter**'s attached-files share, and show a truncation warning badge if head/tail trimming was applied.

---

### Block 10C — Custom Orchestration Modes (Sessions 10.5–10.7)

- **10.5 `CustomMode` Model & Persistence (`src/butter/roles.py`):**
  - Add `CustomMode(id, label, planner: RoleEndpoint, worker: RoleEndpoint, reviewer: RoleEndpoint, max_worker_retries=2, max_steps=20, preset=False)` stored in TOML (global + `<workspace>/.butter/modes.toml`, workspace overriding global).
  - Ship read-only presets (`local-duo`, `hybrid-cloud-plan`) with **Duplicate** to customize.
  - Endpoints: `GET /modes`, `POST /modes`, `PUT /modes/{id}`, `DELETE /modes/{id}`, `POST /modes/{id}/validate`.
- **10.6 Structured Planner & Stage Switching (`src/butter/planner/`, `src/butter/cli.py`, `src/butter/serve.py`):**
  - Wire `butter serve` and CLI TUI into `src/butter/planner/` (`schema.py`, `executor.py`, `consent.py`, `outbound.py`) instead of the ad-hoc `_serve_run_task_inner` loop.
  - Enforce 1 file/command per step, dependency order, per-step verification + retries, stage model switching (with Ollama `keep_alive` memory awareness), cancel & resume under `.butter/runs/<run-id>/`.
- **10.7 Mode Dropdown, Editor & Cloud Consent (`chatView.ts`, `cli.py`):**
  - VS Code Mode dropdown shows built-in modes, presets, and custom modes (with `cloud` badge when any role is cloud) + `Manage modes...` editor.
  - *(updated)* Stage transitions emit `step_started` / `review_started` with the active role + model so the **10F Stage & Model indicator** replaces generic `Thinking...`.
  - Reuse `src/butter/planner/consent.py` + `outbound.py` for first-use cloud consent per workspace/provider.

---

### Block 10D — Context-Adaptive Skills (Sessions 10.8–10.9)

- **10.8 Skill Loader (`src/butter/skills/`):**
  - Load `<workspace>/.butter/skills/<name>/SKILL.md` (overriding `~/.butter/skills/<name>/SKILL.md`).
  - Parse front matter (`name`, `description`, `triggers`) and `## compact` / `## full` sections. Read-only data (no code execution). Limit to 3 active skills per call.
- **10.9 Tier Selection & Caching (`src/butter/skills/`, `src/butter/agent/prompts.py`):**
  - <= 8k `num_ctx` -> `compact` (<= 400 tokens); 8k–32k -> `compact` + 1 `full` (<= 800 tokens); >= 32k -> `full` (1,500+ tokens), within a 15% skills budget.
  - When a skill lacks `## compact`, distill headings/bullets/recipes first (or optionally cache `SKILL.compact.cache.md` via the larger planner model, keyed by source hash).
  - Add `/skills show` in CLI and *(updated)* feed active skills + tier (`compact`/`full`) + token count into the **10F Context meter** hover breakdown.

---

### Block 10E — Detailed Multi-Call Review & Report (Sessions 10.10–10.11)

- **10.10 Multi-Call Reviewer (`src/butter/planner/review.py`):**
  - Run per-file review calls (step plan + real diff + verify output), a test-results review call, and a final synthesis call so smaller reviewer models aren't overloaded.
  - Reviewer cannot claim tests passed without real command output. Optional 1 automatic fix round if blocking issues are found.
- **10.11 Final Report & UI (`src/butter/planner/report.py`, `serve.py`, `chatView.ts`):**
  - Structured report: Summary, Plan vs Result table, Per-File Changes (+/− & diff link), Tests (passed/failed/skipped + failure excerpts), Deviations, Open Issues, Run Details, Next Steps.
  - Saved to `<workspace>/.butter/runs/<run-id>/report.md` with **Copy report** in VS Code and `/report` + `--report` in CLI.
  - *(updated)* Emits `report_ready` to render the **10F Final report card** with collapsible sections, **Open diff in editor** links, **Copy**, and **Save report**.
  - Apply the same structured synthesis to **Plan & Research** mode so smaller models produce complete, well-explained answers.

---

### Block 10F — Chat UI & Agent Transparency (Sessions 10.12–10.16) *(new)*

#### a. Plan Card
- **What the user sees:** When a plan exists, an inline **Plan** card appears below the user prompt showing a live checklist (`pending` / `running` / `done` / `failed`). Each step displays its target file and `verify` command, and can be expanded to show signatures/changes/notes.
- **Server data/events:** `plan_created` (goal, steps with `id`, `file`, `action`, `verify`), `step_started` (`step_id`), `step_finished` (`step_id`, `status`, `summary`, `duration_ms`).
- **Webview changes (`chatView.ts`):** Replace the flat `#planBox` text lines with expandable `<details class="plan-step-card">` rows, status icons, and file/command badges.
- **Edge cases:** Plan with 0 steps (falls back to single-step timeline); plan edited/rejected in `Ask` mode; mid-plan cancel marks remaining steps `cancelled`.
- **Tests & Done-when:** Replay test updates step 1 -> `running` -> `done` and expands step details; **done when** every planned step updates live with file + verify command visible.

#### b. Activity Timeline (Grouped Tool Calls)
- **What the user sees:** Tool calls are grouped inside their parent step (or a `Chat` turn group). Each row shows a human-readable title (e.g. `Read src/calculator.py`, `Write test_calculator.py`, `Run pytest -q`), duration (`0.4s`), status icon (`running` / `ok` / `failed` / `repaired`), and expandable **Arguments** & **Output**. Long output (> 30 lines or 2 KB) truncates with a **Show more** toggle. Failed calls show the reason and what Butter did next (e.g. `"Retrying with read_file"`).
- **Server data/events:** `tool_call_started` (`call_id`, `step_id`, `tool`, `title`, `args_preview`), `tool_call_finished` (`call_id`, `step_id`, `ok`, `duration_ms`, `output_preview`, `truncated`, `error_reason`, `recovery_action`).
- **Webview changes:** Render grouped `.step-group` containers with nested `.tool-row` items and lazy **Show more** expansion (fetching or expanding stored full text without lagging the DOM).
- **Edge cases:** Parallel/rapid tool calls (`call_id` matching), binary/empty output, cancelled mid-tool.
- **Tests & Done-when:** Replay test renders grouped calls under Step 1 & Step 2 with durations and recovery notes; **done when** no flat ungrouped raw tool dumps appear in the main view.

#### c. Inline Diff View
- **What the user sees:** Every `write_file` or `edit_file` renders an inline diff preview (`+14 / -3` counts, unified hunk lines) with an **Open diff in editor** button. In **Ask** mode, each changed file also shows **Accept** / **Reject** (reverts via backup/undo) buttons.
- **Server data/events:** `file_changed` (`call_id`, `step_id`, `path`, `change_type`, `added`, `removed`, `diff_preview`, `backup_id`, `requires_approval`).
- **Webview & extension changes (`chatView.ts`, `extension.ts`):** Color-coded `+`/`-` diff viewer; clicking **Open diff in editor** posts to `extension.ts` to run `vscode.diff` between backup and current file (reusing `resolveBackupDiffPaths` in `butterTerminal.ts`).
- **Edge cases:** Newly created file (all `+`), large file (> 200 diff lines truncated with "Open diff in editor"), path outside workspace rejected by `WorkspaceGuard`.
- **Tests & Done-when:** Replay + extension test opens `vscode.diff` for a changed file and rejects/reverts on **Reject**; **done when** every write/edit shows `+ / -` counts and opens in VS Code's native diff editor.

#### d. Command View (`run_command`)
- **What the user sees:** `run_command` renders a dedicated card showing the command, working folder (`cwd`), live streaming output (collapsible), exit code badge (`exit 0` green / `exit 1` red), **Stop** (while running), and **Re-run** (after completion).
- **Server data/events:** `command_output` (`call_id`, `step_id`, `command`, `cwd`, `chunk`, `stream`), `tool_call_finished` (`exit_code`, `duration_ms`). New `POST /rerun` (or `/command/rerun` with `call_id` / explicit permission check).
- **Webview changes:** Streaming `<pre class="cmd-out">` with auto-scroll toggle, exit badge, Stop/Re-run buttons.
- **Edge cases:** High-volume output capped in UI buffer (e.g. last 500 lines), `Re-run` still obeys `Ask / Locked` permission checks (`Locked` blocks exec!).
- **Tests & Done-when:** Simulated streaming `command_output` chunks append live and show exit code; **done when** Stop kills the running process and Re-run respects current permission mode.

#### e. Stage & Model Indicator
- **What the user sees:** Replaces generic `Thinking...` with a live status bar above the composer: e.g. `Worker · ollama:qwen2.5-coder:3b · Step 3 of 7 · Reading files` (or `Planner · deepseek:deepseek-chat · Designing plan`).
- **Server data/events:** `step_started`, `review_started`, `tool_call_started`, and `provider_started` carrying `stage` (`planner` | `worker` | `reviewer` | `chat`), `model`, `step_index`, `step_total`, `activity`.
- **Webview changes:** Live `#stageBar` element with stage pill, model name, step counter, and current activity verb.
- **Edge cases:** Single-turn `Chat` mode (`Chat · model · Thinking` -> `Reading files`), model switch mid-run.
- **Tests & Done-when:** Replay updates `#stageBar` across Planner -> Worker -> Reviewer transitions; **done when** `Thinking...` is never shown without stage/model/activity context.

#### f. Final Report Card
- **What the user sees:** Renders the 10E report (`Summary`, `Plan vs Result`, `Per-file Changes`, `Tests`, `Open Issues`, `Next Steps`) as collapsible sections with **Copy**, **Save report** (writes/opens `.butter/runs/<run-id>/report.md`), and **Open diff** links.
- **Server data/events:** `report_ready` (`run_id`, `status`, `sections`, `report_path`).
- **Webview changes:** Structured `.report-card` with `<details>` sections and action bar.
- **Edge cases:** Partial/failed run still emits a report showing what succeeded and what failed.
- **Tests & Done-when:** Replay renders all 6 collapsible sections and triggers Save/Copy; **done when** Plan/Research/Custom modes all end with a structured report card.

#### g. Context Meter
- **What the user sees:** A compact meter in the composer (e.g. `3.2k / 8.2k (39%)`) with a hover/click popover breaking down **Rules**, **Skills**, **Attached files**, and **History**, plus a visible warning badge whenever anything was trimmed or dropped.
- **Server data/events:** `context_budget` (`used_tokens`, `window_tokens`, `breakdown: {system, rules, skills, files, history}`, `trimmed: [{section, detail}]`).
- **Webview changes:** `#ctxMeter` pill + `#ctxPopover` tooltip/card in the composer footer.
- **Edge cases:** Switching between a 3B (`4k–8k`) and cloud (`128k`) model immediately updates the denominator and triggers re-budgeting.
- **Tests & Done-when:** Sending a `context_budget` event with `trimmed` items displays the warning badge and breakdown; **done when** users can see why a rule/skill/file was trimmed.

#### h. Composer Upgrades
- **What the user sees:** `@` file attachment chips (from 10B) with remove (`×`) buttons, Mode picker with `cloud` badge when any role is cloud, Permission picker, Model/Preset summary, clear **Stop** button (when running), **Retry** button on the last user/assistant turn (when idle), and keyboard shortcuts (`Enter` send, `Shift+Enter` newline, `Esc` close popups / stop, `Ctrl+/` focus `@` or commands).
- **Server data/events:** `POST /task` with `{prompt, attachments}`, `POST /stop`, `POST /retry` (re-runs last prompt cleanly).
- **Webview changes:** `.composer-chips`, `.mode-badge-cloud`, Retry button on the latest turn.
- **Edge cases:** Retry disabled while a task is running; removing a chip updates `context_budget` estimate.
- **Tests & Done-when:** Keyboard-only attach -> send -> stop -> retry flow passes; **done when** all composer controls fit cleanly without horizontal overflow.

#### i. Tool-Call Reliability for Small Models
- **What the user sees:** Instead of raw `Path confinement escape blocked` or `Path is a file, not a directory` dead-ends, the timeline shows a compact `Repaired` / `Hinted` badge (e.g. `"Corrected: utils.py is a file -> suggested read_file"`), and the model recovers on the next call.
- **Server/Agent changes (`src/butter/tools/validator.py`, `repair.py`, `health/ladder.py`):**
  - Pre-execution argument validator checks: target exists, file vs directory match (`list_files` on a file -> `"<path> is a file; use read_file"`, `read_file` on a directory -> `"<path> is a directory; use list_files"`), and inside-workspace confinement before running the tool.
  - Return a short, actionable corrective message to the model and cap automatic retries (max 2 per step via `LoopBreaker`).
  - Emit `recovery_action` on `tool_call_finished` so the UI explains what Butter did.
- **Edge cases:** Genuine permission denial (`Ask` -> `Deny`) or `Locked` mode must **never** be auto-retried; traversal attempts (`../`, `.env`) return a safe refusal without leaking outside paths.
- **Tests & Done-when:** Unit tests with a fake 3B model making wrong `list_files(file)` and `read_file(dir)` calls recover within 1 retry; **done when** small-model tool errors include recovery guidance and stop looping after the cap.

#### j. History & Past Runs
- **What the user sees:** The History drawer has two tabs/sections: **Chats** (`.butter/sessions/`) and **Runs** (`.butter/runs/<run-id>/`), showing status (`Completed`, `Failed`), timestamp, mode, and buttons to **Open Report** or **Resume from failed step**.
- **Server data/events:** `GET /runs`, `GET /runs/{id}/report`, `POST /runs/{id}/resume`.
- **Webview changes:** Tabs inside `#historyPanel` for Chats and Runs.
- **Edge cases:** Run folder deleted externally; resuming when workspace files changed since failure (re-reads target file before continuing).
- **Tests & Done-when:** Resume test restarts a failed 3-step run at step 2 without re-running step 1; **done when** past reports and failed runs are browsable and resumable.

#### k. Look, Accessibility & Theme Polish
- **What the user sees:** Clean VS Code-native styling using `--vscode-*` theme variables (dark, light, high-contrast), consistent status icons/colours (`pending` muted, `running` accent, `ok` green, `failed` red, `repaired` amber), zero raw JSON blobs in the main view, and full keyboard + screen-reader support (`role="log"`, `aria-live="polite"`, `role="listbox"` for `@` and mode menus, `aria-expanded` on collapsible cards, visible `:focus-visible` outlines).
- **Tests & Done-when:** Automated HTML/ARIA check verifies no raw JSON dumps in default view and all interactive controls have accessible labels/roles.

---

### SSE Event Stream Specification (`butter serve` -> Webview) *(new)*

| Event | Fields | Purpose |
| :--- | :--- | :--- |
| `plan_created` | `run_id`, `goal`, `steps: [{id, file, action, verify, status}]` | Renders initial Plan card |
| `step_started` | `run_id`, `step_id`, `step_index`, `step_total`, `stage`, `model`, `activity` | Marks step `running` + updates Stage/Model bar |
| `tool_call_started` | `call_id`, `step_id`, `tool`, `title`, `args_preview`, `stage`, `model` | Adds running tool row under active step |
| `tool_call_finished` | `call_id`, `step_id`, `ok`, `duration_ms`, `output_preview`, `truncated`, `exit_code?`, `error_reason?`, `recovery_action?` | Updates tool row status, timing, output, recovery |
| `file_changed` | `call_id`, `step_id`, `path`, `change_type`, `added`, `removed`, `diff_preview`, `backup_id`, `requires_approval` | Renders inline Diff card (+ Accept/Reject in Ask mode) |
| `command_output` | `call_id`, `step_id`, `command`, `cwd`, `chunk`, `stream` (`stdout`\|`stderr`) | Streams live lines into Command card |
| `step_finished` | `run_id`, `step_id`, `status` (`done`\|`failed`\|`cancelled`), `duration_ms`, `summary` | Updates Plan card checklist & collapses/marks step |
| `review_started` | `run_id`, `stage` (`reviewer`), `model`, `activity` | Updates Stage/Model bar for 10E review |
| `report_ready` | `run_id`, `status`, `sections`, `report_path` | Renders Final Report card |
| `context_budget` | `used_tokens`, `window_tokens`, `breakdown`, `trimmed` | Updates Composer Context meter |
| `error` | `code`, `message`, `recoverable`, `next_action?` | Shows inline error banner with recovery action |

*Stream Drop & Reconnect Recovery:*
- Every SSE message includes an incrementing `id:` (`seq`).
- `serveClient.ts` reconnects with exponential backoff (`250ms` -> `5s`, sending `Last-Event-ID`).
- `ServeState` buffers the last 200 events per active run and exposes `GET /runs/active` (current plan, step statuses, stage/model, pending permissions, context budget) so if the stream drops or the webview reconnects mid-run, the UI hydrates full current state without losing progress.

---

### Implementation Order for 10F *(new)*

1. **Phase 1 — Immediate High-Impact Wins (no 10C/10E dependency):**
   - **Session 10.12:** `tool_call_started` / `tool_call_finished` readable titles + durations + expandable output + **Show more**, **Stage & Model indicator** (`e`), and **Look/Accessibility** (`k`).
   - **Session 10.13:** **Small-model tool-call pre-validation & recovery hints** (`i`) + **Inline Diff view** (`c`) + **Command view** (`d`). *(Dramatically improves today's Chat/Plan/Auto UX immediately.)*
2. **Phase 2 — Composer & Budget Visibility (pairs with 10A & 10B):**
   - **Session 10.14:** **Context meter** (`g`) + **Composer upgrades** (`h`: chips, Stop, Retry, cloud badge).
3. **Phase 3 — Orchestration & Review UI (depends on 10C & 10E):**
   - **Session 10.15:** **Plan card** (`a`) + step-grouped **Activity timeline** (`b`) + **SSE reconnect/hydration**.
   - **Session 10.16:** **Final report card** (`f`) + **History Runs/Resume** (`j`).

---

### 10F Acceptance Tests (Headless — No GPU or Cloud Required) *(new)*

- **Deterministic SSE Replay Test:** Feed a recorded JSON fixture of `plan_created` -> `step_started` -> `tool_call_started` -> `command_output` -> `file_changed` -> `tool_call_finished` -> `step_finished` -> `review_started` -> `report_ready` -> `context_budget` into the webview message handler and assert the rendered DOM produces the exact Plan checklist, grouped timeline, `+ / -` diff counts, exit code, Stage bar, Context meter warning, and Report sections.
- **Stream Drop & Hydration Test:** Disconnect SSE mid-step, reconnect with `Last-Event-ID` / `GET /runs/active`, and verify no duplicate rows and all active step/permission states restore cleanly.
- **Small-Model Tool Validation Test:** Mock provider returning `list_files(path="calculator.py")` and `read_file(path=".")`; assert pre-validator returns corrective hints, caps retries at 2, and emits `recovery_action` to the timeline.
- **Permission & Guard Enforcement Test:** Verify **Re-run** in `Locked` mode is blocked, **Reject** on a `file_changed` diff restores backup only inside `WorkspaceGuard`, and raw JSON is never shown in the default timeline.

---

### Safety Rules Mapping for 10F *(new)*

- **Per-workspace isolation:** Rules drawer (10A), `@` files (10B), and Run history/reports (`.butter/runs/`) only read/write inside `<workspace>/.butter/`.
- **Sensitive-file blocking:** `file_changed`, `@` chips, `Open diff in editor`, and `GET /runs` never expose `.env`, keys, or files matching `is_sensitive_path()`.
- **Permission modes (`Ask / Auto / Full / Locked`):** Inline **Accept / Reject** per file works in `Ask`; `Auto` runs and presents `Auto Review` (`Keep / Undo`); `Locked` disables `Accept`, `Re-run`, and write/exec actions in the UI.
- **WorkspaceGuard:** `Open diff in editor`, `Save report`, and `Re-run` re-validate paths server-side via `WorkspaceGuard` before touching disk.
- **Cloud consent:** Any Mode with a cloud role shows the `cloud` badge in the Composer and enforces first-use consent (`src/butter/planner/consent.py`) + outbound guard (`outbound.py`) before any cloud call.

---

## 3. Assumptions & Open Questions *(updated)*

### Codebase Assumptions Made
1. **EventBus & `butter serve` SSE:** Assumes `ServeState` (`src/butter/serve.py`) can attach an incrementing `seq` id and small ring buffer (last 200 events) to SSE frames without breaking existing `tests/test_block_c_serve.py`.
2. **Inline Diff Backups:** Assumes `BackupStore` (`src/butter/tools/backups.py`) already snapshots pre-edit file contents so `file_changed` can compute `+ / -` diffs and support **Open diff in editor** + **Reject** without requiring `git`.
3. **Pre-execution Tool Validation:** Assumes `ToolExecutor` (`src/butter/tools/executor.py`) can run an enhanced path/type check (reusing `validator.py` & `repair.py`) before executing `list_files` / `read_file` / `write_file` / `edit_file`.

### Open Questions Before Starting Block 10A
1. When a worker step fails after retries, should the default be `stop` or `continue` with independent steps? (Proposed: `stop` in `Ask` mode.)
2. Should auto-generated `SKILL.compact.cache.md` files be created automatically or only after confirming?
3. How long should `.butter/runs/<run-id>/` be kept (e.g. last 20 runs or 14 days)?
4. *(new)* For **10F**, should we implement **Phase 1 (Sessions 10.12–10.13)** right after 10A/10B so you get the upgraded tool cards, inline diffs, command view, and stage indicator right away, or wait until 10C–10E are done?
