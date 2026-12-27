# Providers Guide

Butter talks to one model provider at a time. The default is local Ollama.
Cloud providers are an opt-in upgrade.

## Supported providers

`/provider` prints the live list:

```text
[provider] Active: ollama (model=qwen2.5-coder:3b)
[provider] Available: ollama, gemini, openai, custom, lmstudio, vllm
```

| Provider | Adapter | Default base URL | Key required | Key env var |
| :--- | :--- | :--- | :--- | :--- |
| `ollama` | native Ollama adapter (`/api/chat`) | `http://localhost:11434` | no | — |
| `gemini` | OpenAI-compatible | `https://generativelanguage.googleapis.com/v1beta/openai/` | yes | `GEMINI_API_KEY` |
| `openai` | OpenAI-compatible | `--base-url` or `http://localhost:11434/v1` if omitted | no check (sends `OPENAI_API_KEY` if found) | `OPENAI_API_KEY` |
| `custom` | OpenAI-compatible | `--base-url` (or the local default) | no | `<PROVIDER>_API_KEY` |
| `lmstudio` | OpenAI-compatible | `--base-url` (or the local default) | no | `LMSTUDIO_API_KEY` |
| `vllm` | OpenAI-compatible | `--base-url` (or the local default) | no | `VLLM_API_KEY` |

Default Gemini model: `gemini-3.5-flash-lite`. For `openai`, pass a model
with `--model` (for example `butter --provider openai --model gpt-4o-mini`).

The key lookup code also knows `GROQ_API_KEY` and `OPENROUTER_API_KEY` for the
`groq` and `openrouter` names, but those names are not in the CLI provider
list in this version. TODO(user): wire `groq` and `openrouter` into the CLI
list if they should ship in v1.0.

## Ollama setup

1. Install Ollama from <https://ollama.com/download>.
2. Pull a model:

   ```bash
   ollama pull qwen2.5-coder:3b
   ```

3. Start Butter:

   ```bash
   butter --model qwen2.5-coder:3b
   ```

Use a different Ollama URL with `--ollama-url http://localhost:11434` or
`BUTTER_OLLAMA_URL`.

### Presets and low-VRAM tuning

Butter picks a preset from the model name (family-prefix match) or provider.
Check the active preset with `/preset`:

```text
[preset] Active: qwen2.5-coder:3b (num_ctx=6144, short_descriptions=True, prompt=350 tok, tools=622 tok)
[preset] Available: default-cloud, default-local, llama3.2, qwen2.5-coder:1.5b, qwen2.5-coder:3b, qwen2.5-coder:7b (aliases: 1.5b, 3b, 7b, cloud, local)
```

| Preset | num_ctx | temperature | max_output | short tool descriptions | tool calling |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `qwen2.5-coder:7b` | 8192 | 0.2 | 1024 | yes | native |
| `qwen2.5-coder:3b` | 6144 | 0.2 | 768 | yes | unreliable |
| `qwen2.5-coder:1.5b` | 4096 | 0.2 | 512 | yes | unreliable |
| `llama3.2` | 6144 | 0.2 | 768 | yes | unreliable |
| `default-local` | 6144 | 0.2 | 768 | yes | unreliable |
| `default-cloud` | 32000 | 0.3 | 4096 | no | native |

Change the preset inside a session with `/preset <name|alias>`. Changing to
`default-cloud` while on Ollama prints a warning about memory use.

Ollama keeps the model warm with `keep_alive="10m"`. For a 4 GB VRAM laptop,
the plan recommends these Ollama environment settings (set them yourself; Butter
does not force them):

```text
OLLAMA_KEEP_ALIVE=10m
OLLAMA_MAX_LOADED_MODELS=1
OLLAMA_NUM_PARALLEL=1
OLLAMA_KV_CACHE_TYPE=q8_0
OLLAMA_CONTEXT_LENGTH=4096
```

Model choice by task (from Part 5):

| Situation | Use |
| :--- | :--- |
| "What does this project do?", find-usages, quick lookups | 3B |
| Single-file edit, docstrings, renames | 7B |
| Multi-file refactor, architecture question, subtle bug | Gemini (cloud) |
| Private code that must not leave the machine | 3B or 7B only |
| No internet | 3B or 7B only (or `--offline`) |

## Cloud setup

### Gemini

```bash
set GEMINI_API_KEY=...        # Windows cmd.exe
export GEMINI_API_KEY=...     # Git Bash / Linux / macOS
butter --provider gemini
```

Or inside a session:

```text
butter> /provider gemini
```

If no key is found, Butter asks for it without echoing. It offers to store the
key in `~/.butter/config.toml`; answer `n` to keep it in memory for this session
only.

### OpenAI and OpenAI-compatible servers

```bash
set OPENAI_API_KEY=...
butter --provider openai --model gpt-4o-mini
```

For a local or self-hosted OpenAI-compatible server:

```bash
butter --provider lmstudio --base-url http://localhost:1234/v1 --model <model>
butter --provider vllm --base-url http://localhost:8000/v1 --model <model>
butter --provider custom --base-url http://localhost:8001/v1 --model <model>
```

## API key handling

Lookup order:

1. Environment variable: the provider env var (table above), or `api_key_env`
   set under `[providers.<name>]` in `~/.butter/config.toml`.
2. OS keyring (only if the optional `keyring` package is installed): service
   `butter`, user name = provider name.
3. `~/.butter/config.toml` under `[providers.<name>] api_key` (least secure;
   Butter prints a warning when it uses this source).

Keys are masked in logs, `/config`, error messages, and `--verbose` output.

Example `~/.butter/config.toml`:

```toml
[providers.gemini]
api_key_env = "MY_GEMINI_KEY"
# api_key = "..."  # not recommended; prefer env or keyring
```

## Switching provider and model mid-session

```text
butter> /provider
butter> /provider ollama
butter> /provider gemini gemini-3.5-flash-lite
butter> /model qwen2.5-coder:7b
```

Switching rebuilds the provider, preset, and system prompt. Conversation
history and session grants stay in memory. The system prompt is refreshed for
the new preset.

## Configuration layers

Butter reads config from five layers, lowest to highest precedence:

1. Built-in defaults
2. Global `~/.butter/config.toml` or `config.json`
3. Project `<workspace>/.butter/config.toml` or `config.json`
4. Environment variables `BUTTER_<KEY>` (for example `BUTTER_MODEL`,
   `BUTTER_NUM_CTX`, `BUTTER_SEARCH_BACKEND`)
5. CLI flags

Check the winning value and source with `/config`:

```text
butter> /config
Key             Value                   Source
--------------  ----------------------  --------------------
provider        ollama                  default
model           qwen2.5-coder:3b        flag
num_ctx         6144                    preset (qwen2.5-coder:3b)
...
```

`[web] search_backend` accepts `tavily` or `exa` (default: none, so
`web_search` returns an error telling you what to configure). Keys come from
`tavily_api_key` / `exa_api_key` in config or `BUTTER_TAVILY_API_KEY` /
`BUTTER_EXA_API_KEY`. See `docs/adr/ADR-13-search-backends.md`.

## Retry and fallback behavior

- Transient provider errors retry with backoff. A refused connection is not
  retried; DNS failure, connection reset, and timeouts are retried.
- Butter never switches providers silently. After repeated failures, it
  suggests a switch; the choice stays yours.
- `--offline` refuses non-local providers before any request.

## Common problems

- **`No API key found for provider 'gemini'`** Set `GEMINI_API_KEY` (or the
  configured env var) and restart, or answer the prompt with the key.
- **`Connection failed` to Ollama** Check `ollama list` in the same terminal.
  If Ollama listens elsewhere, pass `--ollama-url`.
- **`Model not found`** Pull the exact model name with `ollama pull <name>`.
- **Gemini returns `429`** You hit the free-tier rate limit. Wait for the
  reset, switch to a Flash-Lite model, or use `/provider ollama`.
- **The 7B model is very slow** That is expected on 4 GB VRAM with partial CPU
  offload. Use 3B for quick work, or lower `num_ctx` via `/preset`.
- **A cloud model complains about `num_ctx`** Cloud presets use 32000 tokens.
  On local Ollama that uses more memory; keep the local presets for Ollama.

## The local `llama` provider (Phase 7)

`--provider llama` starts a managed `llama-server` on `127.0.0.1` and talks to
it through the OpenAI-compatible adapter. The model comes from
`~/.butter/models.toml`; `butter model pull`, `list`, and `tune` manage it.

- **Attach mode:** `--attach` or `llama.attach = true` uses a server that is
  already running (default `http://127.0.0.1:8080/v1`). Butter never starts or
  stops a server it did not start.
- **One server, two tools:** you can run Continue and Butter against the same
  `llama-server` so two models do not compete for 4 GB of VRAM. Butter does not
  configure Continue; the export command only writes a rules file.
- **Recovery:** a dead managed server restarts on the same port and key.
  `butter doctor` reports an orphan and stops it when `runtime.json` proves
  Butter started it.

## Planner Provider Compatibility Matrix (Session 8.14)

`butter planner test` (and `/planner test`) probes the configured planner
endpoint and saves the observed flags to `~/.butter/planner-capabilities.toml`.
The probe is the source of truth over documentation whenever a provider changes
model IDs or response behavior.

| Provider | JSON Object Mode | Usage Fields | Cache Reporting | Reasoning Default | Known Quirks | Last Verified |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `deepseek` (reference) | Yes (`response_format={"type": "json_object"}` with `"json"` in prompt) | Yes | Yes (`prompt_cache_hit_tokens` -> `cached_tokens`) | `off` (`deepseek-chat`) | Requires `"json"` word in prompt when JSON mode is enabled; peak pricing 00:30–16:30 UTC | 2026-12-27 |
| `gemini` (OpenAI-compat) | Yes (`response_format={"type": "json_object"}`) | Yes | Partial (provider-dependent) | `off` (unless thinking model selected) | Invalid key returns HTTP 400 `API_KEY_INVALID` (mapped to `AuthError`) | 2026-12-27 |
| `groq` | Yes (supported on Llama/Qwen models) | Yes | No | `off` | Strict rate-limit headers (`Retry-After`); prompt-only JSON fallback works when JSON mode is rejected | 2026-12-27 |
| `openrouter` | Model-dependent (falls back to prompt-only JSON) | Yes | Model-dependent | Model-dependent (`<think>` blocks stripped) | Some routed models omit `usage` or force `<think>` blocks; `strip_reasoning_blocks()` handles them | 2026-12-27 |
| Custom `/v1` base URL | Probed at runtime (falls back to prompt-only JSON) | Probed | Probed | Probed (`<think>` stripped) | Non-HTTPS URLs refused unless explicit loopback (`localhost` / `127.0.0.1` / `::1`) | 2026-12-27 |
