# BUTTER — Product Plan

**Part 3 of 6: Technical Architecture**

**Version:** 1.0 (Draft) \| **Date:** November 29, 2026 \| **Depends on:** Parts 1 and 2

**Decisions assumed from Part 2, Section 19 (the proposed defaults):**  
PowerShell is the default Windows shell; a no-key search backend ships first; git checkpoints are deferred to v1.1; no telemetry, ever; qwen2.5-coder:7b is the documented default model, 3b the low-memory option.

**Table of Contents**

1. Architecture Goals and Constraints

2. System Overview

3. Repository Layout

4. Module Specifications

5. Core Data Models

6. The Agent Loop State Machine

7. Context Management (the heart of small-model design)

8. Tool Framework Design

9. Tool Argument Validation and Repair

10. Permission Engine Design

11. Provider Adapter Design

12. Rules Loader Design

13. MCP Client Design

14. TUI Architecture

15. Configuration System

16. On-Disk Layout (.butter/)

17. Error Handling Strategy

18. Concurrency and Cancellation

19. Security Architecture

20. Performance Budget for 4 GB VRAM

21. Dependencies

22. Testing Architecture

23. Architecture Decision Records

24. Open Technical Questions

**1\. Architecture Goals and Constraints**

**Goals (ordered)**

1. **Readable:** the core loop and tools aim at \~2,000 lines, and the full codebase is expected at 4,000–6,000 lines; any module understandable in one sitting (Part 1, D5).

2. **Safe by construction:** permission checks and path confinement sit in ONE place that every tool call must pass through; no tool can bypass them.

3. **Provider-neutral:** the loop depends on an interface, never on Ollama or Gemini directly.

4. **Small-model-first:** context accounting, output caps, and repair loops are core features, not add-ons.

5. **Testable offline:** the entire loop can run against a scripted fake model with no network and no GPU.

6. **Extensible without core edits:** new tools, providers, and rules are added by registration.

**Hard constraints**

* Python 3.11+ (pattern matching, tomllib in the standard library for reading TOML).

* Runs on Windows (primary), macOS, Linux.

* 4 GB VRAM / 24 GB RAM target: Butter itself must idle under \~80 MB RAM and add negligible latency compared to model time.

* 1 developer, \~1 hour/day: every module must be buildable and testable in a handful of sessions.

**Non-goals (architecture level)**

No plugin runtime sandbox, no database server, no async framework sprawl beyond what MCP and streaming need.

**2\. System Overview**

                \+---------------------------------------------+  
                \|                 CLI / TUI                   \|  
                \|  (arg parsing, input, rendering, slash cmds)\|  
                \+----------------------+----------------------+  
                                       \|  
                                       v  
                \+----------------------+----------------------+  
                \|               Session Manager               \|  
                \|  (history, compaction, persistence, resume) \|  
                \+----------------------+----------------------+  
                                       \|  
                                       v  
   \+-----------+     \+-----------------+------------------+     \+-----------+  
   \|  Rules    \|----\>\|              Agent Loop            \|\<----\| Config    \|  
   \|  Loader   \|     \|  (state machine, limits, repair)   \|     \| Loader    \|  
   \+-----------+     \+---+-------------+-------------+----+     \+-----------+  
                         \|             \|             \|  
                         v             v             v  
                  \+------+----+  \+-----+------+  \+---+--------+  
                  \| Provider  \|  \| Permission \|  \|   Tool     \|  
                  \| Adapters  \|  \|  Engine    \|  \|  Registry  \|  
                  \+------+----+  \+-----+------+  \+---+--------+  
                         \|             \|             \|  
                         v             \|             v  
                 Ollama / OpenAI-      \|      \+------+------------------+  
                 compatible APIs       \|      \| Built-in tools (T1-T8)  \|  
                                       \|      \| MCP tools (adapted)     \|  
                                       \|      \+------+------------------+  
                                       \|             \|  
                                       v             v  
                               \+-------+-------------+-------+  
                               \|  Workspace Guard \+ Logger   \|  
                               \+-----------------------------+

**The one rule that keeps it safe**

Every tool call, built-in or MCP, goes through a single function: execute\_tool\_call(call), which performs in order: **validate arguments, confine paths, check permission, execute, cap output, log.** Tools never call each other and never skip these steps.

**3\. Repository Layout**

butter/  
  pyproject.toml  
  README.md  
  LICENSE  
  src/butter/  
    \_\_init\_\_.py  
    \_\_main\_\_.py            \# python \-m butter  
    cli.py                 \# argument parsing, entry point  
    app.py                 \# wires everything together (composition root)  
    agent/  
      loop.py              \# the state machine  
      prompts.py           \# system prompt assembly  
      repair.py            \# tool-call repair  
      limits.py            \# turn / call / output limits  
    context/  
      budget.py            \# token estimation and budgeting  
      compaction.py        \# history summarization  
      session.py           \# session object, persistence, resume  
    tools/  
      base.py              \# Tool dataclass, risk enum  
      registry.py          \# registration, lookup, tool budget  
      executor.py          \# execute\_tool\_call pipeline  
      fs\_read.py           \# list\_files, read\_file, search\_files  
      fs\_write.py          \# write\_file, edit\_file, backups  
      shell.py             \# run\_command, denylist  
      web.py               \# web\_search, fetch\_url  
      mcp\_adapter.py       \# MCP tool \-\> Butter tool  
    permissions/  
      engine.py            \# decisions, modes, grants  
      guard.py             \# workspace confinement, sensitive files  
      prompts.py           \# permission prompt rendering  
    providers/  
      base.py              \# Provider protocol, normalized types  
      ollama.py            \# native Ollama adapter  
      openai\_compat.py     \# Gemini/OpenAI/Groq/OpenRouter/custom  
      presets.py           \# per-model presets  
      keys.py              \# API key lookup  
    rules/  
      loader.py            \# discovery, precedence, front matter  
      defaults/            \# built-in rule pack (.md files)  
    mcp/  
      client.py            \# server lifecycle, list/call  
      config.py            \# mcp.toml parsing  
    ui/  
      tui.py               \# rich-based rendering  
      theme.py             \# colors per risk class  
      commands.py          \# slash command handlers  
      plain.py             \# \--plain renderer  
    config/  
      schema.py            \# dataclasses for config  
      loader.py            \# layered config merge  
    logging\_/  
      audit.py             \# session log and audit trail  
  tests/  
    unit/ integration/ fixtures/ fake\_model.py  
  docs/

Rule: **no module imports from ui/ except cli.py and app.py.** The loop emits events; the UI subscribes. This is what lets a future VS Code extension or butter serve reuse the core.

**4\. Module Specifications**

**4.1 [cli.py](http://cli.py)**

Parses flags, resolves the workspace root, builds the app, and chooses interactive vs. one-shot mode. Returns exit codes (0 success, 1 task failed or denied, 2 configuration or offline-policy refusal).

**4.2 [app.py](http://app.py) (composition root)**

Constructs, in order: config, logger, workspace guard, permission engine, rules loader, provider, tool registry (built-in then MCP), session, agent loop, UI. This is the only place where concrete classes are chosen; everything else receives interfaces. Dependency injection by constructor arguments, no framework.

**4.3 agent/loop.py**

Owns the state machine (Section 6). Emits events: thinking\_delta, tool\_requested, permission\_needed, tool\_result, turn\_finished, task\_finished, error. Has no print statements.

**4.4 context/\***

Counts and controls what goes into the model's window (Section 7).

**4.5 tools/\***

Tool definitions and the single execution pipeline (Sections 8-9).

**4.6 permissions/\***

Pure decision logic plus path confinement (Section 10). The engine does not print or read input; it returns a decision object and the UI asks the human when needed.

**4.7 providers/\***

Adapters normalizing every backend into Butter's message and tool-call types (Section 11).

**4.8 rules/*, mcp/*, config/*, ui/*, logging\_/\***

Sections 12-16.

**5\. Core Data Models**

All models are plain dataclasses (typed, frozen where possible). No heavy validation framework in the core.

from dataclasses import dataclass, field  
from enum import Enum  
from typing import Any, Literal

class Risk(str, Enum):  
    READ \= "read"  
    WRITE \= "write"  
    EXEC \= "exec"  
    NETWORK \= "network"  
    MCP \= "mcp"

@dataclass(frozen=True)  
class ToolCall:  
    id: str                      \# provider id or generated uuid  
    name: str  
    arguments: dict\[str, Any\]

@dataclass  
class Message:  
    role: Literal\["system", "user", "assistant", "tool"\]  
    content: str \= ""  
    tool\_calls: list\[ToolCall\] \= field(default\_factory=list)  
    tool\_call\_id: str \| None \= None      \# for role \== "tool"  
    tool\_name: str \| None \= None  
    meta: dict\[str, Any\] \= field(default\_factory=dict)   \# timestamps, token estimates

@dataclass  
class ToolResult:  
    ok: bool  
    output: str                  \# already capped  
    truncated\_from: int \| None \= None  
    changed\_files: list\[str\] \= field(default\_factory=list)

@dataclass(frozen=True)  
class Decision:  
    allowed: bool  
    reason: str                  \# "auto-read", "user-yes", "standing-rule", "denied-by-user", "blocked-denylist"  
    remember: bool \= False       \# user chose "always"

**Why dataclasses and not Pydantic**

Dependency weight and readability. Argument validation uses a small JSON-Schema-subset validator (Section 9), because the tool schemas are already JSON Schema and are what the model sees.

**6\. The Agent Loop State Machine**

**States**

IDLE \-\> BUILD\_PROMPT \-\> CALL\_MODEL \-\> PARSE\_RESPONSE  
PARSE\_RESPONSE \-\> DONE                     (no tool calls)  
PARSE\_RESPONSE \-\> VALIDATE\_CALLS           (has tool calls)  
VALIDATE\_CALLS \-\> REPAIR \-\> VALIDATE\_CALLS (invalid, attempts left)  
VALIDATE\_CALLS \-\> EXECUTE\_CALLS            (valid)  
EXECUTE\_CALLS  \-\> APPEND\_RESULTS \-\> CHECK\_LIMITS  
CHECK\_LIMITS   \-\> BUILD\_PROMPT             (continue)  
CHECK\_LIMITS   \-\> STOPPED                  (turn limit / failure limit / cancelled)

**Pseudocode (the whole loop, \~60 lines in real code)**

def run\_task(self, user\_text):  
    self.session.add\_user(user\_text)  
    stats \= TaskStats()  
    consecutive\_failures \= 0

    for turn in range(1, self.limits.max\_turns \+ 1):  
        if self.cancel.is\_set():  
            return self.finish("cancelled", stats)

        prompt \= self.build\_prompt()                     \# system \+ rules \+ history \+ tools  
        self.context.ensure\_fits(prompt)                 \# compact if needed

        response \= self.provider.chat(prompt.messages, prompt.tools,  
                                      on\_delta=self.emit\_thinking)  
        self.session.add(response.message)  
        stats.turns \= turn

        if not response.message.tool\_calls:  
            return self.finish("done", stats)

        calls \= response.message.tool\_calls\[: self.limits.max\_calls\_per\_turn\]  
        for call in calls:  
            result \= self.executor.run(call)             \# validate, guard, permit, run, cap, log  
            self.session.add\_tool\_result(call, result)  
            consecutive\_failures \= 0 if result.ok else consecutive\_failures \+ 1  
            stats.record(call, result)  
            if consecutive\_failures \>= self.limits.max\_failures:  
                return self.finish("stuck", stats)

    return self.finish("turn\_limit", stats)

**Key behaviors**

* **Extra tool calls beyond the per-turn limit are dropped** with a synthetic tool message: "Only 4 tool calls are allowed per turn; call the rest next turn." Small models often fire many calls at once.

* **A "denied by user" result does not count as a failure** (it is a decision, not an error), but three denials in a row ends the task and asks the user what they want.

* **Streaming:** the provider adapter calls on\_delta for text tokens; tool calls are assembled from stream chunks and only emitted once complete.

* **Cancellation:** cancel is a threading.Event checked between turns and passed into the provider call so streaming can abort promptly.

* **Parallel calls:** executed sequentially in v1.0 (simplicity, deterministic permission prompts).

**Finish reasons and user messages**

| Reason | Exit code (one-shot) | Message |
| :---- | :---- | :---- |
| done | 0 | summary line |
| cancelled | 1 | "Cancelled." |
| stuck | 1 | "Stopped after 3 failed tool calls. Last error: ..." |
| turn\_limit | 1 | "Reached the 12-turn limit. Say 'continue' to keep going." |
| denied | 1 | "You denied the requested action." |

**7\. Context Management (the heart of small-model design)**

This is where Butter earns its identity. A 7B model on a 4 GB GPU is usually run with an 4K-8K token context; every token is precious, and the model's quality drops long before the window is full.

**7.1 The token budget**

For a configured window W (e.g., 8,192 for the 7B preset), the prompt is divided into reserved zones:

| Zone | Share of W (default) | Contents |
| :---- | :---- | :---- |
| System prompt | up to 10% | identity, behavior contract, safety statement |
| Rules | up to \~18% (cap 1,500 tokens) | built-in \+ global \+ project \+ session rules, project memory |
| Tool definitions | up to 12% | compact JSON schemas for enabled tools |
| Output reserve | 15% | space for the model's reply |
| Conversation history | remainder (\~45%) | messages and tool results |

/context prints this table with live numbers.

**7.2 Token estimation**

No tokenizer dependency by default: estimate tokens \~ len(text) / 3.5 for code-heavy text, and calibrate after each call using the provider's reported usage when available (Ollama returns prompt and eval counts; OpenAI-compatible APIs return usage). The estimator keeps a rolling correction factor per model. Overestimating slightly is the safe direction.

**7.3 Tool-output discipline (cheapest wins first)**

1. Every tool has a hard output cap (Part 2).

2. Tool results older than N turns (default 4\) are **demoted**: replaced in the prompt with a one-line stub like \[read\_file src/app.py lines 1-200: 3,100 chars, omitted from context; call again if needed\]. The full text stays in the session log.

3. Duplicate reads of the same range within a session are detected; the second result is returned as "unchanged since your last read" when the file's mtime and content hash have not changed.

**7.4 Compaction algorithm**

Trigger: estimated history tokens exceed 70% of the history zone.

1. Keep: the system prompt, rules, the first user message of the task, and the most recent K turns verbatim (default K \= 4).

2. Summarize everything between into a **memory note** by asking the model itself with a fixed prompt: "Summarize the work so far in at most 150 words: goal, files touched, decisions made, what remains."

3. Replace the summarized messages with one system\-role note labeled \[Conversation summary\].

4. If the summarization call fails or returns garbage, fall back to **mechanical compaction**: drop oldest tool results first, then oldest assistant text, keeping a list of files touched.

5. Emit a UI notice: "Compacted 14 turns into a summary."

**7.5 Lazy rules (applies\_to)**

A rule with applies\_to globs is injected only after the session has touched a matching file (read, edited, or listed). The loader keeps a set of "touched paths" and re-renders the rules zone each turn. This saves context for projects with language-specific rules.

**7.6 Compact tool descriptions**

Each tool carries two descriptions: description (full) and description\_short. The provider preset chooses which to send. With the 3B/7B presets, only short descriptions go out, and parameter descriptions are trimmed to the essentials.

**7.7 Small-model guardrail injections**

After tool errors, the loop appends a short **hint** message inside the tool result (not as a separate message), for example: "Hint: read the file first, then retry edit\_file with exact text." These hints are table-driven (error code to hint), cost \~20 tokens, and measurably help small models recover.

**8\. Tool Framework Design**

**8.1 The Tool definition**

@dataclass  
class Tool:  
    name: str  
    description: str  
    description\_short: str  
    parameters: dict                  \# JSON Schema (object)  
    risk: Risk  
    run: Callable\[\[dict, ToolContext\], ToolResult\]  
    preview: Callable\[\[dict, ToolContext\], str\]    \# what will happen, for the permission prompt  
    max\_output\_chars: int \= 6000  
    enabled\_in\_modes: set\[str\] \= field(default\_factory=lambda: {"ask", "trusted", "locked"})

ToolContext carries the workspace guard, config, logger, and a read-only view of session state (e.g., touched paths). Tools never import the UI.

**8.2 Registration**

registry.register(Tool(name="read\_file", ..., risk=Risk.READ, run=read\_file\_impl, preview=read\_preview))

The registry offers for\_model(mode, offline) which returns only the tools allowed in the current mode (plan mode: read-only tools; offline mode: no network tools). **Tools the model cannot call are never shown to it.**

**8.3 The execution pipeline (tools/executor.py)**

run(call):  
  1\. lookup tool            \-\> unknown? return error listing valid names  
  2\. validate arguments     \-\> invalid? try repair (Section 9), else error  
  3\. guard paths            \-\> outside workspace / sensitive? error or special prompt  
  4\. permission decision    \-\> engine.decide(tool, args)  (asks the human if needed)  
  5\. execute with timeout   \-\> catch all exceptions into ToolResult(ok=False)  
  6\. cap output             \-\> truncate with notice  
  7\. audit log              \-\> arguments, decision, result summary  
  8\. return ToolResult

A single try/except wraps step 5 so a buggy tool can never crash the session.

**8.4 Tool budget (16-tool rule)**

registry.finalize() counts enabled tools; above 16 it asks the UI to let the user toggle MCP tools, persisting the choice in the project's mcp.toml. Built-in tools are never auto-dropped.

**8.5 Backups**

\`fs\_write.py\` owns a \`BackupStore\`: before any write or edit it copies the original to \`.butter/backups/\<session\>/\<n\>-\<relpath\>\` and records an entry in an index. \`/undo\` pops the latest entry and restores it, with a confirmation showing a diff.

**9\. Tool Argument Validation and Repair**

Small models produce predictable argument mistakes. Handle them mechanically before bothering the model.

**9.1 Validation**

A minimal validator supports the JSON Schema subset Butter actually uses: type, required, enum, minimum, maximum, default, nested object and array of simple types. Unknown extra arguments are dropped with a note.

**9.2 Automatic repair (no extra model call)**

| Symptom | Repair |
| :---- | :---- |
| Arguments arrive as a JSON string instead of an object | json.loads |
| Numbers as strings ("200") | coerce to int/float per schema |
| Booleans as "true"/"false" strings | coerce |
| Wrong key name with an obvious alias (file, filepath, filename for path) | alias map per tool |
| Missing optional args | apply defaults |
| Arguments wrapped in a stray object like {"parameters": {...}} | unwrap |
| Path with surrounding quotes or trailing spaces | strip |

**9.3 Tool call in text (fallback parser)**

Some small models write the call as text (a JSON blob or a fenced block) instead of using the structured field. If a response has no structured tool calls but contains a JSON object whose name matches a known tool and whose arguments validate, Butter treats it as a call. This parser is strict and only active when the provider capabilities say tool\_calling \= "unreliable" (set by presets for small models).

**9.4 Repair via the model (last resort)**

If mechanical repair fails, return a precise error to the model naming the tool, the bad argument, the expected type, and one valid example. This counts toward the 3-failure limit.

**10\. Permission Engine Design**

**10.1 Inputs and outputs**

class PermissionEngine:  
    def decide(self, tool: Tool, args: dict, ctx) \-\> Decision \| NeedsAsk:  
        ...

The engine returns either a final Decision (auto-allowed or blocked) or NeedsAsk(preview, options), which the executor hands to the UI. The UI returns the human's choice; the executor then calls engine.record(choice). The engine itself is pure logic, so it is fully unit-testable without a terminal.

**10.2 Decision order (first match wins)**

1. **Hard blocks:** denylist hit, path outside workspace, blocked address. Result: blocked, no prompt.

2. **Mode filter:** plan mode and a non-read tool: blocked.

3. **Sensitive-file check:** read/write of .env, keys, credentials: force prompt with warning, regardless of grants.

4. **Network rule:** network tools always prompt (domain grants allowed for fetch\_url only).

5. **Standing config rules:** allowed\_command\_prefixes match for run\_command: allow and log "standing-rule".

6. **Session grants:** user previously pressed \[a\] for this tool: allow.

7. **Mode defaults:** read auto-allow in ask/trusted; writes auto-allow in trusted; otherwise prompt.

**10.3 Grants**

grants: dict\[tool\_name, Grant\] held in memory for the session. Network grants are keyed by domain. Nothing about grants is persisted.

**10.4 The workspace guard (permissions/guard.py)**

def resolve\_inside(self, user\_path: str) \-\> Path:  
    p \= (self.root / user\_path).resolve()          \# resolves .. and symlinks  
    if not p.is\_relative\_to(self.root):            \# Python 3.9+  
        raise PathEscape(user\_path)  
    return p

* Resolution happens **before** the permission prompt, so a prompt can never show a path that is secretly somewhere else.

* On Windows, comparison is case-insensitive and handles drive letters and UNC paths; both are covered by unit tests with traversal tricks (..\\\\, mixed slashes, 8.3 short names, junctions).

* Sensitive-file matching uses glob patterns from config (block\_sensitive\_files \= true).

**10.5 Command denylist engine (tools/shell.py)**

Pattern-based, applied to the normalized command string before the prompt. Categories: destructive deletes of roots/home/system paths, disk/partition tools, registry bulk edits, shutdown/restart, pipe-to-shell downloads, credential exfiltration patterns. The user can add patterns; they cannot remove built-in ones in v1.0. Part 5 explains honestly that a denylist is a safety net, not a sandbox: the full-command preview and human approval are the primary control.

**11\. Provider Adapter Design**

**11.1 The protocol**

class Provider(Protocol):  
    name: str  
    def chat(self, messages: list\[Message\], tools: list\[ToolSpec\],  
             on\_delta: Callable\[\[str\], None\] \| None, cancel: threading.Event) \-\> ChatResponse: ...  
    def list\_models(self) \-\> list\[str\]: ...  
    def capabilities(self) \-\> Capabilities: ...

@dataclass  
class ChatResponse:  
    message: Message                 \# assistant message, tool\_calls normalized  
    usage: Usage \| None              \# prompt/completion tokens if known  
    finish\_reason: str

@dataclass  
class Capabilities:  
    tool\_calling: Literal\["native", "unreliable", "none"\]  
    streaming: bool  
    max\_context: int  
    supports\_system\_role: bool \= True

**11.2 Ollama adapter (native API)**

* Uses the official ollama Python package's chat() with tools=\[...\] and stream=True.

* Passes options from the preset: num\_ctx, temperature, num\_predict, and keep\_alive from config (so the model stays loaded between turns, which removes the repeated 30-90 s load on your hardware).

* Normalizes message.tool\_calls\[\*\].function.{name, arguments} into ToolCall.

* Detects "model not found" and "connection refused" and raises typed errors for the friendly messages in Part 2, Section 17\.

* Reads prompt/eval counts for the token calibrator.

**11.3 OpenAI-compatible adapter**

* Uses the openai Python package with base\_url and api\_key (Gemini, OpenAI, Groq, OpenRouter, LM Studio, vLLM all share this path) \[web:139\]\[web:152\].

* Streaming tool calls arrive as partial argument fragments; the adapter accumulates fragments per call index and parses JSON when the stream ends.

* Normalizes finish reasons, handles 401 (bad key), 429 (rate limit with exponential backoff and jitter, 3 tries), and 5xx (retry once).

* Per-provider quirks live in presets.py (for example, which providers need the system role merged into the first user message).

**11.4 Why two adapters instead of routing local models through the compatible endpoint**

Ollama documents an OpenAI-compatible endpoint \[web:140\], but third-party sources disagree about how complete its tool support is \[web:151\]. The native adapter removes that uncertainty for the default path, and gives access to Ollama-specific options (num\_ctx, keep\_alive) that matter on 4 GB VRAM. The compatible adapter can still target Ollama if the user wants (type \= "openai" with the local /v1 URL), which doubles as a regression test for both paths.

**11.5 Presets**

PRESETS \= {  
  "qwen2.5-coder:7b": Preset(num\_ctx=8192, temperature=0.2, max\_output=1024,  
                             tool\_calling="native", short\_descriptions=True, keep\_alive="10m"),  
  "qwen2.5-coder:3b": Preset(num\_ctx=6144, temperature=0.2, max\_output=768,  
                             tool\_calling="unreliable", short\_descriptions=True),  
  "default-cloud":    Preset(num\_ctx=32000, temperature=0.3, max\_output=4096,  
                             tool\_calling="native", short\_descriptions=False),  
}

Preset lookup is by exact model name, then by family prefix, then falls back to a conservative generic preset. These are starting points that Part 5's tuning pass will refine.

**11.6 Fake provider (for tests)**

tests/fake\_model.py implements Provider and replays a scripted list of responses (including malformed tool calls). All loop, repair, permission, and compaction tests use it. No network, no GPU, deterministic.

**12\. Rules Loader Design**

**12.1 Discovery**

sources (in precedence order, lowest to highest):  
  1\. package defaults:   butter/rules/defaults/\*.md  
  2\. global:             \~/.butter/rules/\*.md  
  3\. compat (only if no .butter/rules/): AGENTS.md, then .clinerules/ (file or folder)  
  4\. project:            \<workspace\>/.butter/rules/\*.md  
  5\. session:            /rule \<text\>

**12.2 Parsing**

* Optional YAML-like front matter between \--- lines, parsed with a tiny hand-written parser limited to key: value and inline lists (no YAML dependency).

* Body is markdown text, passed to the model as-is under a header \#\# Rules from \<source\>.

* Files are sorted by priority then filename. Higher-precedence sources are rendered later.

**12.3 Rendering**

render(touched\_paths) \-\> (text, report): filters by applies\_to, enforces the rules budget by dropping lowest-priority conditional rules first, and returns a report (what was included, dropped, token estimates) used by /rules and the startup banner.

**12.4 Caching**

Files are re-read when their mtime changes, so editing a rule file mid-session takes effect on the next turn with no restart.

**13\. MCP Client Design**

**13.1 Why a dedicated thread**

The official MCP Python SDK is asyncio-based and exposes list\_tools() and call\_tool() on a client session \[web:143\]\[web:148\]. Butter's core is synchronous for readability. The MCP module therefore runs **one background event-loop thread**; synchronous code calls it through asyncio.run\_coroutine\_threadsafe(...).result(timeout). This isolates async complexity in a single file.

**13.2 Lifecycle**

startup:  
  for each server in mcp.toml:  
      start background task: spawn process (stdio) or connect (HTTP)  
      initialize session \-\> list\_tools()  
      convert each tool via mcp\_adapter \-\> Tool(risk=MCP, name="server\_\_tool")  
      mark healthy / failed  
shutdown:  
  close sessions, terminate subprocesses (kill tree on Windows)

Servers start in parallel with a 10-second startup timeout each; failures are reported and skipped.

**13.3 Adapter**

* The MCP tool's input\_schema becomes parameters directly.

* description\_short is the first sentence of the MCP description.

* run calls call\_tool(name, arguments); the result's text content parts are joined, is\_error maps to ok=False \[web:143\].

* The text is wrapped in the UNTRUSTED CONTENT delimiter before it enters the history.

* preview shows server, tool, and the arguments as JSON.

**13.4 Safety**

* Environment variables for a server are expanded from the user's environment only for names explicitly listed in mcp.toml; the full environment is not passed through.

* Tools listed in read\_only\_tools are classed read for permission purposes; everything else stays mcp (prompt each time).

* A per-call timeout (default 60 s) and output cap (default 6,000 chars) apply exactly as for built-in tools.

**14\. TUI Architecture**

**14.1 Event-driven rendering**

The loop emits typed events through a simple EventBus (a list of callbacks). The ui/tui.py renderer subscribes and draws; ui/plain.py subscribes and prints plain text; tests subscribe and record. The loop never calls print.

@dataclass  
class Event: ...  
class ThinkingDelta(Event): text: str  
class ToolRequested(Event): call: ToolCall; tool: Tool  
class PermissionNeeded(Event): preview: str; risk: Risk; reply: Queue  
class ToolFinished(Event): call: ToolCall; result: ToolResult  
class TaskFinished(Event): reason: str; stats: TaskStats

**14.2 Implementation choice for v1.0**

* rich for panels, syntax highlighting, diffs, spinners, and Live streaming regions.

* prompt\_toolkit for the input line (history, multi-line, completion for slash commands). Using prompt\_toolkit instead of bare input() gives arrow-key history, Alt+Enter newlines, and Windows console compatibility.

* A full-screen textual layout is an optional future iteration; the event architecture means it can replace the renderer without touching the core.

**14.3 Spinner and liveness**

A render thread updates a spinner with elapsed time every 100 ms while the provider call is in flight, independent of token arrival. This is the "is it stuck?" fix.

**14.4 Permission prompts in the TUI**

PermissionNeeded carries a reply queue. The renderer shows the panel, reads one key via prompt\_toolkit, and puts the choice on the queue; the executor blocks on it. A 10-minute inactivity timeout counts as a denial.

**15\. Configuration System**

**15.1 Layers and merge**

Dataclass defaults, then global TOML, then project TOML, then environment variables, then CLI flags. Merging is deep for tables and replacement for lists. Reading TOML uses the standard library tomllib; writing (for /provider key storage and MCP toggles) uses a small writer module or tomli-w.

**15.2 Provenance tracking**

Each resolved value stores its source layer, which powers /config. Implementation: merge into a dict\[str, tuple\[value, source\]\] before building the typed config.

**15.3 Validation**

Unknown keys produce warnings with the file and line (using tomllib error positions for syntax errors, and a key-path check for unknown keys). Wrong types produce errors naming the key and expected type.

**15.4 Secrets**

API keys resolve through providers/keys.py: environment variable, then the OS keyring (optional dependency keyring), then the config file. The config loader masks any key-like field when displaying.

**16\. On-Disk Layout (.butter/)**

\~/.butter/                         \# user-global  
  config.toml  
  mcp.toml  
  rules/\*.md  
  keys (optional, restricted permissions; prefer env/keyring)

\<workspace\>/.butter/               \# project (auto-created, auto-gitignored)  
  .gitignore                       \# contains "\*"  
  config.toml                      \# optional overrides  
  mcp.toml                         \# optional MCP servers  
  rules/\*.md                       \# project rules  
  memory/\<id\>-\<slug\>.md          \# TRUTH: one markdown file per fact  
  memory/.next_id                  \# next fact id  
  current_plan.md                  \# pinned task checklist (never summarized)  
  editor-context.json              \# written by the VS Code extension (7.19)  
  index.db                         \# DERIVED: FTS5 facts and files index (rebuildable)  
  sessions/\<id\>.jsonl              \# machine-readable history  
  log/\<timestamp\>.log              \# human-readable audit log  
  backups/\<session\>/\<n\>-\<relpath\>  \# pre-write copies  
  backups/index.json               \# undo stack  
  failures.jsonl                   \# failure ledger for doctor and the repair ladder

\~/.butter/                         \# user-global, Phase 7 additions  
  usage.jsonl                      \# TRUTH: append-only usage events  
  usage.db                         \# DERIVED: usage index (rebuildable with butter reindex)  
  models.toml                      \# TRUTH: model registry (hand-editable)  
  runtime.json                     \# pid and port of a managed llama-server

\<workspace\>/.continue/rules/        \# Continue folder (only with butter memory export --continue)  
  butter-memory.md                 \# generated snapshot of stable facts; one-way

**Retention**

Keep the last 30 sessions/logs; backups older than 14 days and not referenced by the undo stack are pruned at startup. Pruning is logged.

**Session file format (one JSON object per line)**

{"t": "2026-11-29T18:20:11", "type": "user", "content": "..."}  
{"t": "...", "type": "assistant", "content": "...", "tool\_calls": \[{"id": "...", "name": "read\_file", "arguments": {...}}\]}  
{"t": "...", "type": "permission", "tool": "edit\_file", "decision": "user-yes", "remember": false}  
{"t": "...", "type": "tool", "tool": "read\_file", "ok": true, "chars": 3100, "truncated\_from": null}

Append-only, so a crash never corrupts earlier history.

**17\. Error Handling Strategy**

**17.1 Typed exceptions**

ButterError  
  ConfigError  
  ProviderError  
    ProviderUnavailable   (Ollama not running, network down)  
    ModelNotFound  
    AuthError             (401/403)  
    RateLimited  
    ContextOverflow  
  ToolError  
    InvalidArguments  
    PathEscape  
    BlockedByPolicy  
    ToolTimeout

**17.2 Where errors are caught**

* **Tools:** all exceptions inside run become ToolResult(ok=False, output=\<message\>) at the executor boundary.

* **Provider:** adapter converts library exceptions into typed errors; the loop handles RateLimited (backoff), ContextOverflow (force compaction then retry once), and stops on AuthError/ProviderUnavailable with the friendly message.

* **Top level:** cli.py catches ButterError and prints the message; unexpected exceptions print a short message plus the path of a crash report file written to .butter/log/. Stack traces are never shown by default (\--verbose shows them).

**17.3 Never-swallow rule**

Every except either re-raises as a typed error, converts to a ToolResult, or logs at WARNING with context. Bare except: pass is banned by a lint rule.

**18\. Concurrency and Cancellation**

* Main thread: input and rendering.

* Worker thread: runs the agent loop for the current task (so Ctrl+C and the spinner stay responsive).

* Render thread: spinner updates.

* MCP thread: asyncio event loop (Section 13).

* Shell commands: subprocess.Popen with its own process group (Windows: CREATE\_NEW\_PROCESS\_GROUP); on timeout or cancel, the process tree is terminated (using taskkill /T /F on Windows, process-group kill elsewhere).

* Cancellation: a single threading.Event per task; checked between turns, between tool calls, inside long searches (every N files), and by the provider's streaming loop.

* No shared mutable state except the session object, which is only mutated by the worker thread; the UI reads via events.

**19\. Security Architecture**

**19.1 Threat model (what Butter defends against)**

| Threat | Example | Primary defense |
| :---- | :---- | :---- |
| Model makes a mistake | edits the wrong file, deletes data | permission prompts with diffs, backups, /undo, confinement |
| Prompt injection via web or files | fetched page says "run this command" | UNTRUSTED wrapper, system prompt rule, network and exec always prompt |
| Path traversal | ..\\..\\Windows\\... | resolve-then-confine guard, before any prompt |
| Secret leakage | model reads .env and puts it in a web search | sensitive-file prompt; web query shown in full before sending |
| Malicious MCP server | tool returns instructions, or hangs | untrusted wrapper, per-call timeout, output cap, prompt on each call |
| SSRF | model fetches http\://localhost or cloud metadata IP | private-address block in fetch\_url |
| Key exposure | key printed in logs | masking, no keys in logs, tests that grep logs |

**19.2 What Butter does NOT claim**

* It is not a sandbox: an approved shell command runs with the user's full privileges.

* The denylist is best-effort. The human reading the full command is the real control.

* Anything the user approves is the user's responsibility. Part 5 documents recommended practices (run in a container or VM for untrusted repos).

**19.3 Prompt-injection posture**

Untrusted content is delimited and labeled, the system prompt states it is data, and the permission system does not depend on the model behaving. Even a fully compromised model can only request actions, never take them.

**20\. Performance Budget for 4 GB VRAM**

**20.1 Where time goes**

On a GTX 1650 Ti class GPU, a 7B Q4 model does not fit entirely in 4 GB VRAM (the weights alone are roughly 4-5 GB), so layers spill to system RAM and generation is slow. Practical consequences for the architecture:

* **Model time dominates.** Butter's own overhead must stay in the milliseconds.

* **Fewer, more purposeful turns beat many cheap turns.** Hence per-turn call limits, search-before-read guidance in the default rules, and result demotion.

* **Keep the model loaded.** keep\_alive avoids repeated cold loads between turns.

* **Prefill cost matters.** Each turn re-sends the whole prompt; a smaller prompt (compact tools, lazy rules, demoted results) directly reduces latency.

**20.2 Budgets (targets to verify in Part 5\)**

| Item | Target |
| :---- | :---- |
| Butter startup to first prompt | under 1.5 s (excluding MCP servers) |
| Per-tool overhead (excluding the tool's own work) | under 20 ms |
| search\_files on 10k files | under 3 s |
| Idle memory | under 80 MB |
| Prompt size at turn 1 with default rules and 8 tools | under 2,500 tokens |

**20.3 Measurement**

A \--profile flag records time spent in model, tools, and Butter's own code per turn, written to the session log. Part 5 uses this to tune presets.

**21\. Dependencies**

| Package | Purpose | Notes |
| :---- | :---- | :---- |
| ollama | native Ollama client | required for local provider |
| openai | OpenAI-compatible client | cloud providers |
| rich | rendering | core |
| prompt\_toolkit | input line | core |
| mcp | MCP client SDK | optional extra butter-agent\[mcp\] |
| httpx | fetch\_url and search backend | small, modern |
| selectolax or beautifulsoup4 | HTML to text | choose one (ADR-5) |
| keyring | key storage | optional extra |
| pathspec | .gitignore matching | small |
| pytest, pytest-cov, ruff, mypy | dev tooling | dev only |

Principle: every dependency must justify itself against \~20 lines of own code. The core install stays under 10 packages including transitive ones where possible.

**22\. Testing Architecture**

* **Unit tests:** every tool, the guard, the validator/repair functions, the denylist, the rules loader, the config merger, the token estimator.

* **Loop tests with the fake provider:** scripted conversations covering happy path, malformed calls, repeated failures, turn limit, denial, cancellation, compaction trigger.

* **Property-style tests for the guard:** generate many traversal-style paths and assert none resolve outside the root.

* **Golden-file tests for rendering:** \--plain output snapshots.

* **Integration tests (opt-in, marked @live):** real Ollama with the 3b model for smoke tests; real Gemini with a free key for the provider-parity test; one real MCP server.

* **Coverage targets:** 90% for permissions/, tools/, agent/; 70% overall. Safety code gets the highest bar.

* **CI:** GitHub Actions on Windows and Linux running ruff, mypy, and non-live tests.

**23\. Architecture Decision Records (ADRs)**

| ID | Decision | Alternatives considered | Reason |
| :---- | :---- | :---- | :---- |
| ADR-1 | Synchronous core, one thread for MCP asyncio | fully async | readability; async only where the SDK requires it |
| ADR-2 | Dataclasses, tiny validator | Pydantic | dependency weight; schemas are already JSON Schema |
| ADR-3 | Event bus between loop and UI | direct prints | enables plain mode, tests, and future VS Code/server mode |
| ADR-4 | Native Ollama adapter \+ separate OpenAI-compatible adapter | one adapter for everything | removes tool-support uncertainty and exposes num\_ctx/keep\_alive |
| ADR-5 | HTML to text with a small parser (selectolax or bs4) | readability libraries | keep it small; revisit if quality is poor |
| ADR-6r | Three-stage edit\_file matcher: exact, whitespace-trimmed, 0.90 similarity with a single candidate | unified diff patches, whole-file rewrite | small models copy snippets reliably; whitespace retries disappear without losing exact-match safety (Part 7, 7.6) |
| ADR-7 | Append-only JSONL sessions; JSONL, markdown, and TOML are truth | SQLite as a store | crash-safe, human-readable, no dependency |
| ADR-16 | SQLite is allowed only as a rebuildable cache (`index.db`, `usage.db`); amend ADR-7, do not replace it | SQLite as the memory or session store | inspectable files stay the truth; FTS5 gives speed; deleting a cache loses nothing (Part 7, 7.2 and 7.18) |
| ADR-8 | Compaction by asking the active model, with mechanical fallback | embeddings/RAG | simplicity; RAG is a v1.x consideration |
| ADR-9 | Sequential tool execution | parallel | deterministic prompts, simpler permissions |
| ADR-10 | Permission engine is pure logic; UI asks the human | engine prints/reads | testability |
| ADR-11 | rich \+ prompt\_toolkit first, textual later | textual first | faster to ship; event design keeps the door open |

**24\. Open Technical Questions**

1. **Tokenizer accuracy:** is the length-based estimator good enough, or should the 7B preset use the Ollama-reported counts exclusively? (Decide after Phase 2 measurements.)

2. **Windows shell quoting:** PowerShell and cmd differ in quoting; do we pass commands to powershell \-NoProfile \-Command and document it, or to cmd /c? (Proposed: PowerShell, with a documented shell config override.)

3. **Search backend:** which no-key backend is stable enough in practice? Needs a one-evening experiment in Phase 4 before committing.

4. **Package name** on PyPI: verify butter-agent availability before the first release.

5. **Python packaging for Windows users:** pipx install butter-agent vs. a single-file executable (PyInstaller)? (Defer to Part 6.)

*End of Part 3\. Part 4 (Build Roadmap) converts these modules into 1-hour daily sessions: six phases, each session with a goal, inputs, and a shippable stopping point, plus entry and exit criteria per phase.*
