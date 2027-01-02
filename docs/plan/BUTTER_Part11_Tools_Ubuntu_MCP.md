# Butter — Part 11: Cross-Platform (Ubuntu), New Tools, Per-Tool Policies & MCP UI

> **Status:** Proposed Plan (Phase 11 — Plan Only)
> **Scope:** Cross-platform parity on Ubuntu/Linux, closing the tool gap against Continue's 15 built-in tools (adding `glob_search`, `view_diff`, `read_open_file`, `read_skill`, `request_rule`, `create_rule`), per-tool permission dropdowns (`Automatic` / `Ask` / `Disabled`), and an interactive `+ Add MCP Server` UI in VS Code & CLI.

---

## 0. Audit: Do Butter's Current 10 Tools Work on Ubuntu?

| Tool | Windows Behaviour | Ubuntu / Linux Behaviour | Parity Status |
|---|---|---|---|
| `list_files` | `pathlib` + `os.walk` + `.gitignore` | Identical | Ready |
| `read_file` | `pathlib` + line ranges + sensitive block | Identical | Ready |
| `search_files` | `re` + `os.walk` + `.gitignore` | Identical | Ready |
| `file_outline` | Python `ast` + regex outline | Identical | Ready |
| `write_file` | `pathlib` + `BackupStore` + `os.replace` | Identical | Ready |
| `edit_file` | CRLF/LF normalized 3-stage matcher | Identical | Ready |
| `run_command` | `powershell.exe -NoProfile -NonInteractive` + `&&` normalizer | `bash -lc` + `start_new_session=True` + `os.killpg` + ANSI strip | Ready |
| `memory` | `.butter/memory/` Markdown + SQLite `index.db` | Identical | Ready |
| `web_search` | `httpx` (`tavily` / `exa` / `searxng`) | Identical | Ready |
| `fetch_url` | `httpx` + `net_guard` | Identical | Ready |

**Minor Ubuntu gaps to harden in Block 11A:**
- Verify case-sensitive path handling in `WorkspaceGuard` and `list_workspace_files` on ext4.
- Ensure `credentials.toml` `0o600` chmod and OS keyring fallback (headless Linux without D-Bus SecretService) are covered by Ubuntu CI tests.
- Ensure `butter-vscode.vsix` builds and launches `butter serve` cleanly on Ubuntu (`python3` / venv discovery).

---

## 1. Comparison vs. Continue's 15 Built-in Tools

| # | Continue Tool | Butter Equivalent | Gap / Action |
|---|---|---|---|
| 1 | `read_file` | `read_file` | Already in Butter |
| 2 | `create_new_file` | `write_file` | Already in Butter |
| 3 | `run_terminal_command` | `run_command` | Already in Butter |
| 4 | `file_glob_search` | `list_files` | **Add `glob` pattern support (`**/*.py`)** |
| 5 | `view_diff` | *(CLI `/diff` only)* | **Add `view_diff` tool** |
| 6 | `read_currently_open_file` | *(`.butter/editor-context.json` only)* | **Add `read_open_file` tool** |
| 7 | `ls` | `list_files` | Already in Butter |
| 8 | `create_rule_block` | *(UI/CLI only)* | **Add `create_rule` tool (`Risk.WRITE`)** |
| 9 | `fetch_url_content` | `fetch_url` | Already in Butter |
| 10 | `request_rule` | *(auto-injected only)* | **Add `request_rule` tool (`Risk.READ`)** |
| 11 | `read_skill` | *(auto-injected only)* | **Add `read_skill` tool (`Risk.READ`)** |
| 12 | `search_web` | `web_search` | Already in Butter |
| 13 | `edit_existing_file` | `edit_file` | Already in Butter |
| 14 | `single_find_and_replace` | `edit_file` | Already in Butter |
| 15 | `grep_search` | `search_files` | Already in Butter |

*(Butter also has `file_outline` and `memory`, which Continue does not ship as built-ins.)*

---

## 2. Implementation Blocks

### Block 11A — Ubuntu / Linux Parity & CI Verification
- Add an Ubuntu test matrix / Linux-path test suite covering `run_command` (`bash -lc`, `TimeoutExpired` + `os.killpg`, `stdin=DEVNULL`), `WorkspaceGuard` case sensitivity, `credentials.toml` `0o600` permissions, and headless keyring fallback.
- Verify `vscode-extension/src/extension.ts` Python/Butter binary lookup on Linux (`which butter`, `~/.local/bin/butter`, workspace `.venv/bin/butter`).
- **Done when:** All tool, server, and extension tests pass on both Windows and Ubuntu.

### Block 11B — 6 New / Enhanced Built-in Tools
1. **`glob_search` (or `glob` parameter on `list_files`):** Recursive glob matching (`**/*.py`, `src/**/*.ts`) respecting `.gitignore`, `IGNORED_DIRS`, and sensitive-path blocks, capped at 200 paths.
2. **`view_diff` (`Risk.READ`):** Returns `git diff` (staged + unstaged) or latest `BackupStore` diff for modified files, capped at 4,000 chars so small models can self-review before finishing.
3. **`read_open_file` (`Risk.READ`):** Reads the active editor file and open diagnostics from `.butter/editor-context.json` (falling back gracefully in CLI mode).
4. **`read_skill` (`Risk.READ`):** Loads `<workspace>/.butter/skills/<name>/SKILL.md` (auto-selecting `compact` vs `full` tier by `context_window_tokens`), letting small models pull skills on demand instead of bloating every prompt.
5. **`request_rule` (`Risk.READ`):** Fetches a specific rule from `.butter/rules/<name>.md` by name or tag on demand.
6. **`create_rule` (`Risk.WRITE`):** Writes a new workspace rule in `.butter/rules/<name>.md` after user confirmation (or Auto/Full policy).

### Block 11C — Per-Tool Permission Controls (`Automatic` / `Ask` / `Off`)
- Extend `PermissionEngine` and `.butter/config.toml` (`[tools.policy]`) with per-tool overrides: `auto`, `ask`, or `off` (disabled tools are hidden from `_visible_tools()` to save context tokens on 3B/7B models).
- Add `GET /tools` and `PUT /tools/policy` endpoints in `butter serve`.
- In VS Code **Commands & Tools** page: render each built-in and MCP tool with an expandable description and a clean `Automatic / Ask / Off` dropdown (matching the clarity of Continue's tool list).
- In CLI: `/tools policy <name> <auto|ask|off>`.

### Block 11D — Interactive `+ Add MCP Server` UI (VS Code & CLI)
- Add `GET /mcp`, `POST /mcp`, `DELETE /mcp/<name>`, and `POST /mcp/<name>/test` in `butter serve` backed by `.butter/config.toml` `[mcp_servers.<name>]`.
- In VS Code **Commands & Tools** page: add an **MCP Servers** section with a **`+ Add MCP Server`** form (`name`, `command`, `args`, optional `env` key names), live connection status, and delete/test buttons.
- In CLI: add `/mcp add <name> <command> [args...]`, `/mcp list`, `/mcp rm <name>`.
- Show a clear notice if MCP tools are disabled in read-only/Plan mode or over budget, with a quick link to `/tools select`.
