# Butter — Part 9: Optional Phase 9 (Auth, Full-Screen TUI, VS Code Sidebar & Per-Role Models)

**Status:** Optional future phase (drafted from user requirements; does not block `v1.1.0`).
**Feasibility:** All 20 items fit directly on top of Butter's existing event bus (`src/butter/ui/events.py`), optional `keyring` support (`src/butter/providers/keys.py`), TUI (`src/butter/ui/tui.py`), VS Code extension (`vscode-extension/`), and Phase 8 planner/config (`src/butter/planner/`, `src/butter/config.py`).

---

## Requirements & Session Breakdown

### Block A — Credentials and Provider Setup (OpenCode-style) (Sessions 9.1–9.3)
- **9.1 — Auth store & precedence (`butter auth`):**
  - Store API keys once in OS keychain (`keyring`), with a permission-restricted fallback file (`~/.butter/credentials.json` / `.toml`, `0600` on POSIX / user-ACL on Windows).
  - Non-secret settings remain in global (`~/.butter/config.toml`) and per-project (`.butter/config.toml`) configs with strict precedence: `CLI flag > env var > project config > global config > keychain/credentials`.
  - Supported LLM providers: local `ollama` / `llama.cpp`, `gemini`, and any OpenAI-compatible endpoint (`openai`, `deepseek`, `groq`, `openrouter`, `custom`).
  - Supported web search providers: `tavily` and `exa` (plus existing `searxng` / `duckduckgo-lite`).
- **9.2 — TUI `/connect`, `/models` & `butter auth list`:**
  - `butter auth list` to inspect configured providers/key status (never echoing or logging secrets; no `login`/`logout` subcommands).
  - `/connect` and `/models` in the interactive CLI/TUI to bind keys and switch models live.
- **9.3 — First-run setup wizard:**
  - Interactive first-run wizard when no provider/model or key is configured, letting the user pick local Ollama/llama.cpp or cloud + web search backend once.

### Block B — Full-Screen CLI TUI (Sessions 9.4–9.6)
- **9.4 — Event-bus-only full-screen TUI:**
  - Full-screen terminal UI (OpenCode-style) that **only** renders events from the existing event bus (`src/butter/ui/events.py`) — zero agent/tool logic inside the UI layer.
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
