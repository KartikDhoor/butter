# Butter

> The AI coding agent that runs on the laptop you already own.

Butter is a terminal-based AI coding agent built for ordinary hardware (such as a
4 GB VRAM laptop). It reads, searches, and edits files, runs commands, and
searches the web. Every risky action goes through a permission prompt with a
full preview. Local models run through Ollama by default; a cloud model is an
upgrade you choose with an API key.

TODO(user): add the 90-second terminal recording / hero GIF here (see
[`docs/recording-script.md`](docs/recording-script.md)).

## Why Butter

- **Runs on the laptop you already own.** Built and tested on a 4 GB VRAM GPU
  (`docs/benchmarks.md`).
- **Offline by default, cloud when you choose.** Local Ollama is the default
  provider; cloud providers need your key and a flag.
- **Asks before it acts.** Writes, commands, and network calls show a full
  preview and ask first. You can switch to `plan` mode for read-only work.
- **Readable source.** The Python core is small enough to read in an afternoon.

## Install (5-minute path)

These commands work from a checkout of this repository today. The PyPI package
name `butter-agent` is reserved for the v1.0 release (not published yet:
TODO(user): update this section with the live `pipx install butter-agent`
command after release).

### 1. Install Butter from the checkout

On Windows you can run the installer script (it installs into
`%LOCALAPPDATA%\Butter` and automatically adds its `bin` folder to your
Windows User `PATH` so `butter` works from any folder; pass `-NoPath` to skip
modifying `PATH`):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1
```

```bash
python -m venv .venv
# Windows (cmd.exe): .venv\Scripts\activate
# Windows (Git Bash): source .venv/Scripts/activate
# Linux/macOS: source .venv/bin/activate
python -m pip install -e .
butter --version
```

`butter --version` prints `butter 0.1.0` on this branch.
Optional extras: `python -m pip install -e ".[mcp]"` for MCP servers, and
`python -m pip install -e ".[dev]"` for tests and linters.

### 2. Install Ollama and pull a model

Install Ollama from <https://ollama.com/download>, then:

```bash
ollama pull qwen2.5-coder:3b   # 4 GB GPU laptops; about 1.9 GB
# or: ollama pull qwen2.5-coder:7b   # slower, needs about 4.7 GB
```

### 3. Start Butter in your project

```bash
cd my-project
butter --model qwen2.5-coder:3b
```

Type a prompt at the `butter>` prompt. For example:

```text
butter> Read README.md and explain what this project does in 3 sentences.
```

Read-only tools run without a prompt. When Butter asks to write a file, edit a
file, or run a command, you see the full preview and answer `y` (allow once),
`n` (deny), `a` (always allow for this session, when offered), or `x` (deny and
stop). Type `/exit` or press Ctrl+C to quit.

### 4. Optional: use a cloud model

```bash
set GEMINI_API_KEY=...        # Windows cmd.exe
export GEMINI_API_KEY=...     # Git Bash / Linux / macOS
butter --provider gemini
```

Or switch inside a session with `/provider gemini`. Set the key name for each
provider as listed in [`docs/providers.md`](docs/providers.md).

### 5. Optional: offline mode

```bash
butter --offline
```

Offline mode disables network tools and refuses non-local providers. It prints
`Offline mode: network tools disabled, local provider only.`

The full walkthrough with the exact screen text is in
[`docs/getting-started.md`](docs/getting-started.md).

## Benchmarks

Butter records every benchmark row in [`docs/benchmarks.md`](docs/benchmarks.md).
The three headline rows for v1.0 (3B, 7B, and Gemini on the 10-task suite) are
not yet recorded:

TODO(user): add the three headline benchmark rows (3B, 7B, Gemini) with
hardware disclosed, from the Session 5.17 / pre-release full-suite runs. Do not
fill in numbers that were not measured.

What is measured so far on the target hardware (GTX 1650 Ti 4 GB VRAM, 24 GB
RAM, Windows 11): see `docs/benchmarks.md`. The current 3B and 7B validation
runs are partial and many tasks fail; those failures are recorded with
transcripts.

## What it can do

| Tool | Risk | What it does |
| :--- | :--- | :--- |
| `list_files` | read | List files under a directory, skipping ignored paths |
| `read_file` | read | Read a file or a line range (sensitive files trigger a special warning) |
| `search_files` | read | Search file contents; literal or regex, with file globs |
| `write_file` | write | Create or overwrite a file, with a backup first |
| `edit_file` | write | Replace a text block (exact, then whitespace-trimmed, then 0.90 similarity), with a backup first |
| `get_file_outline` | read | List classes, functions, and methods with line numbers |
| `memory` | write | Search and save durable project memory facts |
| `run_command` | exec | Run a shell command after a denylist check and a full preview |
| `web_search` | network | Search the web through a configured backend (Tavily or Exa) |
| `fetch_url` | network | Fetch a public http(s) URL; private and local addresses are blocked |
| MCP tools | mcp / read / network | Tools from configured MCP servers (namespaced `server__tool`) |

Rules come from `.butter/rules/*.md`, `~/.butter/rules/*.md`, a compatible
`.clinerules` or `AGENTS.md`, and the built-in small-model defaults. See
[`docs/rules.md`](docs/rules.md).

Slash commands include `/help`, `/mode`, `/tools`, `/models`, `/mcp`, `/rules`,
`/context`, `/compact`, `/clear`, `/resume`, `/sessions`, `/undo`, `/expand`,
`/log`, `/config`, `/provider`, `/model`, `/preset`, `/grants`, `/exit`, plus
Phase 7: `/memory`, `/remember`, `/forget`, `/doctor`, `/usage`, `/editor`, and
`/model list|pull|use|tune`. Type `/help` for the list in a session.

Phase 7 additions (`v1.1.0-alpha`, tag pending the exit gate):

- **File-based memory:** one markdown file per fact in `.butter/memory/`, with a
  rebuildable SQLite FTS5 index. `/remember`, `/memory`, `/forget`, and
  auto-recall into the Memory zone (400-token cap). `butter reindex` rebuilds
  the index.
- **Multi-file reliability:** three-stage fuzzy `edit_file`, a mandatory
  stale-file guard (mtime + SHA-256), post-edit syntax check with rollback,
  `get_file_outline`, and a pinned task checklist that survives compaction.
- **Task-scoped undo:** `/undo --task [id]` reverts a whole task, including
  files it created.
- **llama.cpp runtime:** a managed `llama-server` provider (`--provider llama`),
  `butter model list|pull|rm|info|scan|suggest|tune`, and OOM fallback.
- **Self-healing:** a read-only repair ladder, a same-failure loop breaker, and
  `butter doctor` / `/doctor` with exit codes 0/1/2 and server recovery.
- **Usage visibility:** `/usage`, `/usage --week`, `butter usage --csv`, a footer
  line with local and cloud tokens plus cost, and budget caps. Prices come from
  `[pricing.<model>]` config, never from code.
- **Editor context:** the VS Code extension writes `.butter/editor-context.json`
  (active file, up to 20 tabs, up to 50 diagnostics); Butter injects a summary
  capped at 200 tokens. `butter memory export --continue` writes stable facts to
  `.continue/rules/butter-memory.md`, one way only.
- **Optional planner (`planner.mode = "off"` by default):** after explicit
  per-project `/planner consent`, `auto` mode routes multi-file tasks to a
  cloud planner/reviewer through a single outbound data guard (`build_outbound`),
  while the local worker makes all edits behind local permission prompts.
  See [`docs/planner.md`](docs/planner.md) and [`docs/benchmarks.md`](docs/benchmarks.md).
- **Scoped SearXNG search:** `butter search setup --write-config` and
  `butter search test` configure a loopback SearXNG backend (`127.0.0.1:8888`)
  with a 1 MB response cap and query hygiene; `fetch_url` continues to block
  loopback and private addresses.

## Permissions in 30 seconds

Every tool has a risk class. You see the class in the permission prompt.

| Risk | Color | Examples | Default behavior (`ask` mode) |
| :--- | :--- | :--- | :--- |
| read | green | `read_file`, `search_files` | Allowed without a prompt |
| write | yellow | `write_file`, `edit_file` | Prompt with full diff/preview |
| exec | red | `run_command` | Prompt with full command; denylist checked first |
| network | blue | `web_search`, `fetch_url` | Prompt; private/local addresses are hard-blocked |
| mcp | magenta | MCP tools not marked read-only | Always prompts, even in `trusted` mode |

Modes: `ask` (default), `plan` (read-only tools only), `trusted` (auto-allow
non-MCP tools except sensitive files and hard blocks), `locked` (deny all
writes, commands, and network calls). Switch with `--mode` or `/mode`.
Full details: [`docs/permissions.md`](docs/permissions.md).

## Honest limitations

These limits apply to Butter v1.0. They are copied from Part 5, Section 12 of
the plan:

1. **Butter is not a sandbox.** Approved shell commands run with your full user
   privileges. For untrusted repositories, run Butter inside a container or VM.
2. **The denylist is a safety net, not a guarantee.** The human reading the full
   command in the permission prompt is the primary control.
3. **Small models will sometimes choose wrong tools.** Butter's repair, hints,
   and limits reduce the damage; they do not eliminate it. Use plan mode for
   delicate work.
4. **4 GB VRAM means slow 7B turns.** Butter keeps the model warm and the prompt
   small, but physics sets the floor. Use 3B for speed, cloud for power.
5. **Free-tier cloud limits are real.** Flash-class free budgets allow a handful
   of tasks per day; Flash-Lite-class models are the better free daily driver.
   Limits change; Butter shows yours in the provider's console, and never hides
   a 429.
6. **Web content can try to manipulate the model.** Butter labels it untrusted
   and gates every action behind permissions; still, review what the agent
   fetched before approving anything it proposes.
7. **Approved `run_command` calls are not network-isolated.** `fetch_url` blocks
   localhost and private/link-local addresses, but an approved `run_command`
   (such as `python -c "import urllib.request..."`) can still reach local or
   private-network services. Review shell commands before approving them.
8. **Memory recall is lexical.** FTS5 matches words, not meanings. A fact is
   found when its text or its tags share the question's words; add tags for
   synonyms (for example `server, host, ip`). Memory at realistic size is the
   Phase 7 soak target and its numbers are `PENDING [HW]`.
9. **`/usage` covers Butter's own calls only.** It cannot read the quota of
   another IDE agent or of the provider console, so it is not a total quota
   view.
10. **The Phase 7 & Phase 8 `[HW]` numbers are not measured yet.** The multi-file,
    self-heal, memory tasks (11-13), planned five-file validation (14-15), A/B
    benchmark, and web tasks (17-20) stay `PENDING [HW]` in `docs/benchmarks.md`
    until the hardware runs finish.
11. **Planner sends code to a cloud provider after consent; plans can be wrong;
    reviews are advisory.** Keep `planner.mode = "off"` unless you accept
    outbound outlines/diffs leaving the machine.

## Docs

- [`docs/getting-started.md`](docs/getting-started.md) — first session walkthrough
- [`docs/planner.md`](docs/planner.md) — optional planner modes, consent, privacy, caps, SearXNG overview
- [`docs/permissions.md`](docs/permissions.md) — the Trust Dial, risk classes, grants, denylist
- [`docs/rules.md`](docs/rules.md) — rules files, front matter, precedence, budget
- [`docs/providers.md`](docs/providers.md) — Ollama, cloud providers, key handling
- [`docs/tools.md`](docs/tools.md) — built-in tool reference
- [`docs/tool-authoring.md`](docs/tool-authoring.md) — add a custom tool
- [`docs/mcp.md`](docs/mcp.md) — MCP servers, selection, untrusted output
- [`docs/troubleshooting.md`](docs/troubleshooting.md) — common problems and fixes
- [`docs/security.md`](docs/security.md) — security checklist and findings
- [`docs/recording-script.md`](docs/recording-script.md) — how to record the demo
- [`docs/devlog.md`](docs/devlog.md) and [`docs/progress.md`](docs/progress.md) — build log and tracker
- [`docs/adr/`](docs/adr/) — architecture decision records

## Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md) for how to run tests, the ADR process,
and the code style. Run these from the repository root:

```bash
pytest
ruff check .
mypy src/butter
```

## License

MIT. See [`LICENSE`](LICENSE).
