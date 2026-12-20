# Tools Reference

Butter exposes at most **16 tools** to the model at once: up to 10 built-in
tools plus 6 MCP slots. This page lists the built-in tools, their arguments,
output caps, and risk classes.

## Built-in tools

| Tool | Risk | Output cap | Path confined |
| :--- | :--- | :--- | :--- |
| `list_files` | read | 6000 chars | yes |
| `read_file` | read | 8000 chars | yes |
| `search_files` | read | 6000 chars | yes |
| `write_file` | write | 4000 chars | yes |
| `edit_file` | write | 4000 chars | yes |
| `run_command` | exec | 6500 chars | runs in workspace root |
| `web_search` | network | 6000 chars | n/a |
| `fetch_url` | network | 6000 chars | n/a |

### `list_files`

List files and folders in a directory. Does not read file contents.

| Argument | Type | Default | Notes |
| :--- | :--- | :--- | :--- |
| `path` | string | `.` | Relative directory path |
| `recursive` | boolean | `false` | List subdirectories |
| `max_depth` | integer | `2` | 1 to 4, used when `recursive` is true |

Ignored directories (for example `.git`, `node_modules`, virtualenvs) are
skipped. Directories end with `/`.

### `read_file`

Read a text file with line numbers.

| Argument | Type | Default | Notes |
| :--- | :--- | :--- | :--- |
| `path` | string | required | Relative file path |
| `start_line` | integer | `1` | 1-based first line, minimum 1 |
| `end_line` | integer | `start_line + 199` | 1-based last line |

Sensitive files (`.env`, `*.pem`, `id_rsa*`, `.git/config`, and others) trigger
a special approval prompt with no "always allow" choice.

### `search_files`

Search file contents for text, a wildcard, or a regex. Returns file, line
number, and the matching line.

| Argument | Type | Default | Notes |
| :--- | :--- | :--- | :--- |
| `pattern` | string | required | Text or regex (`*` and `?` work as wildcards in text mode) |
| `path` | string | `.` | Starting directory |
| `glob` | string | none | File glob filter, for example `*.py` |
| `regex` | boolean | `false` | Treat pattern as regex |
| `case_sensitive` | boolean | `false` | Case-sensitive matching |

Blocked secret files are skipped so their contents do not leak in results.

### `write_file`

Create a new file or replace the whole file. Prefer `edit_file` for changes to
part of a file. A backup is saved before writing.

| Argument | Type | Notes |
| :--- | :--- | :--- |
| `path` | string | Relative path to create or overwrite |
| `content` | string | Full text; maximum 200 KB |

The permission preview shows a unified diff for an existing file, or the first
40 lines for a new file.

### `edit_file`

Replace one exact block of text. `old_text` must match **exactly once** in the
file. Read the file first. A backup is saved before editing.

| Argument | Type | Notes |
| :--- | :--- | :--- |
| `path` | string | Relative file path to edit |
| `old_text` | string | Exact existing text to replace |
| `new_text` | string | Replacement text |

The permission preview shows a unified diff. An ambiguous match or missing
match fails without changing the file.

### `run_command`

Run a shell command in the workspace root. On Windows it runs through
PowerShell; on Linux/macOS through bash/sh. The denylist is checked first, and
the prompt shows the full command, working directory, and timeout.

| Argument | Type | Default | Notes |
| :--- | :--- | :--- | :--- |
| `command` | string | required | Full shell command |
| `timeout_seconds` | integer | `60` | 1 to 300 |

On timeout the whole process tree is killed. Output is tail-capped at 6500
characters.

### `web_search`

Search the web through the configured backend. The preview shows the backend
name and the exact query.

| Argument | Type | Default | Notes |
| :--- | :--- | :--- | :--- |
| `query` | string | required | Search query |
| `max_results` | integer | `5` | 1 to 8 |

With no backend configured, the tool returns a clear error naming the settings
to add. Results are wrapped as untrusted content.

### `fetch_url`

Download a public http(s) page and return readable text. The preview shows the
exact URL.

| Argument | Type | Notes |
| :--- | :--- | :--- |
| `url` | string | Exact http(s) URL |

Private, local, link-local, and cloud metadata addresses are hard-blocked,
including after redirects. Timeout: 15 seconds. Output is wrapped as untrusted
content.

## Slash commands

| Command | What it does |
| :--- | :--- |
| `/help` | List slash commands |
| `/mode [ask\|plan\|trusted\|locked]` | Show or switch permission mode |
| `/tools [select ...]` | Show active tools and MCP selection |
| `/rules` | Show active and dropped rules |
| `/context` | Show the token budget |
| `/compact` | Compact conversation history now |
| `/clear` | Start a fresh session |
| `/resume <id>` | Resume a saved session |
| `/sessions` | List saved sessions for this workspace |
| `/undo` | Preview and restore the latest backup |
| `/expand` | Show the last collapsed tool output in full |
| `/log` | Show the audit log path and recent entries |
| `/config` | Show effective config and winning sources |
| `/provider [name] [model]` | Show or switch provider |
| `/model <name>` | Switch model for the current provider |
| `/preset [name]` | Show or switch model preset |
| `/grants [clear\|revoke ...]` | Show or change session grants |
| `/mcp [restart [name]]` | Show MCP servers or restart one |
| `/models` | List active model and presets |
| `/rule <text>` | Add a session rule |
| `/remember <text>` | Save a project memory fact |
| `/exit`, `/quit` | Exit Butter |

## Tool budget

`/tools` shows the built-in tools and the MCP slot budget. Built-ins use up to
10 slots; MCP tools get up to 6 slots, for a total of 16 tools per request. By
default no MCP tool is active until you select it with `/tools select`.
