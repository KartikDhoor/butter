# BUTTER — Product Plan

**Part 6 of 6: Distribution, VS Code & Future**

**Version:** 1.0 (Draft) \| **Date:** November 29, 2026 \| **Depends on:** Parts 1-5

This is the final part of the Butter plan. It covers everything that happens *after* the agent works: how people get it, how they learn it, how it lives inside VS Code, how it grows through the MCP ecosystem, and where it goes after v1.0.

**Table of Contents**

1. Distribution Strategy

2. Packaging Details

3. Installation Paths

4. Documentation Plan

5. The README (structure and content plan)

6. VS Code Integration Architecture

7. MCP Ecosystem Strategy

8. Community, Feedback, and Support

9. Versioning and Release Cadence

10. Roadmap: v1.1 and Beyond

11. Long-Term Vision Check

12. The Complete Plan: Summary of All Six Parts

13. Final Checklist Before the First Commit

**1\. Distribution Strategy**

**1.1 The distribution principle**

Installing Butter must take less time than explaining what Butter is.

Target: **under 5 minutes from zero to first successful task** for a developer who already has Python and Ollama; **under 10 minutes** for one who also needs to install Ollama.

**1.2 Channels (in priority order)**

| Channel | Audience | Priority |
| :---- | :---- | :---- |
| **PyPI** (pipx install butter-agent) | Python developers; the canonical path | P0 for v1.0 |
| **GitHub Releases** (wheel \+ install script) | Everyone; also the source of truth | P0 |
| **Windows one-file executable** (PyInstaller) | Developers without Python toolchains | P1 for v1.1 |
| **Homebrew / Scoop / WinGet** | Convenience later | P2, v1.2+ |
| **Docker image** (Butter \+ Ollama client preconfigured) | Security-conscious users running untrusted repos | P2, v1.2+ |

**1.3 Positioning of the launch**

Butter launches as an open-source project with a strong README (Section 5), a 90-second terminal recording, and three honest headline benchmark rows (3B, 7B, Gemini from Part 5). The launch post targets the exact gap from Part 1: "an AI coding agent for the laptop you already own." Venues: r/LocalLLaMA, r/Ollama, Hacker News (Show HN), [dev.to](http://dev.to), and Python Discord. The post leads with the demo GIF and the benchmark table, not with claims.

**2\. Packaging Details**

**2.1 Package identity**

* **PyPI name:** butter-agent (verify availability in session 6.4; fallbacks: butter-cli, butterdev)

* **Command:** butter

* **Import name:** butter

* **License:** MIT (maximally forkable; supports the "read it in an afternoon" identity)

* **Python:** requires-python \= "\>=3.11"

**2.2 Dependency groups**

\[project.dependencies\]        \# core install, kept lean  
  ollama, openai, rich, prompt\_toolkit, httpx, pathspec,  
  selectolax (or bs4 per ADR-5), tomli-w

\[project.optional-dependencies\]  
  mcp    \= \["mcp"\]            \# MCP client support  
  keyring= \["keyring"\]        \# OS keychain storage  
  dev    \= \[pytest, pytest-cov, ruff, mypy, pytest-asyncio\]

The core install stays small; MCP is an extra because not every user needs it. butter doctor (Phase 7; released as v1.1.0-alpha) suggests installing extras when relevant features are configured.

**2.3 Build and release mechanics**

* Build with python \-m build; publish to PyPI with a trusted publisher (GitHub Actions OIDC), never a long-lived token.

* Every release is tagged vX.Y.Z with a changelog entry generated from the devlog and commit history.

* The wheel includes the built-in rules pack (rules/defaults/\*.md) as package data.

* Windows executable (v1.1): PyInstaller one-file build in CI, attached to the GitHub Release; documented as "no Python needed, but updates are manual."

**2.4 Versioning**

Semantic versioning. Given the 1-hour/day reality, the cadence is honest (Section 9): patch releases as needed, minor releases when a milestone's worth of features accumulates, never on a calendar promise.

**3\. Installation Paths**

**3.1 The happy path (documented first in the README)**

\# 1\. Install Butter  
pipx install butter-agent

\# 2\. Install Ollama (if needed) and pull a model  
ollama pull qwen2.5-coder:3b        \# 4 GB GPU laptops  
\# or: ollama pull qwen2.5-coder:7b  \# if you accept slower turns

\# 3\. Go to any project and start  
cd my-project  
butter

First-run experience: Butter detects Ollama, lists installed models, picks the best preset (3B on low-VRAM machines), prints the banner, and asks one question: "Try: 'what does this project do?'". If Ollama is missing, it prints the exact install command for the OS instead of an error.

**3.2 The cloud path (same tool, one key)**

set GEMINI\_API\_KEY=...        (or /provider gemini in-session)  
butter \--provider gemini

**3.3 The offline path (verifiable)**

butter \--offline

Banner states: "Offline mode: no network tools, local provider only." Documented for privacy-first users (Part 1, persona 2), including how to verify no outbound calls (Butter makes none except the local Ollama port).

**3.4 Upgrade and uninstall**

pipx upgrade butter-agent; uninstall removes the package but never touches project .butter/ data (documented, so users trust where their data lives).

**4\. Documentation Plan**

All docs live in the repo (docs/) and ship on GitHub. Writing them is scheduled in Phase 6 sessions — documentation is part of "done," not an afterthought.

| Document | Session | Contents |
| :---- | :---- | :---- |
| [**README.md**](http://README.md) | 6.1 | The pitch, install, quickstart, benchmarks, limitations (Part 5, Section 12\) |
| **Getting started** | 6.1 | First session walkthrough with expected screen output at each step |
| **Permissions guide** | 6.2 | The Trust Dial: risk classes, modes, grants, the denylist, what Butter does and does not protect against |
| **Rules guide** | 6.2 | File locations, front matter, precedence, budget, the built-in pack, Cline compatibility |
| **Providers guide** | 6.2 | Ollama setup and tuning for low VRAM (Part 5 playbook), Gemini/OpenAI/Groq/OpenRouter/custom, key handling, fallback behavior |
| **Tools reference** | 6.3 | All built-in tools: schemas, caps, risk classes, examples |
| **Tool-authoring guide** | 6.3 | Add a custom tool in \~30 lines; the registration contract; preview functions |
| **MCP guide** | 6.3 | Configuring servers, read-only tools, the 16-tool budget, troubleshooting |
| **Security notes** | 6.10 | Threat model, the honest limitations, container recommendation for untrusted repos |
| [**CONTRIBUTING.md**](http://CONTRIBUTING.md) | 6.6 | How to run tests, the ADR process, code style (readable-over-clever, Part 1 P5) |
| **ADR index** | ongoing | Every architecture decision from Part 3 Section 23, plus new ones |

**Docs voice:** plain, second person, no marketing inside the docs. Every guide ends with a "common problems" section drawn from real devlog failures.

**5\. The README (structure and content plan)**

The README is the product's storefront. Planned structure:

1. **One-line pitch \+ hero GIF** (a real 7B session: permission prompt, diff, /undo)

2. **Why Butter** — 4 bullets: runs on the laptop you already own; offline by default, cloud when you choose; asks before it acts; readable source

3. **60-second install** (Section 3.1 verbatim)

4. **Benchmark table** — the three headline rows with hardware disclosed (GTX 1650 Ti 4 GB, 24 GB RAM)

5. **What it can do** — tools list with one-line descriptions

6. **Permissions in 30 seconds** — the risk-class color table

7. **Honest limitations** — Part 5 Section 12, verbatim

8. **Docs links, contributing, license**

The README never claims frontier-model performance. Its credibility comes from the benchmark table and the limitations section — the same honesty that shapes the product.

**6\. VS Code Integration Architecture**

**6.1 Stage 1 (v1.0): terminal-native, zero extension**

* Butter runs in VS Code's integrated terminal as-is.

\- \`--file \<path\>\` and \`--selection "\<text\>"\` flags let tasks carry editor context.

* A documented tasks.json snippet adds "Butter: explain this file" and "Butter: fix this selection" to the command palette with zero extension code.

**6.2 Stage 2 (v1.0 stretch / v1.1): the thin extension**

**Design rule: the extension contains no agent logic.** It is a launcher and a viewer.

Extension (TypeScript, \~500 lines)  
  ├─ Commands: "Butter: Ask about this file/selection", "Butter: Open terminal"  
  ├─ Launches: butter \--file \<path\> \[--selection \<text\>\] in a dedicated terminal  
  ├─ Watches workspace files \-\> edits appear live in the editor  
  ├─ "Show last change as diff": opens vscode.diff between  
  │    .butter/backups/\<n\>-\<file\>  and  the current file  
  └─ Status bar item: active provider/model (reads .butter/session-state.json)

* The status file is written by Butter at startup and on /provider, /model changes — one small JSON file, no socket, no daemon.

* Diffs reuse Butter's existing backup store: the extension only needs paths.

* Why this stays thin: the CLI remains the single source of truth (Part 1, D5); the extension can never drift from the agent's behavior; and it works in any VS Code-compatible editor, including forks.

**6.3 Stage 3 (v1.1+): butter serve**

* A local-only JSON-RPC over stdio/HTTP interface exposing: start task, stream events, respond to permission requests, cancel.

* The event bus from Part 3 (ADR-3) makes this a thin adapter: the same events the TUI consumes become the protocol.

* Enables: richer extensions, editor-agnostic clients, and scripted/CI use ("run Butter's validation task 5 in CI and fail if the diff is unexpected").

* Security: binds to localhost only, requires an explicit opt-in flag, and permission prompts are surfaced to whichever client is attached — the human stays the gate.

**6.4 Antigravity and other editors**

Because Stages 1-3 keep all logic in the CLI, Butter works identically in Antigravity, Cursor, Zed, or a plain terminal. The founder's daily workflow (Antigravity as the editor) needs nothing beyond Stage 1\.

**7\. MCP Ecosystem Strategy**

**7.1 Butter's role in the MCP world**

Butter is an **MCP client** in v1.0 (Part 2, F8). That single decision gives it access to the ecosystem's existing servers — filesystems, databases, GitHub, browsers, documentation — without Butter implementing any of them \[web:145\]\[web:148\].

**7.2 Curated compatibility**

The docs maintain a short **"Works with Butter"** list: servers that have passed the 16-tool budget, permission-prompt, and untrusted-content tests. Each entry notes recommended read\_only\_tools settings. Quality over quantity: five tested servers beat fifty untested links.

**7.3 Butter-specific servers (v1.1+ community targets)**

Servers that would uniquely extend Butter's small-model niche:

* **project-memory server:** durable, searchable project notes beyond Butter's local memory store

* **benchmark server:** exposes the validation suite so any MCP client can run Butter's test methodology

* **rules-lint server:** checks .butter/rules/ for conflicts and budget overruns

These are community invitations, not commitments — the roadmap below keeps Butter's own scope small.

**7.4 Contributing back**

Butter's MCP client work (crash isolation, tool-budget selection, untrusted wrapping) will be documented as a reference pattern other Python clients can copy — consistent with the "teaching resource" vision (Part 1, Section 4.3).

**8\. Community, Feedback, and Support**

* **Issue templates:** bug report (with butter \--version, provider, model, and the session log path), feature request, and a "safety concern" template that is always triaged first.

* **Safety reports:** a private contact for anything the reporter does not want public; safety issues get a fix-first, disclose-after policy.

* **Discussions:** a "show your rules" category — the rules packs users share become the best source of default-rule improvements.

* **Beta program:** the 3 friends from session 6.11 become the first named testers in the release notes.

* **Support boundary:** Butter's docs help with Butter; Ollama and provider problems link to their respective docs rather than being absorbed into Butter's issue tracker.

**9\. Versioning and Release Cadence**

| Release | Contents | Trigger |
| :---- | :---- | :---- |
| **v1.0.0** | Everything in Parts 2-5 | The Phase 6 gate |
| **v1.0.x** | Bug fixes, safety fixes (immediate), preset tuning from benchmark trends | as needed |
| **v1.1.0-alpha** | Phase 7: file-based memory, fuzzy edits, llama.cpp runtime, self-healing repair ladder, butter doctor, usage ledger, VS Code editor-context bridge | the Phase 7 gate (Part 7, 7.23) |
| **v1.1.0** | Windows executable, VS Code extension stage 2, git checkpoints (the deferred Part 2 decision), butter serve (stage 3 start) | when the milestone set is stable |
| **v1.2.0** | Docker image, package-manager distribution, planner/executor split (Part 8, if the 7.23 checkpoint says go) | later |

**Release rule:** a release never ships with a failing adversarial test or an open safety issue. Feature releases can slip; safety fixes ship immediately.

**10\. Roadmap: v1.1 and Beyond**

**v1.1 — "Trust and convenience"**

* butter doctor: checks Ollama, VRAM, model presence, config sanity, and prints the recommended Ollama environment (Part 5, Section 7). Moved into Phase 7 (Part 7, 7.17); it ships with v1.1.0-alpha, not in this release.

* Git checkpoints before multi-file edits (the deferred decision from Part 2, Section 19\)

* VS Code extension stage 2 (Section 6.2)

* Windows one-file executable

* Rules marketplace folder in the repo: curated community rule packs, reviewed before inclusion

**v1.2 — "Reach"**

* Docker image (Butter \+ tooling, for untrusted-repo workflows)

* WinGet / Scoop / Homebrew packages

* butter serve stabilization; a second client (web dashboard for session review) becomes feasible

* Structured outputs for tool arguments on providers that support it (reduces repair frequency further)

**v1.3+ — "Deeper agent" (exploratory, gated on real usage data)**

* Multi-agent split: a small planner model \+ the executor model. Moved to Part 8 (Phase 8); the go / reshape / defer checkpoint is session 7.23 and the inputs are the capability matrix, failure ledger, and usage data

* RAG-style project indexing for large repos (ADR-8's deferred alternative)

* Team features: shared rule packs with signing

* Fine-tuned small models specifically for Butter's tool schema (a long-shot experiment, evaluated by the suite)

**The standing "not planned" list**

Cloud services, accounts, telemetry, an IDE replacement, general chat assistance. These are re-confirmed as out of scope at every minor release — scope discipline is a feature (Part 1, P8).

**11\. Long-Term Vision Check**

Revisit these questions at every minor release. If the answers change, the plan changes — deliberately, in writing, via an ADR.

1. Are the headline benchmarks still honest on the target hardware?

2. Is the core still readable in an afternoon? (Line count and a "new contributor reads the core" test)

3. Does the permission system still have zero known bypasses?

4. Is Butter still the recommendation for "I have a 4 GB GPU"?

5. Has any feature started requiring magic to understand? (P5 violation — redesign or remove)

**12\. The Complete Plan: Summary of All Six Parts**

| Part | Document | What it decided |
| :---- | :---- | :---- |
| **1** | Product Vision & Definition | The problem (the hardware divide), personas, competitive gap, 5 differentiators, 8 principles, scope, success metrics, the 10-task suite, risk register |
| **2** | Feature Specification | 12 features \+ 8 tools fully specified with acceptance criteria; the Trust Dial permission matrix; rules format with Cline compatibility; provider system; 19 slash commands; error-message table |
| **3** | Technical Architecture | Module map and repo layout; core dataclasses; the agent-loop state machine; context management (budgets, demotion, compaction, lazy rules); repair pipeline; permission engine; provider adapters; MCP client design; TUI event architecture; on-disk layout; security architecture; performance budgets; 11 ADRs |
| **4** | Build Roadmap | 90 one-hour sessions in 7 phases with exit gates; milestones from M0 (Dec 5, 2026\) to v1.0.0 (Mar 13, 2027); slippage and scope-cut policies; the first session spelled out |
| **5** | Testing, Safety & Hardware | The automated validation suite; 25 adversarial safety tests; security checklist; 4 GB VRAM physics and tuning (num\_ctx, quantization, KV cache); Ollama playbook; Gemini free-tier fallback playbook; benchmark protocol; injection corpus; honest limitations |
| **6** | Distribution, VS Code & Future | Packaging and channels; installation paths; the full documentation plan; README structure; 3-stage VS Code architecture; MCP ecosystem strategy; community and release policies; v1.1-v1.3+ roadmap; the standing not-planned list |

**The plan in one paragraph:** Butter is a terminal AI coding agent built by and for developers on ordinary hardware. It reads, searches, and edits files, runs commands, and searches the web — every risky action behind a graduated permission prompt with full previews, backups, and an audit log. It follows markdown rules (compatible with the user's existing Cline rules), remembers projects across sessions, extends through MCP, and runs on a local 7B model by default with any cloud API key as an upgrade — never the other way around. Its Python core is small enough to read in an afternoon. It will be built in 90 one-hour sessions across 15 weeks, tested against a fixed 10-task suite and 25 adversarial safety tests, and released with its benchmark numbers and its limitations stated plainly.

**13\. Final Checklist Before the First Commit**

Everything below should be true on Day 1 (session 0.1, Monday, November 30, 2026):

* \[ \] All six plan documents saved in docs/plan/ inside the new repo

* \[ \] GitHub repo butter created; .gitignore (Python) in place

* \[ \] Decision recorded: PyPI name candidates (butter-agent first choice)

* \[ \] Ollama installed and qwen2.5-coder:3b pulled (the fast tier — start there, add 7B in Phase 1\)

* \[ \] Antigravity IDE opened on the repo with a .clinerules\-style rules file for Butter's own development

* \[ \] One hour blocked in tomorrow's calendar — and the hour after that, and the one after that

The plan is complete. The rest is 90 commits.

*End of Part 6 — end of the Butter plan (v1.0 of the document set). The plan is a living document: every deviation goes through the devlog and, where it matters, an ADR.*
