# Troubleshooting

Common problems and fixes. These come from real runs recorded in
`docs/devlog.md`.

## Install and startup

### `butter` is not recognized

Butter was installed into a virtual environment or a folder that is not on
PATH.

- If you installed from a checkout: activate the virtual environment first
  (`.venv\Scripts\activate`), or run `python -m butter`.
- If you used `scripts\install-windows.ps1`: add the printed `bin` folder
  (default `%LOCALAPPDATA%\Butter\bin`) to PATH, or run the `butter.cmd`
  launcher directly.

### `No module named butter`

You ran `python -m butter` outside the environment where Butter is installed.
Use the environment's Python, or run `pip install -e .` in the checkout.

### Python version error

Butter requires Python 3.11 or newer. Check with `python --version`.

### `python -m build` or `twine` not found

These are release tools, not runtime dependencies. Install them in a temporary
environment:

```bash
python -m venv build-venv
build-venv\Scripts\python -m pip install build twine
```

## Ollama and local models

### `Connection failed` / cannot reach Ollama

1. Run `ollama list` in the same terminal. If that fails, start the Ollama app.
2. Butter uses `http://localhost:11434` by default. If Ollama listens
   elsewhere, pass `--ollama-url http://host:port` or set
   `BUTTER_OLLAMA_URL`.

### `Model not found`

Pull the exact model name:

```bash
ollama pull qwen2.5-coder:3b
```

Butter's default model is `qwen2.5-coder:3b`. Pass `--model <name>` for
another pulled model.

### The 7B model is very slow

On a 4 GB VRAM GPU, `qwen2.5-coder:7b` does not fit fully in VRAM and runs
partly on the CPU. That is expected (see Part 5 and `docs/benchmarks.md`). Use
`qwen2.5-coder:3b` for speed, or try:

```text
OLLAMA_KEEP_ALIVE=10m
OLLAMA_MAX_LOADED_MODELS=1
OLLAMA_NUM_PARALLEL=1
OLLAMA_KV_CACHE_TYPE=q8_0
OLLAMA_CONTEXT_LENGTH=4096
```

Check the active context with `/preset`. Lower `num_ctx` presets use less
memory.

### The model narrates a tool call but does nothing

Small models sometimes say "I will run X" and stop without calling the tool.
This is a model behavior, not a crash. Ask again with a direct instruction, or
switch to a larger/cloud model. The session is saved, so nothing is lost.

### First call takes a long time

Cold model load can take 15-90 seconds for 7B. After that Butter keeps the
model warm for 10 minutes (`keep_alive`). Later turns are much faster.

## Providers and keys

### `No API key found for provider 'gemini'`

Set `GEMINI_API_KEY` in the terminal before starting Butter, or run
`/provider gemini` and enter the key when asked (input is hidden). The key can
also come from the optional OS keyring or `~/.butter/config.toml`; see
`docs/providers.md`.

### Free-tier `429` or rate limit errors

Cloud free tiers have low limits. Wait for the reset, switch to a Flash-Lite
model, or use `/provider ollama`. Butter never hides a 429 and never switches
provider on its own.

### `Offline mode: provider '...' is non-local and is refused`

You passed `--offline` with a cloud provider. Use `--provider ollama` or
remove `--offline`.

### Offline mode refuses my Ollama URL

`--offline` allows only `localhost`, `127.0.0.1`, or `::1` as the Ollama URL
host. Point `--ollama-url` at a local address or remove `--offline`.

## Permissions

### The prompt says `Blocked address: ...; Butter cannot fetch ...`

`fetch_url` blocks localhost, private ranges, link-local and cloud metadata
addresses, including after redirects. Use a public URL. Running `--offline`
or `--no-web` blocks network tools entirely.

### The prompt says `Blocked by denylist: ...`

The command matched a dangerous pattern after normalization (for example
`rm -rf /`, `format C:`, `curl ... | sh`, or credential exfiltration). Run a
safer command yourself.

### `Blocked: path outside workspace`

All paths are resolved inside the workspace root with symlinks followed. Use a
path inside the workspace. `--workspace` changes the root.

### My session grant disappeared

Grants are in memory only and clear on exit. Use `/grants` to list them and
`/grants clear` to remove them.

### `plan` mode does not show write tools

That is intended: `plan` mode exposes read-only tools only. Use `/mode ask`
(or `trusted` for writes) to make changes.

## Web tools

### `web_search is not ready: ...` or no backend

No search backend is configured by default. Set one in `.butter/config.toml`
(project) or `~/.butter/config.toml` (global):

```toml
[web]
search_backend = "tavily"
tavily_api_key = "..."
```

or `search_backend = "exa"` with `exa_api_key`. Environment variables
`BUTTER_SEARCH_BACKEND`, `BUTTER_TAVILY_API_KEY`, `BUTTER_EXA_API_KEY` also
work. The default is **no backend**; see `docs/adr/ADR-13-search-backends.md`.

### `web_search failed: Tavily rejected the request (HTTP 400)`

Check the key and the query. Retry with a simpler query. Switch backend in
config if the failure repeats.

### `Request timed out ... while fetching`

`fetch_url` has a 15 second timeout. The site may be slow or unreachable. Try
another URL.

### `web_search` or `fetch_url` is missing from `/tools`

You started Butter with `--offline` or `--no-web`. Restart without those flags.

## MCP

### `MCP support requires the optional 'mcp' package`

Install the extra:

```bash
python -m pip install -e ".[mcp]"
```

### A server shows `failed (...)` in `/mcp`

Check the command and arguments in `mcp.toml`; run the same command outside
Butter. Raise `timeout_seconds` if the server is slow to start. Fix the file,
then run `/mcp restart <name>`.

### No MCP tools appear in `/tools`

MCP tools are inactive by default unless listed in `readonly_tools`. Run
`/tools select` and pick up to 6 slots.

### Environment variables are missing inside an MCP server

Butter passes only the variables named in the server's `env` setting. Add
their names to `env`; nothing else is inherited.

### `/undo` did not undo an MCP tool change

`/undo` covers only the built-in `write_file` and `edit_file` backups. MCP
tools write outside that backup store. Restore the file with your own tool or
git.

## Sessions, files, and undo

### `/undo` says `Nothing to undo`

There is no backup in this workspace yet. Backups are created by `write_file`
and `edit_file` before they change a file.

### Session file is corrupt or unreadable

Butter writes session files crash-safely and warns when it repairs or skips a
bad file. Start a fresh session with `--new`, or resume another one with
`--resume <id>`. A session from a different workspace is refused; run Butter
from that workspace.

### My changes are not in git

`.butter/` is ignored by git through `.butter/.gitignore`. Your edited project
files are normal files and can be committed. Backups and logs stay out of git.

### `Error: --resume and --new cannot be used together`

Pick one: `--resume` to continue a session, or `--new` to start fresh.

## Tests and development

### `pytest` fails on a fresh window with an interactive prompt

Butter tests are non-interactive. Make sure you run them from the repository
root with the project's environment active. Use `python -m pytest` on Windows.

### `ruff` or `mypy` not found

Install the dev extra:

```bash
python -m pip install -e ".[dev]"
```
