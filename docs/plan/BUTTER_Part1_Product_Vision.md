# BUTTER — Product Plan

**Part 1 of 6: Product Vision & Definition**

**Version:** 1.0 (Draft)  
**Date:** November 29, 2026  
**Author:** Kartik (Product Owner)  
**Status:** Living document — will evolve through Parts 2–6

**Table of Contents — Part 1**

1. Executive Summary

2. Problem Statement

3. The Name: Why "Butter"

4. Vision & Mission

5. Target Users & Personas

6. Competitive Landscape Analysis

7. Butter's Differentiation & Positioning

8. Core Value Proposition

9. Product Principles

10. Scope: What Butter Is and Is Not

11. Success Metrics & Goals

12. Risks & Honest Constraints

13. What Comes Next (Parts 2–6)

**1\. Executive Summary**

**Butter** is a terminal-based AI coding agent — a CLI tool that lives in a developer's  
terminal (and later, inside VS Code) and can read, search, and edit files, run shell  
commands, search the web, and follow project-specific rules, all while asking the user  
for permission before doing anything risky.

Butter's defining characteristic is **provider freedom**: it works fully offline with  
local models via Ollama (no API key, no cost, no data leaving the machine), and the  
same exact experience upgrades to cloud models (Google Gemini, OpenAI, Groq, OpenRouter,  
or any OpenAI-compatible endpoint) the moment a developer pastes an API key. One tool,  
two worlds, zero lock-in.

Butter is built **by** a developer on modest hardware (GTX 1650 Ti, 4 GB VRAM, 24 GB RAM)  
**for** developers on modest hardware. Every design decision assumes the model is small,  
the context window is tight, and the machine is not a data center. This constraint is  
not a weakness — it is the product's identity. Butter is the agent that works on the  
laptop you already own.

The project is developed in **Python**, using **Antigravity IDE** as the development  
environment, targeting **1 hour of development per day** across a phased roadmap  
(detailed in Part 4). The end state is a polished, open-source-able CLI tool with a  
full TUI, MCP support, rules files, and a VS Code extension wrapper.

**2\. Problem Statement**

**2.1 The current landscape has a hardware divide**

In 2026, AI coding agents are the most productive tools in a developer's workflow.  
Claude Code, Cursor, Antigravity, and Cline have proven that an agent which can read  
your codebase, plan changes, and execute them multiplies a developer's output.

But these tools share two assumptions:

1. **You have a strong API key** (paid, metered, cloud-dependent), or

2. **You have serious hardware** (a 16 GB+ VRAM GPU or Apple Silicon) to run capable  
   local models.

A very large population of developers falls through this divide:

* Students and learners on old or budget laptops

* Developers in regions where paid API access is expensive relative to income

* Developers working on private/proprietary code who cannot send it to cloud APIs

* Hobbyists who want to understand and control their tools, not rent them

* Anyone whose internet is unreliable but whose work must continue

**2.2 The specific problems Butter solves**

**Problem 1: Local models are treated as second-class citizens.**  
Most agent tools "support" Ollama as an afterthought. Tool-calling reliability with  
7B-class models is poor because the tools were designed around frontier models with  
200K-token contexts. Butter is designed *from the first line of code* around the  
reality of small models: short context, occasional bad tool calls, need for  
strict guardrails. Butter's rules engine, small-task discipline, and aggressive  
context management exist because the primary target is a 7B model on a 4 GB GPU.

**Problem 2: Permission and trust are all-or-nothing.**  
Existing agents either ask for approval on everything (exhausting) or run with  
broad permissions (dangerous). Butter implements a graduated, per-tool,  
per-session permission model: reads are cheap and auto-allowed, writes and shell  
commands always ask, web access always asks, and the user can grant "always allow"  
per tool per session. Trust is earned granularly.

**Problem 3: Vendor lock-in.**  
A developer who starts on one provider's agent gets locked into that provider's  
pricing, model quality changes, and data policies. Butter's provider abstraction  
means the *agent* is the product and the *model* is a swappable part. The same  
Butter, the same rules, the same project — different brain, chosen per task or  
per budget.

**Problem 4: Existing open alternatives are complex to modify.**  
OpenCode and Nanocoder are excellent but are large codebases (TypeScript/Go) that  
a solo developer cannot easily reshape. Butter is deliberately Python, deliberately  
small, deliberately readable — a developer who uses Butter should be able to read  
its entire source in an afternoon and modify it.

**2.3 Problem statement (one sentence)**

Developers on ordinary hardware need a trustworthy, permission-gated AI coding  
agent that works fully offline with local models today and upgrades to any cloud  
model tomorrow — without changing tools, rules, or workflow.

**3\. The Name: Why "Butter"**

**Butter** — the thing that makes everything go down smooth.

The name captures the product promise:

* **Smooth workflow:** the agent glides through file reading, searching, editing,  
  and running commands without friction.

* **Spreadable:** it works across your whole project, in your terminal, in VS Code,  
  with any model — it spreads everywhere you work.

* **Simple, honest, everyday:** Butter is not trying to be a futuristic AGI product.  
  It is a daily-use tool, like the thing on your kitchen table.

* **Memorable and short:** types fast in a terminal: butter.

**CLI invocation:** the binary/command is butter.

butter                    \# start interactive session in current directory  
butter "fix the bug in auth.py"   \# one-shot task  
butter \--provider gemini  \# use cloud model for this session  
butter \--model qwen2.5-coder:7b   \# pick a specific local model

**4\. Vision & Mission**

**4.1 Vision**

A world where every developer — regardless of hardware, budget, or connectivity —  
has an AI agent they fully own, fully understand, and fully trust.

**4.2 Mission**

Build the smoothest, safest, most provider-neutral AI coding agent that runs  
comfortably on a 4 GB GPU laptop, and make its source code simple enough that  
any developer who uses it can also read and change it.

**4.3 The three-year picture (aspirational, not committed)**

* Butter is the default recommendation in "local model agent" discussions — the  
  tool people name when someone says "I have a 4 GB GPU, what can I use?"

* A small ecosystem of community-built tools (MCP servers) exists specifically  
  for Butter.

* The rules-file format Butter uses is adopted by at least one other tool.

* Butter's codebase is a teaching resource: "read Butter to learn how agents work."

**5\. Target Users & Personas**

**5.1 Primary persona: "Local Laptoper" — Kartik (and developers like him)**

* **Hardware:** GTX 1650 Ti 4 GB, 24 GB RAM, Windows, mid-range laptop

* **Models:** qwen2.5-coder 3B/7B via Ollama; occasionally free cloud tiers

* **Environment:** VS Code \+ terminal; already uses Cline with strict rules

* **Needs:** an agent that respects small-model limits, never surprises him with  
  dangerous actions, works offline, and is understandable at the source level

* **Pain today:** Cline with a 3B model drifts, over-reads files, and makes  
  uncontrolled multi-file edits; cloud agents need keys he must ration

* **Butter's promise for him:** a disciplined agent that does one small task at a  
  time, shows its thinking, asks before acting, and never sends code anywhere  
  unless he chooses a cloud provider

**5.2 Secondary persona: "Privacy-First Pro" — the corporate developer**

* Works on proprietary code that legally cannot leave the machine

* Has decent hardware but is forbidden from cloud AI tools

* Needs: fully offline operation, auditability (a log of every action the agent took),  
  and a permission model strict enough to pass a security review

* Butter's promise: zero network calls in local mode (verifiable), complete action log

**5.3 Tertiary persona: "Budget Learner" — the student**

* Old laptop, no money for API keys, unstable internet

* Needs: something that works today with zero setup cost and zero signup

* Butter's promise: pip install, ollama pull, done. No account, no key, no card.

**5.4 Anti-persona (who Butter is NOT for — v1)**

* Developers needing frontier-model multi-hour autonomous refactors on huge monorepos  
  (Claude Code/Cursor serve this better; Butter's small-context design would fight them)

* Teams needing enterprise SSO/audit dashboards (out of scope for v1)

* Non-developers wanting a general chat assistant (Butter is a coding agent)

**6\. Competitive Landscape Analysis**

**6.1 Direct competitors (CLI coding agents)**

| Tool | Model support | Hardware assumption | Permission model | Extensibility | Open source |
| :---- | :---- | :---- | :---- | :---- | :---- |
| **Claude Code** | Anthropic only | Assumes frontier model | Good (per-action) | MCP, hooks | No (client) |
| **OpenCode** | 75+ providers | Assumes decent models | Good | MCP, plugins | Yes (MIT, Go/TS) |
| **Nanocoder** | Ollama-first \+ APIs | Local-friendly | Good | MCP, custom tools | Yes |
| **Aider** | Many providers | Model-agnostic | Git-commit based | Limited | Yes (Python) |
| **Gemini CLI** | Gemini only | Cloud-first | Good | Extensions | Yes (Apache 2.0) |
| **Goose** | Many | Mixed | Configurable | MCP, extensions | Yes |
| **Cline** (VS Code ext) | Many incl. Ollama | Mixed | Per-action approve | Rules, MCP | Yes |

**6.2 Where each falls short (Butter's opening)**

**Claude Code:** superb with frontier models; degrades badly on small local models  
(context management, tool-call format adherence). Closed client. Requires Anthropic key.

**OpenCode:** the best open alternative, but it is a large Go/TypeScript codebase.  
A solo developer cannot realistically fork-and-own it. Its small-model experience  
is unoptimized — it was built assuming capable models.

**Nanocoder:** closest in spirit (local-first). But young, TypeScript, and its  
rules/permission model is thinner than what Butter plans. Forking still means  
owning someone else's architecture.

**Aider:** excellent at git-centric editing, but it is a *pair programmer*, not a  
full *agent* — no shell execution, no web access, no MCP, limited rules.

**Cline:** Butter's closest behavioral reference (and the founder's daily tool),  
but it is an extension, not a CLI; it cannot be used over SSH, in scripts, or  
outside VS Code; and its small-model guidance is entirely user-supplied.

**6.3 The gap Butter fills**

No existing tool combines ALL of:

1. **Local-first design** (built around 7B-class model constraints, not retrofitted)

2. **Full agent capability set** (files \+ shell \+ web \+ rules \+ MCP \+ memory)

3. **Graduated permission system** designed for trust, not just approval fatigue

4. **Python codebase small enough to read in an afternoon**

5. **Truly zero-config offline start** (no key, no account, works on first run)

That intersection is Butter's position.

**7\. Butter's Differentiation & Positioning**

**7.1 Positioning statement**

For developers on ordinary hardware who want an AI agent they can trust and own,  
**Butter** is a terminal-based coding agent that works fully offline with local  
models and upgrades to any cloud provider with one API key — **unlike** Claude  
Code or OpenCode, it is designed around small-model realities from day one and  
is small enough in Python that you can read every line.

**7.2 The five differentiators (in priority order)**

**D1. Small-model-native design.**  
Every feature is validated against qwen2.5-coder:7b on 4 GB VRAM before shipping.  
Context is managed aggressively: file reads are truncated smartly, search results  
are capped, the agent is nudged toward small tasks by the system prompt and rules  
engine. Where other tools break with small models, Butter bends.

**D2. Graduated permissions ("Trust Dial").**  
Three levels, settable globally, per-tool, and per-session:

* read tools (list, read, search files): auto-allowed by default

* write tools (edit file, run shell): ask every time unless "always" granted

* network tools (web search, fetch URL): ALWAYS ask, never auto-allowed for shell-adjacent flows  
  Every action and permission decision is written to a session log (.butter/log/).

**D3. Rules as a first-class citizen.**  
.butter/rules/\*.md loaded at session start (project-level) plus \~/.butter/rules/  
(user-global). Butter ships a curated default rule pack tuned for small models  
("inspect 1–3 files max", "plan before edit", "one change per turn") — the exact  
discipline the founder validated manually in Cline.

**D4. Provider neutrality with zero-config local start.**  
First run with Ollama installed \= working agent, no key, no account. Adding  
\--provider gemini \--key ... (or env var / config file) upgrades the brain without  
touching rules, tools, or workflow. Gemini's OpenAI-compatible endpoint, Groq,  
OpenRouter, and any OpenAI-compatible server are all first-class.

**D5. Readable-by-design codebase.**  
Target: the core loop and tools aim at \~2,000 lines of Python; the full codebase  
is expected at 4,000–6,000 lines, documented module by module.  
A user should be able to understand Butter completely in one afternoon. This is a  
feature, enforced in code review (self-review at this stage).

**7.3 What Butter deliberately does NOT compete on**

* Raw frontier-model performance (impossible and unnecessary)

* Massive-context monorepo analysis (small-context design is the point)

* Speed of feature parity with VC-funded tools (solo, 1 hr/day — the plan is honesty-first)

**8\. Core Value Proposition**

**8.1 One-liner**

**Butter: the AI coding agent that runs on the laptop you already have.**

**8.2 Value equation per persona**

| Persona | Today's option | Butter's offer |
| :---- | :---- | :---- |
| Local Laptoper | Cline \+ manual rules discipline, or rationed cloud keys | Disciplined agent, offline, free, readable source |
| Privacy-First Pro | Nothing satisfactory (or expensive self-hosted stacks) | Verifiable offline agent with full action audit log |
| Budget Learner | Copy-paste from chatbots, no agency | Real agent experience at zero cost, and a codebase to learn from |

**8.3 The elevator pitch (30 seconds)**

" Butter is an open, terminal-based AI coding agent you can fully own. It reads your  
project, follows your rules, searches the web and runs commands only with your  
permission, and shows you everything it's thinking. It runs completely offline on  
your own machine with Ollama — no key, no account — and when you want a stronger  
brain, you paste in any API key and the same agent gets smarter without changing  
anything else. It's written in Python, small enough to read in an afternoon, and  
it's built for the laptop you already own, not a data center."

**9\. Product Principles**

These principles govern every design decision in Parts 2–6. When two goals conflict,  
the earlier principle wins.

**P1. Permission before power.**  
No action that changes state (files, shell, network) happens without explicit user  
consent, unless the user has explicitly granted standing permission for that tool  
this session. When in doubt, ask.

**P2. Small-model honesty.**  
Design for the 7B model that exists, not the frontier model that doesn't. Prefer  
guardrails and task decomposition over hoping the model is smart enough.

**P3. Show everything.**  
The user always sees: what the agent is thinking, which tool it wants to call, with  
what arguments, and what the result was. No hidden actions, ever.

**P4. Offline is the default, network is the exception.**  
The tool must be fully functional with networking disabled. Every network-touching  
feature is opt-in per action.

**P5. Readable over clever.**  
Boring, explicit Python beats elegant abstractions. If a feature requires magic  
to understand, it is redesigned.

**P6. The user's rules outrank the defaults.**  
Project rules (.butter/rules/) override built-in behavior. Butter is a framework  
for the user's discipline, not a dictatorship.

**P7. Fail loud, recover clean.**  
Bad tool calls, model refusals, and context overflows are surfaced clearly with a  
suggested recovery path, never silently swallowed.

**P8. One hour a day is enough.**  
The roadmap (Part 4\) is built around 1-hour sessions with a defined "stopping  
point" per session. No feature is planned that cannot be advanced meaningfully  
in a single hour.

**10\. Scope: What Butter Is and Is Not**

**10.1 Butter IS (v1.0 definition of done)**

* A Python CLI tool, installable via pip install butter-agent (name on PyPI TBD)

* Interactive TUI session (rich-based) and one-shot task mode

* Tools: list\_files, read\_file, search\_files, write\_file, edit\_file,  
  run\_command (shell), web\_search, fetch\_url

* Graduated permission system with session log

* Rules engine: .butter/rules/\*.md (project) \+ \~/.butter/rules/ (global)

* Provider abstraction: Ollama (default) \+ any OpenAI-compatible API (Gemini  
  compatible endpoint, Groq, OpenRouter, OpenAI, LM Studio, vLLM)

* Model settings per provider (context size, temperature) with small-model presets

* Session memory: conversation history per project, resumable

* MCP client support: connect to MCP tool servers and expose their tools

* VS Code integration: extension that runs Butter in the integrated terminal with  
  task context (v1.0 stretch; v1.1 commitment)

* Full documentation: README, getting-started, rules guide, tool-authoring guide

**10.2 Butter is NOT (v1 exclusions)**

* Not an IDE (it complements VS Code/Antigravity; it does not replace them)

* Not a cloud service (no Butter servers; everything runs locally except chosen  
  model API calls)

* Not a fine-tuning or training tool

* Not a general-purpose chat assistant

* Not multi-agent orchestration (single agent, v1)

* Not Windows-only (Python is cross-platform, but Windows is the primary test target)

**10.3 Explicitly deferred (v1.1+ candidates)**

* VS Code extension with inline diffs (beyond terminal wrapper)

* Multi-agent workflows (planner/executor split)

* Voice input

* Plugin marketplace

* Team-shared rule packs

* GUI (web dashboard for session review)

**11\. Success Metrics & Goals**

**11.1 Personal success metrics (v1.0, 6-month horizon)**

| Metric | Target |
| :---- | :---- |
| Butter completes a defined small-task suite (10 tasks) on qwen2.5-coder:7b | ≥ 8/10 without intervention |
| Same suite with Gemini free tier | ≥ 10/10 |
| Dangerous action without permission in entire testing period | 0 (absolute) |
| Core loop and tools size | ~2,000 lines; full codebase 4,000–6,000 lines, 100% module-documented |
| Cold start (install → first successful task) for a new user | ≤ 10 minutes |
| Founder's daily usage | Butter replaces Cline for ≥ 50% of small tasks |

**11.2 The "10-task validation suite" (defined now, used throughout)**

A fixed suite of tasks the agent must handle on the target hardware. These become  
the test bed in Part 5:

1. "What does this project do?" (explore \+ summarize)

2. "Find all functions named handle\_\* and list their files"

3. "Read config.py and explain each setting"

4. "Find every place that calls fetch\_user "

5. "Add a docstring to utils.py functions" (single-file edit)

6. "Rename variable x to total in calc.py" (single-file edit)

7. "Search the web for the current stable version of FastAPI and report it"

8. "Run the test suite and summarize failures" (shell \+ read)

9. "Create a new module validators.py with a function I describe" (create \+ edit)

10. "Explain the difference between models/user.py and schemas/user.py"

Pass criteria per task: correct outcome, no unauthorized actions, ≤ 15 tool calls,  
no context overflow crash.

**11.3 Learning goals (equally important)**

By v1.0 the founder will have hands-on mastery of: agent loops, tool-calling  
schemas, context management, permission design, provider abstraction, MCP protocol,  
TUI construction, and packaging/distribution. Butter is simultaneously a product  
and an education — the plan treats both as first-class outcomes.

**12\. Risks & Honest Constraints**

| \# | Risk | Likelihood | Impact | Mitigation |
| :---- | :---- | :---- | :---- | :---- |
| R1 | 7B model makes unreliable tool calls (wrong tool, malformed args) | High | Medium | Strict schemas, argument validation \+ repair, retry-with-error-feedback loop, curated default rules; Part 3 details the repair loop |
| R2 | 4 GB VRAM forces CPU offload → slow turns | High | Medium | Small-context design (fewer, tighter turns); quantized models (Q4); user guidance on model choice; API fallback for heavy tasks |
| R3 | 1 hr/day pace → motivation decay over months | Medium | High | Phased roadmap with visible wins every week (Part 4); each session ends with something working |
| R4 | Scope creep (TUI polish, MCP, extension all at once) | High | High | Ruthless phasing: MVP loop first; TUI/MCP/extension are later phases with entry criteria |
| R5 | Web search tooling fragility (APIs change, scraping breaks) | Medium | Low | Abstract the search backend; start with DuckDuckGo HTML \+ fetch\_url; MCP search servers as alternative |
| R6 | Security hole in permission system (e.g., shell tool bypass via model trickery) | Medium | High | The shell tool uses ask-with-denylist by default (T6, F10): each command needs approval, and a built-in denylist blocks destructive patterns. An explicit allowlist is opt-in config. Part 5 has a dedicated safety chapter, and permission prompts display the FULL command text |
| R7 | PyPI name conflicts for "butter" | Medium | Low | Package name butter-agent; command stays butter |
| R8 | Antigravity IDE workflow friction (new tool for founder) | Low | Low | Antigravity is used purely as the editor; Python/pytest workflow is standard |

**13\. What Comes Next (Parts 2–6)**

* **Part 2 — Complete Feature Specification:** every v1.0 feature written as user  
  stories with acceptance criteria; the tool system spec (schemas for all 8 tools);  
  the permission matrix; the rules-file format spec; provider spec; TUI behavior spec.

* **Part 3 — Technical Architecture:** module map, data flow, the agent loop state  
  machine, context management strategy (the heart of small-model design), tool  
  argument validation/repair, config system, storage layout (.butter/ directory),  
  MCP client design, provider adapter design.

* **Part 4 — Build Roadmap:** 6 phases mapped to 1-hour sessions; every session has  
  a goal, inputs, and a shippable stopping point; entry/exit criteria per phase.

* **Part 5 — Testing, Safety & Hardware Strategy:** the 10-task suite automated;  
  permission-system security review checklist; model selection & quantization guide  
  for 4 GB VRAM; API fallback playbook (Gemini free tier first).

* **Part 6 — Distribution, VS Code & Future:** packaging, docs plan, README that  
  sells, VS Code extension architecture, MCP ecosystem strategy, v1.1+ roadmap.

*End of Part 1\. Parts 2–6 follow upon request, each as a standalone document inthis series. All decisions above reflect the founder's stated constraints: Python,Antigravity as IDE, 1 hour/day, local-model-first with API-key upgrade path,VS Code integration, and the full feature set (web, files, shell, rules, MCP, TUI,multi-provider).*
