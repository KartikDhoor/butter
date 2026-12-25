# Butter v1.0.0 — Launch Post (Draft)

> **Status:** Draft (`TODO(user):` fill in links, demo recording, and final release date before publishing).

## Headline
**Butter v1.0.0: A terminal-first AI coding agent built for ordinary hardware**

## The Pitch
Most AI coding agents assume a massive cloud model or a high-VRAM workstation. Butter is built from the ground up to run reliably on ordinary laptops and local models (like `qwen2.5-coder:3b` and `qwen2.5-coder:7b` via Ollama), as well as any OpenAI-compatible endpoint.

## What Makes Butter Different
- **Safety first, enforced in code:** Every file write, edit, shell command, and network call passes through a centralized permission engine (`ask`, `plan`, `trusted`, `locked` modes), a workspace path guard, sensitive-file blocking, a command denylist with evasion normalization, and atomic writes backed by restorable snapshots (`/undo`).
- **Built for small context windows:** Layered rules (`AGENTS.md`, `.clinerules/`, and built-in small-model rules), calibrated token budgeting (`/context`), tool-result demotion, duplicate-read detection, and `/compact` summarization keep prompts lean.
- **Web & MCP ready, offline-safe:** Optional `web_search` and `fetch_url` with SSRF/private-address blocking and `UNTRUSTED` content wrappers, plus stdio MCP server support with deterministic tool ordering and `/tools select` — all cleanly disabled under `--offline` / `--no-web`.
- **Works where you work:** Rich interactive TUI (`--plain` and `NO_COLOR` supported) plus a companion VS Code extension (`butter.openTerminal`, `butter.askSelection`, `butter.diffLatestBackup`).

## Quickstart
`TODO(user):` Confirm final PyPI package install command once `v1.0.0` is published:
```bash
pipx install butter-agent
```

Check your installed version:
```bash
butter --version
```

## Links & Media
- Repository: `TODO(user): <repo-url>`
- PyPI: `TODO(user): <pypi-url>`
- Terminal recording / demo GIF: `TODO(user): <recording-link>`
- Security review: [docs/security.md](security.md)
- Getting started: [docs/getting-started.md](getting-started.md)
