# Butter — Part 9: Optional Phase 9 (Optional API Keys, OpenCode-Style TUI, VS Code Sidebar & Per-Role Models)

**Status:** Optional future phase (drafted from user requirements; does not block `v1.1.0`).
**Core Principle (Offline-First, Zero Login):** Butter is an open-source, offline-first coding assistant. Anyone can install and run it locally (Ollama / `llama.cpp`) with **no account, no login, and no API key**. API keys are only needed if the user *chooses* to connect an optional cloud model/planner (e.g., DeepSeek, Gemini, OpenAI) or keyed web search (Tavily/Exa) — and then only by pasting their own key once.
**Feasibility:** All items fit directly on top of Butter's existing event bus (`src/butter/ui/events.py`), optional `keyring` support (`src/butter/providers/keys.py`), TUI (`src/butter/ui/tui.py`), VS Code extension (`vscode-extension/`), and Phase 8 planner/config (`src/butter/planner/`, `src/butter/config.py`).

---

## Live-Testing Error & UX Fix List (from `D:\ggggggg` runs)

1. **Ollama not running at startup** (`Cannot reach Ollama at http://localhost:11434`) -> auto-start `ollama serve` if installed, else fall back to managed `llama-server` (**9.3**).
2. **Startup cloud API key prompt missing** (only `/provider` in chat prompts right now; `butter --provider ...` errors if key is missing) -> unified key store + `/connect` + startup prompt (**9.1–9.3**).
3. **Thinking / Tool / File-Write panels cannot collapse or expand** -> OpenCode-style full-screen TUI with collapsible Thinking, Tool, and Diff sections (**9.4–9.6**).
4. **`run_command` hides output** (`-> ok (2 lines, 26 chars)`) -> show compact `stdout`/`stderr` snippet by default with expand toggle (**9.4**).
5. **`edit_file` fails on line insertion with `old_text=""`** (`[error] old_text must be non-empty.`) and model falsely claims the edit succeeded -> support line-anchored insertion / actionable retry hint + never claim success after tool failure (**9.17**).
6. **Model narrates tool use or emits empty ` ```sh ``` ` blocks** (e.g. `trusted` mode, `memory` tool) -> detect narration-without-call / empty code blocks and nudge tool execution (**9.17**).
7. **Multi-line slash-command paste fails** (`/mode` + `/grants` together -> `Unknown command '/mode'`) -> split and dispatch multi-line slash-command pastes cleanly (**9.18**).

---

## Requirements & Session Breakdown

### Block A — Optional API Keys & Provider Setup (No Login) (Sessions 9.1–9.3)
- **9.1 — Auth store & precedence (`butter auth`):**
  - Store API keys once in OS keychain (`keyring`), with a permission-restricted fallback file (`~/.butter/credentials.json` / `.toml`, `0600` on POSIX / user-ACL on Windows).
  - Non-secret settings remain in global (`~/.butter/config.toml`) and per-project (`.butter/config.toml`) configs with strict precedence: `CLI flag > env var > project config > global config > keychain/credentials`.
  - Supported LLM providers: local `ollama` / `llama.cpp`, `gemini`, and any OpenAI-compatible endpoint (`openai`, `deepseek`, `groq`, `openrouter`, `custom`).
  - Supported web search providers: `tavily` and `exa` (plus existing `searxng` / `duckduckgo-lite`).
- **9.2 — TUI `/connect`, `/models` & `butter auth list`:**
  - `butter auth list` to inspect configured providers/key status (never echoing or logging secrets; no `login`/`logout` subcommands).
  - `/connect` and `/models` in the interactive CLI/TUI to bind keys and switch models live.
- **9.3 — First-run setup wizard & local runtime auto-start (`Ollama -> llama-server`):**
  - Interactive first-run wizard when no provider/model or key is configured, letting the user pick local Ollama/llama.cpp or cloud + web search backend once.
  - Auto-start local runtime on startup when `provider = "ollama"` is unreachable: check if `ollama` is installed and launch `ollama serve` in the background (wait for health check), and if `ollama` is missing or fails to start, automatically fall back to managed `llama-server` (if a `.gguf` model and `llama-server` binary are available) or guide the user cleanly.

### Block B — Full-Screen CLI TUI (Sessions 9.4–9.6)
- **9.4 — Event-bus-only full-screen TUI:**
  - Full-screen terminal UI (OpenCode-style) that **only** renders events from the existing event bus (`src/butter/ui/events.py`) — zero agent/tool logic inside the UI layer.
  - Collapsible **Thinking** blocks and **Tool / File-Write / Command** summaries (compact preview with `run_command` stdout/stderr snippet by default, toggle/click/hotkey to expand full reasoning, tool arguments, written content, and command output instead of hiding it behind `(2 lines, 26 chars)`).
- **9.5 — Command palette & status bar:**
  - Command palette (`/`, actions, mode/role/model switches) and persistent status bar showing active mode (`Ask | Plan | Act`) and active models per role.
- **9.6 — Inline diffs for permission prompts:**
  - Inline unified diff rendering inside the TUI permission prompt with `[y/n/a/x]` controls and `--plain` fallback preserved.

### Block C — `butter serve` & Copilot-Style VS Code Extension (Sessions 9.7–9.11)
- **9.7 — `butter serve` localhost backend:**
  - Localhost-only (`127.0.0.1`) HTTP/WebSocket or SSE server protected by a per-process bearer token, streaming event-bus events and permission requests.
- **9.8 — VS Code sidebar chat panel:**
  - Copilot-style chat panel in the VS Code sidebar with streaming responses, inline diffs, and Approve / Reject / Always-allow buttons wired to `butter serve`.
- **9.9 — Editor context (file & selection):**
  - Automatic active file path, open tabs, diagnostics, and current selection forwarded from VS Code to `butter serve`.
- **9.10 — Extension boundary (zero agent logic or keys):**
  - All agent loop, permission checks, workspace guards, and API keys stay strictly inside `butter serve` (Python); the TypeScript extension is a pure UI client.
- **9.11 — Optional native VS Code chat model picker:**
  - Expose Butter's configured models in VS Code's native Language Model / chat model picker (implemented last after 9.7–9.10 are stable).

### Block D — Modes, Per-Role Models & Live Settings Sync (Sessions 9.12–9.16)
- **9.12 — Interaction modes (`Ask | Plan | Act`):**
  - `Ask` (read-only tools), `Plan` (plan-only, no edits), `Act` (execute with existing permission gates).
- **9.13 — Per-role provider & model configuration:**
  - Independent provider + model config for each role: `ask`, `planner`, `worker`, `reviewer`.
- **9.14 — Phase 8 planner & review controls:**
  - Wire `planner.mode` (`off | auto | always`), `planner.approve` (`ask | auto | never`), and `planner.review` (`unit | final | off`) into the unified role settings.
- **9.15 — Live switching, settings screens & `settings_changed` sync:**
  - Settings screens in both CLI/TUI and VS Code. CLI changes can be session-only or saved to config.
  - CLI and VS Code stay in sync via `settings_changed` events emitted by `butter serve`.
- **9.16 — Safety rules & verification:**
  - Strict tool filtering in `Ask` and `Plan`, role/model changes take effect on the next turn (never mid-tool-call), and explicit per-project consent is required the first time a cloud planner is used.

### Block E — Small-Model & CLI Reliability (Sessions 9.17–9.18)
- **9.17 — `edit_file` line-insertion & error-recovery fix:**
  - When a small model tries to insert a new line (e.g. at the top of a file) with `old_text=""`, either support line-anchored insertion cleanly or return an actionable recovery hint telling it to anchor `old_text` on an existing line (e.g. line 1) and retry, instead of letting the model move on and falsely claim the edit succeeded.
  - Detect when a model narrates *"I'll use `<tool>`"* without emitting any tool call (e.g. in `trusted` mode) and nudge it to execute the tool call rather than stopping.
- **9.18 — Multi-line slash-command paste handling:**
  - When multiple slash-command lines are pasted at once (e.g. `/mode` + `/grants`), dispatch each slash-command line in order (or give a clear multi-line command hint) instead of failing with `Unknown command '/mode'`.
