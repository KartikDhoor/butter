# Butter VS Code Panels Redesign Proposal (Block 13I, Step 65)

> **Status:** Audit & Proposal ready (awaiting panel screenshots before changing visuals per Block 13I).

## 1. Current Panel Audit (300 / 400 / 600 px, Dark & Light)

- **Existing panels:** `cmdPanel`, `historyPanel`, `modesPanel`, `rulesPanel`, `settingsPanel` in `vscode-extension/src/chatView.ts`.
- **Issues observed at narrow width (300–340 px):**
  - Five separate top-bar popovers duplicate headers, close buttons, and scroll containers.
  - Long provider/key status rows wrap awkwardly at 300 px; `settingsPanel` mixes API keys, model discovery, and workspace rules.
  - No dedicated view for **Context** breakdown (beyond the small meter popover) or **Search & MCP** status.

## 2. Unified Tabbed Drawer Design

Replace the 5 separate inner panels with one slide-over drawer (`--vscode-sideBar-background`, `--vscode-panel-border`, 4/8/12 px spacing, 6 px radius, codicons):

| Tab | Contents | Data Source |
| --- | --- | --- |
| **Sessions** | Searchable session list, resume, new chat | `GET /sessions`, `POST /load_session` |
| **Context** | Live token bar + zone table (`System`, `Rules`, `Tools`, `Memory`, `Pinned`, `Skills`, `Files`, `History`, `Reserve`) + trimmed notices | `context_budget` SSE |
| **Rules & Skills** | Per-workspace rules CRUD + enable/disable + loaded skills & active tier | `GET /rules`, `GET /skills` |
| **Modes** | `Chat`, `Plan`, `Research`, custom orchestration modes with cloud/API-key badges | `GET /modes`, `POST /settings` |
| **Search & MCP** | `ddgs` / SearXNG status (`start/stop/test`), configured MCP servers (`add/remove`) | `GET /integrations` |
| **Settings** | Provider API key indicators (filled/empty), Ollama URL, model discovery | `GET /settings`, `GET /models` |

## 3. Screenshot Checklist (Before Merging Visuals)

- [ ] 300 px width (dark + light + high-contrast)
- [ ] 400 px width (dark + light)
- [ ] 600 px width (dark + light)
- [ ] Keyboard navigation (`Tab`, `ArrowLeft/Right` across tabs, `Esc` closes drawer)
