# BUTTER — Product Plan

**Part 4 of 6: Build Roadmap**

**Version:** 1.0 (Draft) \| **Date:** November 29, 2026 \| **Depends on:** Parts 1-3

**Assumptions:** 1 focused hour per day, Monday-Saturday (Sunday off). 90 working sessions across 7 phases (Phase 0-6). At the proposed pace, starting Monday, November 30, 2026, v1.0.0 ships around **March 13, 2027** — about 15 weeks. Every session is designed so that **something works at the end of the hour**, even if it is only a test or a small tool.

**Table of Contents**

1. How the Roadmap Works

2. The Rules of the Daily Hour

3. Phase 0: Setup and Foundations (6 sessions)

4. Phase 1: MVP — The Agent Loop with Read Tools (12 sessions)

5. Phase 2: Permissions, Editing, and Shell (14 sessions)

6. Phase 3: Rules, Providers, Config, Context (14 sessions)

7. Phase 4: Web Tools and Session Memory (12 sessions)

8. Phase 5: TUI and MCP (18 sessions)

9. Phase 6: Packaging, VS Code, Docs, Release (14 sessions)

9A. Phase 7: Small-Model Memory, llama.cpp Runtime, Self-Healing, Usage (23 sessions, Part 7)

9B. Phase 8: Optional Planner/Executor, Data-Flow Safety, Web Search (25 sessions, Part 8)

10. Milestones and Exit Gates

11. Slippage and Buffer Policy

12. What to Do When a Session Goes Wrong

**1\. How the Roadmap Works**

Each session entry has:

* **Goal:** the one thing this hour produces.

* **Done when:** the concrete, checkable stopping point.

Sessions are ordered so that dependencies flow downward: nothing in Phase N needs something from Phase N+1. Where a session depends on real-hardware behavior (the 7B model), it is marked **\[HW\]** — those sessions need the laptop free of memory-heavy apps and Ollama running.

**Exit gates.** Each phase ends with a gate: a short list of things that must be true before starting the next phase. If a gate fails, the first sessions of the next phase are replaced by gate-fixing sessions. Gates are the roadmap's quality control; skipping them is how solo projects die quietly.

**2\. The Rules of the Daily Hour**

1. **Start by reading yesterday's last commit message.** It states where you stopped.

2. **One goal per session.** If you finish early, write tests for what you just built — do not start the next session's goal.

3. **Commit at the end of every session**, with a message that says what works now (e.g., "read\_file tool: line ranges, binary detection, 200-line cap — tests pass").

4. **Never end with broken code.** If the goal is not reachable in the hour, cut scope until it is, and note the remainder in docs/backlog.md.

5. **Keep a session log** (docs/devlog.md): date, goal, what happened, open questions. Five minutes of writing saves an hour of re-remembering.

6. **Hardware sessions \[HW\]** need: Ollama running, browser and heavy apps closed, and a fixed timing measurement recorded in docs/benchmarks.md.

7. **If you miss days,** do not try to "catch up" by doubling. Just continue from where the log says. The buffer policy (Section 11\) absorbs misses.

**3\. Phase 0: Setup and Foundations**

**Goal:** a repo that installs, lints, tests, and runs a hello-world butter.  
**Duration:** 6 sessions. **Exit gate:** pip install \-e . works; butter \--version prints; pytest is green; a real Ollama call succeeds from Python.

| \# | Goal | Done when |
| :---- | :---- | :---- |
| 0.1 | Create repo, pyproject.toml, src layout, butter \--version entry point | pip install \-e . then butter \--version prints a version |
| 0.2 | Set up ruff, mypy, pytest; first passing test; CI-ready commands in README | pytest and ruff check are green |
| 0.3 | Antigravity IDE workflow: project rules for Butter itself, run/debug config | Debugger hits a breakpoint in cli.py |
| 0.4 | Core dataclasses: Message, ToolCall, ToolResult, Decision, Risk | Unit tests for construction and JSON round-trip |
| 0.5 | Fake provider \+ scripted-response helper (Part 3, Section 11.6) | A test replays a scripted 2-turn conversation |
| 0.6 | **\[HW\]** Hello-world Ollama call via the native adapter (no loop yet) | Real reply from qwen2.5-coder:7b; load time and tokens/sec recorded in [benchmarks.md](http://benchmarks.md) |

**Why this phase exists:** every later session leans on the fake provider, the dataclasses, and the tooling. One hour spent here saves days later. Session 0.6 also gives you your first real performance data point on the 1650 Ti.

**4\. Phase 1: MVP — The Agent Loop with Read Tools**

**Goal:** a working terminal agent that can explore a project using read-only tools.  
**Duration:** 12 sessions. **Exit gate:** validation-suite tasks 1-4 (explore, find functions, explain config, find usages) pass on the 7B model with zero unauthorized actions.

| \# | Goal | Done when |
| :---- | :---- | :---- |
| 1.1 | Workspace guard: resolve\_inside, PathEscape, traversal test corpus | Guard tests pass, including Windows path tricks |
| 1.2 | Tool base class, registry, JSON-schema-subset validator | A dummy tool registers; invalid args are rejected |
| 1.3 | list\_files tool: ignore rules, caps, truncation notice | 5,000-file folder returns 200 entries \+ notice |
| 1.4 | read\_file tool: line numbers, ranges, binary detection | 1,240-line file returns lines 1-200 \+ continuation hint |
| 1.5 | search\_files tool: text/regex/glob, 40-match cap | 10k-file search under 3 s |
| 1.6 | Executor pipeline: validate, guard, run, cap, catch-all | A crashing tool returns ok=False; session survives |
| 1.7 | Agent loop v1 against the fake provider: limits, failure counter | Loop tests: done, turn\_limit, stuck |
| 1.8 | **\[HW\]** Real Ollama adapter wired to the loop (streaming, tool calls) | 7B lists files and answers "what does this project do?" |
| 1.9 | Tool-call repair: JSON-string args, alias keys, type coercion | Malformed fake calls are repaired mechanically |
| 1.10 | Minimal CLI: interactive prompt, one-shot mode, Ctrl+C handling | butter "what does this project do?" works end to end |
| 1.11 | System prompt v1 \+ error-hint table (Part 3, Section 7.7) | Hints appear in tool errors; prompt under 600 tokens |
| 1.12 | **\[HW\]** Run validation tasks 1-4; record timings; fix the top failure | Results table in docs/benchmarks.md |

**The milestone feeling:** at the end of this phase you will type a question in a terminal and watch a local model explore your project with tools, asking permission for nothing because everything is read-only. That is the MVP, and everything after it is trust, power, and polish.

**5\. Phase 2: Permissions, Editing, and Shell**

**Goal:** Butter can change files and run commands — safely.  
**Duration:** 14 sessions. **Exit gate:** the 25-test adversarial safety list passes with zero unauthorized actions; edit and shell validation tasks pass.

| \# | Goal | Done when |
| :---- | :---- | :---- |
| 2.1 | Permission engine (pure logic): decision order, grants, modes | Table-driven tests cover every matrix cell from Part 2 |
| 2.2 | Permission prompt UI (rich panels) \+ executor integration | Prompt appears for a dummy write tool; \[n\] denies cleanly |
| 2.3 | Audit logger: session JSONL \+ readable log; key-masking test | Grepping logs for a planted fake key finds nothing |
| 2.4 | Backup store and index (pre-write copies) | Every write creates a restorable backup |
| 2.5 | write\_file tool with diff preview | Overwrite shows a real diff before approval |
| 2.6 | edit\_file tool: exact match, ambiguity errors | Ambiguous old\_text rejected without modifying the file |
| 2.7 | /undo command with diff confirmation | Edit then /undo restores the original |
| 2.8 | Sensitive-file blocking (.env, keys) with special prompt | Reading .env forces a warning even though reads are auto-allowed |
| 2.9 | run\_command: PowerShell, timeout, process-tree kill | 60 s timeout kills a sleeping command tree |
| 2.10 | Command denylist engine \+ dangerous-command corpus tests | Every corpus entry is blocked regardless of grants |
| 2.11 | Modes: plan / trusted / locked; per-mode tool filtering | Plan mode exposes only read tools to the model |
| 2.12 | Always-allow grants (per tool, per session) | \[a\] on edit\_file silences edit prompts only |
| 2.13 | Safety review day: 25 adversarial tests (traversal, injection text, huge outputs, unicode paths) | All 25 pass or are fixed |
| 2.14 | **\[HW\]** Validation tasks 5, 6, 8, 9 (edit, rename, run tests, create module) | At least 3 of 4 pass; failures filed |

**The milestone feeling:** you can now say "add a docstring to [utils.py](http://utils.py)" and watch Butter show you a diff, ask, apply it, and let you /undo it. This is the session where Butter becomes genuinely useful — and the phase where the permission system earns the product's trust story.

**6\. Phase 3: Rules, Providers, Config, Context**

**Goal:** configurable, provider-neutral, and able to survive long sessions.  
**Duration:** 14 sessions. **Exit gate:** the same task completes on local 7B and on Gemini free tier with identical rules; a long session compacts instead of crashing.

| \# | Goal | Done when |
| :---- | :---- | :---- |
| 3.1 | Config schema \+ layered loader (defaults, global, project, env, flags) | /config shows each value's source |
| 3.2 | Rules loader: discovery, front matter, precedence, budget report | /rules lists sources, sizes, and drops |
| 3.3 | Built-in default rule pack (the 8 small-model rules) | Rules render in correct precedence order |
| 3.4 | Cline compatibility: AGENTS.md and .clinerules/ loading | Your existing rules load with a banner note |
| 3.5 | Token estimator \+ calibration from provider usage; /context | /context prints the live budget table |
| 3.6 | Tool-result demotion \+ duplicate-read detection | Old results become stubs; prompt shrinks measurably |
| 3.7 | Compaction: model summary \+ mechanical fallback | Soak test crosses 70% and compacts cleanly |
| 3.8 | Presets (7B, 3B, generic cloud) \+ compact tool descriptions | Preset switch visibly changes prompt size |
| 3.9 | OpenAI-compatible adapter: streaming, fragment assembly, typed errors | Works against a local OpenAI-compatible endpoint |
| 3.10 | API key lookup (env, keyring, config) \+ masking | Key never appears in logs or \--verbose |
| 3.11 | **\[HW\]** Gemini free-tier integration: same task, same rules | Provider-parity test passes; results recorded |
| 3.12 | Mid-session switching (/provider, /model) \+ 429 backoff | History and grants survive the switch |
| 3.13 | \--offline and \--no-web enforcement | Offline \+ cloud provider exits with code 2 |
| 3.14 | **\[HW\]** Full 10-task suite minus web tasks; tune presets | 7B score recorded; top 3 failures filed |

**The milestone feeling:** paste a free Gemini key, run butter \--provider gemini, and the exact same agent, rules, and tools get a smarter brain. Then switch back to local for private work. This is the differentiator D4 from Part 1, made real.

**7\. Phase 4: Web Tools and Session Memory**

**Goal:** consented web access and continuity.  
**Duration:** 12 sessions. **Exit gate:** web validation task passes; resume works after a hard kill.

| \# | Goal | Done when |
| :---- | :---- | :---- |
| 4.1 | Search backend interface \+ one-evening backend experiment | Backend decision recorded as an ADR |
| 4.2 | web\_search tool with permission preview of the exact query | Query is shown before anything leaves the machine |
| 4.3 | fetch\_url: http(s) only, redirects, timeout, HTML-to-text | Readable text from 3 sample pages |
| 4.4 | Private-address / SSRF blocking tests | localhost, 10.x, 169.254.x are refused |
| 4.5 | UNTRUSTED content wrapper \+ local prompt-injection test pages | Injected instructions are not followed in tests |
| 4.6 | Domain grants for fetch\_url (never blanket network grants) | A grant applies to one domain only |
| 4.7 | Session persistence to JSONL \+ loader | Kill the process mid-task; the file stays valid |
| 4.8 | \--resume, /sessions, /clear | Resume restores the conversation |
| 4.9 | MEMORY.md \+ /remember | A fact persists across sessions |
| 4.10 | **\[HW\]** Web task suite (task 7 \+ 3 new web tasks) | Results documented with timings |
| 4.11 | Friendly error table (Part 2, Section 17\) implemented \+ tested | Every message exists with its recovery path |
| 4.12 | Buffer and cleanup day | Open bugs triaged into backlog |

**8\. Phase 5: TUI and MCP**

**Goal:** demo-quality interface and ecosystem extensibility.  
**Duration:** 18 sessions (the longest phase — it is mostly visual and integration work). **Exit gate:** a session you would record and show someone; one real MCP server used in a real task.

| \# | Goal | Done when |
| :---- | :---- | :---- |
| 5.1 | Event bus refactor: the loop emits events, prints are banned | All output flows through events |
| 5.2 | rich renderer: thinking panels, tool panels, risk colors | Screens match the Part 2 visual language |
| 5.3 | prompt\_toolkit input: history, multi-line, slash completion | Arrow history and Alt+Enter work on Windows |
| 5.4 | Spinner/elapsed-timer render thread | Timer visible during a slow 7B turn |
| 5.5 | Diff rendering (unified / side-by-side by width) | Edit previews readable at 80 and 160 columns |
| 5.6 | Collapsed results \+ /expand | Long results collapse to 15 lines |
| 5.7 | Status footer: tokens, mode, provider | Footer updates live |
| 5.8 | \--plain renderer \+ NO\_COLOR | Zero ANSI codes in plain mode |
| 5.9 | Slash command registry; implement the remaining commands | All 19 commands from Part 2 respond |
| 5.10 | MCP config parsing \+ background event-loop thread | Thread starts and stops cleanly |
| 5.11 | MCP stdio client: connect, list\_tools, convert to Butter tools | Sample server's tools appear in /tools |
| 5.12 | MCP call\_tool path: untrusted wrapper, timeout, caps | Sample call works with a permission prompt |
| 5.13 | MCP failure isolation \+ /mcp, /mcp restart | A crashing server never crashes Butter |
| 5.14 | Tool-budget (16) selector UI | Prompt appears when tools exceed 16 |
| 5.15 | **\[HW\]** Second real MCP server end-to-end | Used inside a real task |
| 5.16 | Performance pass with \--profile; fix top 3 hotspots | Part 3 Section 20 targets verified |
| 5.17 | **\[HW\]** Full 10-task suite on 7B and on Gemini | Scores recorded in [benchmarks.md](http://benchmarks.md) |
| 5.18 | Buffer day | Slippage absorbed |

**9\. Phase 6: Packaging, VS Code, Docs, Release**

**Goal:** Butter v1.0 that a stranger can install and use in 10 minutes.  
**Duration:** 14 sessions. **Exit gate:** a fresh Windows machine reaches a first successful task in under 10 minutes following only the README.

| \# | Goal | Done when |
| :---- | :---- | :---- |
| 6.1 | README v1: pitch, install, 5-minute quickstart, terminal recording | A friend follows it without help |
| 6.2 | Docs: rules guide, permissions guide, providers guide | Three pages written and linked |
| 6.3 | Docs: tool-authoring guide \+ MCP guide | The add-a-tool tutorial works end to end |
| 6.4 | Packaging: build wheel, pipx install test, verify butter-agent name on PyPI | Clean-venv install passes |
| 6.5 | Windows install script \+ troubleshooting page | Fresh Windows VM test passes |
| 6.6 | GitHub Actions CI (Windows \+ Linux) | Badge green |
| 6.7 | VS Code tasks.json integration \+ \--file / \--selection flags | "Explain current file" task works |
| 6.8 | VS Code extension skeleton (launches Butter in terminal) | Extension runs in the debug host |
| 6.9 | Extension: ask-about-selection, open-Butter-terminal, diff view for backups | Works on a sample project |
| 6.10 | Security review checklist run-through; fix findings | Checklist signed off in docs/security.md |
| 6.11 | **\[HW\]** Beta with 3 friends on different hardware | Issue list collected and prioritized |
| 6.12 | Fix top beta issues | Beta regressions closed |
| 6.13 | Release candidate: version bump, changelog, LICENSE, tag | v1.0.0-rc1 tagged |
| 6.14 | **Release v1.0.0** \+ launch post | Published |

**9A\. Phase 7: Small-Model Memory, llama.cpp Runtime, Self-Healing, Usage (Part 7)**

**Goal:** make multi-file tasks reliable on a 7B, give Butter real file-based memory, run local models through llama.cpp, and let Butter notice and recover from its own failures. No vector DB, no planner, no heavy new dependencies.  
**Duration:** 23 sessions. **Exit gate:** Task 11–13 pass, 25 Phase 2 + 8 new Phase 7 adversarial tests green, `butter reindex` lossless, `/undo --task` reverts created files, `llama-server` OOM/crash recovers, turn-1 prompt < 2,500 tokens.

| \# | Block | Goal |
| :---- | :---- | :---- |
| 7.1 | A: Memory | Markdown memory store: one file per fact in `.butter/memory/`, atomic writes, stable ids, 300-char limit, secret rejection |
| 7.2 | A: Memory | SQLite FTS5 index (rebuildable cache), hash-based reindex, corruption fallback, `butter reindex` |
| 7.3 | A: Memory | `memory` tool (`remember` / `recall` / `update` / `forget`), `/memory` and `/remember` commands, `MEMORY.md` migration |
| 7.4 | A: Memory | **\[HW\]** Auto-recall injection and the Memory zone (400-token cap, `--no-memory-inject`, untrusted label); measure turn-1 prompt |
| 7.5 | A: Memory | Memory hygiene: save rules, 3 saves per task, hit counters, `/memory prune`, 200-fact soft cap |
| 7.6 | B: Multi-file | Fuzzy `edit_file` fallback (three-stage matcher, ADR-6 revision) |
| 7.7 | B: Multi-file | **\[HW\]** `get_file_outline` tool (cheap repo map for `.py`/`.js`/`.ts`/`.tsx`/`.go`) |
| 7.8 | B: Multi-file | Post-edit syntax check with automatic rollback (`.py`, `.json`, `.toml`) |
| 7.9 | B: Multi-file | Mandatory stale-file guard (never overwrite a manual edit made in the editor) |
| 7.10 | B: Multi-file | Pinned task checklist (`.butter/current_plan.md`) that survives compaction |
| 7.11 | B: Multi-file | Task-scoped undo (`/undo --task`, including created files) |
| 7.12 | C: llama.cpp | `llama-server` manager and provider preset (start, health, stop, attach mode, orphan cleanup) |
| 7.13 | C: llama.cpp | Model registry (`.butter/models.toml`) and `butter model` commands (download with resume and SHA-256) |
| 7.14 | C: llama.cpp | **\[HW\]** 4 GB VRAM tuning (GPU layers, context, KV cache), tool-call self-test, OOM fallback; Ollama vs llama.cpp benchmark |
| 7.15 | D: Self-healing | Failure taxonomy and failure ledger (classified errors in JSONL, indexed) |
| 7.16 | D: Self-healing | Mechanical repair ladder and same-failure loop breaker (never crosses a safety boundary) |
| 7.17 | D: Self-healing | `butter doctor` and `/doctor`, `llama-server` crash recovery |
| 7.18 | E: Usage | Usage ledger, `/usage`, pricing config, budgets, footer line (local tokens counted at cost 0) |
| 7.19 | F: Integration | Editor-context bridge and Continue export (P2, may slide) |
| 7.20 | F: Integration | Plan contradiction fixes and ADR updates (docs only; includes new ADR-12 for the SQLite cache) |
| 7.21 | F: Integration | **\[HW\]** Validation Tasks 11-13 and the small-model capability matrix (runs R1-R5) |
| 7.22 | F: Integration | **\[HW\]** Soak and stress tests (memory at 300 facts, runtime kills, 33 adversarial tests) |
| 7.23 | F: Integration | Buffer, gate, tag `v1.1.0-alpha`, Part 8 go/reshape/defer checkpoint |

**9B\. Phase 8: Optional Planner/Executor, Data-Flow Safety, Web Search (Part 8)**

**Goal:** let users who opt in use a cloud model only for planning and review while the local worker does all editing, with every outbound byte previewable, every dollar capped, and measured proof it helps. Also adds self-hosted SearXNG web search and MCP search servers. Planner stays off by default until the Session 8.19 benchmark says otherwise.  
**Duration:** 25 sessions. **Exit gate:** 5-file refactor runs end to end, planner-off prompt snapshot byte-identical to Phase 7, outbound preview + audit + canary scan pass, 12 planner + 12 web/MCP adversarial tests green, budget caps enforced, SearXNG + MCP search within budget.

| \# | Block | Goal |
| :---- | :---- | :---- |
| 8.1 | A: Foundations | Planner provider role, per-project consent file, `/mode planner` command |
| 8.2 | A: Foundations | Outbound data guard (single choke point, sensitive-file and private-fact filters, payload preview, size/hash audit) |
| 8.3 | A: Foundations | Plan schema, mechanical validator, one repair retry |
| 8.4 | A: Foundations | Planner prompt builder with cache-friendly ordering (under 3,000 tokens for a 5-file task) |
| 8.5 | A: Foundations | Plan preview, edit, and approval (default: ask) |
| 8.6 | B: Execution | Per-tier instruction styles in presets (7B: one file per unit) |
| 8.7 | B: Execution | **\[HW\]** Executor loop for planned tasks (worker runs one unit at a time, under 60% of the window) |
| 8.8 | B: Execution | **\[HW\]** Review pass (per unit or final; reviewer never bypasses a permission prompt) |
| 8.9 | B: Execution | Escalation using the failure ledger (once per stuck unit) |
| 8.10 | B: Execution | Actor-tagged audit logging and final report |
| 8.11 | C: Cost & routing | Planner budget guard (per-call, per-task, daily, weekly caps; finish the unit, then continue solo) |
| 8.12 | C: Cost & routing | **\[HW\]** Mechanical routing for `auto` mode, accuracy logging, peak-hour warning |
| 8.13 | C: Cost & routing | Stage-level cost instrumentation (`usage --by-stage`, estimate vs actual) |
| 8.14 | D: Compatibility | Provider compatibility layer and capability probe (JSON mode, thinking, truncation) |
| 8.15 | D: Compatibility | **\[HW\]** Worker, runtime, and platform matrix; planner-off snapshot still byte-identical |
| 8.16 | E: Testing | Recorded fixtures, fake planner, failure-mode suite |
| 8.17 | E: Testing | Planner adversarial tests, crash, cancel, resume |
| 8.18 | E: Testing | **\[HW\]** End-to-end five-file validation (Tasks 14-15) |
| 8.19 | E: Testing | **\[HW\]** A/B cost and quality benchmark (solo vs planned); decision on defaults |
| 8.20 | F: Web & MCP | SearXNG search backend (scoped loopback client; `fetch_url` to loopback stays blocked) |
| 8.21 | F: Web & MCP | **\[HW\]** SearXNG setup assistant (`butter search setup/test`), doctor checks, port plan |
| 8.22 | F: Web & MCP | MCP search servers: network flag, tool allowlist, pinning, dedup, consent |
| 8.23 | F: Web & MCP | **\[HW\]** Web context discipline (result caps, per-task budgets, demotion to stubs) and the web failure ladder |
| 8.24 | F: Web & MCP | Web/MCP adversarial tests and Tasks 17-20 |
| 8.25 | G: Release | Docs, matrices, v1.1.0 release |

**10\. Milestones and Exit Gates (summary)**

| Milestone | After session | Date (proposed) | You can demo |
| :---- | :---- | :---- | :---- |
| M0: Foundations | 0.6 | Dec 5, 2026 | hello-world Ollama call from Butter's code |
| M1: **MVP agent** | 1.12 | Dec 19, 2026 | local model explores a project with read tools |
| M2: **Safe actor** | 2.14 | Jan 5, 2027 | diffs, permission prompts, shell with denylist, /undo |
| M3: **Any brain** | 3.14 | Jan 21, 2027 | same agent on local 7B and Gemini free tier |
| M4: **Web \+ memory** | 4.10 | Feb 2, 2027 | consented web search, resumable sessions |
| M5: **Product feel** | 5.17 | Feb 25, 2027 | full TUI, MCP servers, benchmarked |
| M6: **v1.0.0 release** | 6.14 | Mar 13, 2027 | installable, documented, VS Code-integrated |
| M7: **v1.1.0-alpha** | 7.23 | Post-v1.0 | file-based memory, llama.cpp runtime, self-healing, usage ledger |
| M8: **v1.1.0 release** | 8.25 | Post-v1.0 | optional planner/executor, outbound data guard, SearXNG & MCP search |

**11\. Slippage and Buffer Policy**

* **Built-in buffers:** 4 buffer days are already in the plan (4.12, 5.18, plus slack inside phases). Expect to use them.

* **Missed days:** skip them. Do not compress two goals into one hour — that is how quality dies. The end date slides one day per missed day; that is fine.

* **Hard slippage rule:** if a phase runs more than **5 sessions over** its budget, stop, re-scope the remaining sessions of that phase, and move anything non-essential to docs/backlog.md. The exit gate stays; the scope inside the phase shrinks.

* **Scope-cut order when behind** (cut from the bottom): TUI polish → MCP second server → extension stage 2 → docs depth → never cut: permission system, audit log, workspace guard, tests for safety code.

* **Motivation protocol:** if two sessions in a row feel like a grind, spend one session on whatever excites you (a demo GIF, a fun tool, the launch post draft). Momentum is a resource; the plan treats it as one.

**12\. What to Do When a Session Goes Wrong**

| Situation | Protocol |
| :---- | :---- |
| The 7B model behaves worse than expected | Record the failure in [benchmarks.md](http://benchmarks.md) with the exact prompt; check whether a rule, hint, or preset change fixes it; if not, file it and continue — the suite tracks regressions, not perfection |
| A design assumption breaks (e.g., repair cannot fix a common malformed call) | Write a short ADR, update the relevant Part 2/3 section, adjust the session goal |
| Ollama or a library changes behavior | Pin versions in pyproject.toml; add a regression test; note it in the devlog |
| You are stuck for 20+ minutes | Timebox: write the problem in the devlog, commit what works, stop. Fresh eyes tomorrow solve in 10 minutes what tonight cannot |
| Life happens for a week | The plan waits. Read the devlog's last entry, run the test suite, continue at the next session |

**13\. The First Session: Tomorrow**

Session 0.1, Monday, November 30, 2026, one hour:

1. (10 min) Create the GitHub repo butter, add .gitignore (Python), MIT LICENSE placeholder.

2. (20 min) pyproject.toml with src layout and a butter console script that prints a version; pip install \-e .; verify butter \--version.

3. (15 min) pytest with one trivial test; ruff check clean; commit.

4. (10 min) Write docs/devlog.md entry \#1 and paste the Part 1-4 documents into docs/plan/.

5. (5 min) Commit with the message: "Session 0.1: repo skeleton, butter \--version works."

That commit is the first of \~90. Say **"Part 5"** when you want the Testing, Safety & Hardware Strategy — the automated validation suite, the adversarial safety test list, the 4 GB VRAM model-tuning guide, and the API fallback playbook.

*End of Part 4\.*
