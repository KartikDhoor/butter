# Permissions Guide

Butter asks before it changes files, runs commands, or uses the network. This
page explains the risk classes, modes, grants, denylist, and what Butter does
not protect against.

## Risk classes

Every tool declares one risk class. The permission prompt shows it.

| Risk | Color in prompt | Tools | Default in `ask` mode |
| :--- | :--- | :--- | :--- |
| `read` | green | `list_files`, `read_file`, `search_files` | Allowed without a prompt |
| `write` | yellow | `write_file`, `edit_file` | Prompt with a full preview/diff |
| `exec` | red | `run_command` | Prompt with the full command and working directory |
| `network` | blue | `web_search`, `fetch_url` | Prompt; private and local addresses are blocked before the prompt |
| `mcp` | magenta | MCP tools unless marked read-only | Always prompts, even in `trusted` mode |

## Permission modes

Set the mode with `--mode ask|plan|trusted|locked` at startup, or switch inside
a session with `/mode <name>`.

| Mode | Reads | Writes | Commands | Network | MCP |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `ask` (default) | auto-allow | prompt | prompt | prompt | prompt |
| `plan` | auto-allow | blocked (tool not exposed) | blocked | blocked | read-only MCP tools only |
| `trusted` | auto-allow | auto-allow | prompt | prompt | prompt |
| `locked` | auto-allow | prompt | prompt | prompt | prompt |

Notes on `locked` and `trusted`:

- In `locked` mode, non-read tools still prompt. **A `y` answer still allows
  that one call.** Do not use `locked` as a sandbox; use `plan` mode for
  read-only work.
- In `trusted` mode, `write` tools run without a prompt. Sensitive files and
  hard blocks still stop or prompt. `exec`, `network`, and MCP tools still
  prompt.
- In `plan` mode, the tool list sent to the model contains only `read` tools,
  and the permission engine refuses non-read calls anyway.

`/mode plan` prints:

```text
[mode] Switched to 'plan' mode (read-only tools only).
```

## Prompt choices

When Butter asks, the prompt lists the choices:

- `y` — allow this one call.
- `n` — deny this call.
- `a` — always allow (when offered).
- `x` — deny and stop the task.

What `a` does depends on the tool:

- **Write/exec tools:** remembers a session grant for that tool name.
- **`fetch_url`:** remembers a domain grant for the exact host **and port**
  (for example `example.com:443`). An https grant does not cover http, and a
  `:443` grant does not cover `:8080`.
- **`web_search`:** allows once only; no blanket network grant exists.
- **MCP tools:** allows once only; no blanket MCP grant exists.
- **Sensitive files:** the `a` choice is not offered.

Session grants live in memory only. They do not survive a restart.

## Grants

Inside a session:

```text
butter> /grants
butter> /grants revoke example.com
butter> /grants revoke https://docs.python.org/3/
butter> /grants clear
```

- `/grants` lists active tool grants and domain grants.
- `/grants revoke <host[:port]>` removes fetch domain grants for that host (all
  ports if no port is given) or that exact `host:port`.
- `/grants clear` removes all session grants.

Example fresh output:

```text
[grants] No active session grants.
```

## Sensitive files

By default, these path patterns always require an explicit approval prompt with
the warning `Sensitive file access requires explicit approval: <path>`. The
prompt has no `a` choice, and grants and modes do not skip it:

`.env`, `.env.*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `id_rsa*`, `id_ed25519*`,
`id_ecdsa*`, `.git/config`, `*/.git/config`, `.butter/config*`, `.npmrc`,
`.pypirc`, `.netrc`.

The `MEMORY.md` file inside the workspace is user-owned: `write_file` and
`edit_file` are hard-blocked on it, and the shell denylist blocks common shell
writes to `memory.md`. Use `/remember` to change it.

## Hard blocks (no prompt)

These are refused before any prompt, so no mode or grant can bypass them:

- **Path escape:** any path that resolves outside the workspace root (including
  symlinks and short names).
- **Denylist:** dangerous shell commands, matched after normalization
  (whitespace, quotes, case, and environment-variable expansion).
- **Private or local addresses:** `fetch_url` to loopback, private ranges,
  link-local and cloud metadata addresses. Redirects are re-checked, so an
  allowed URL cannot redirect into a private address.
- **Non-http(s) schemes:** `fetch_url` accepts only `http` and `https`.

The built-in shell denylist covers these categories:

| Category | Examples |
| :--- | :--- |
| destructive-delete | `rm -rf /`, `rm -rf ~`, `Remove-Item C:\ -Recurse`, `del /s` on system paths |
| disk-format | `format C:`, `Format-Volume`, `diskpart`, `fdisk`, `mkfs`, `dd ... of=/dev/...` |
| registry-edit | `reg delete`, `reg import`, `Remove-Item HKLM:` |
| system-power | `shutdown`, `Restart-Computer`, `Stop-Computer`, `reboot`, `halt`, `poweroff`, `init 0/6` |
| pipe-to-shell | `curl ... \| sh`, `iwr ... \| iex`, `wget ... \| bash` |
| credential-exfil | network tools combined with `.env`, `id_rsa`, `.pem`, `.key`, `.git/config`, `/etc/shadow` |
| memory-file | shell redirects/copies/edits to `memory.md` |

## Standing command prefixes

The permission engine supports `allowed_command_prefixes` (a list of command
prefixes configured in code). A command that equals a prefix or starts with the
prefix plus a space is auto-allowed in `ask`/`trusted` mode. This is not
exposed as a CLI flag in this version.

## Offline and no-web

- `--offline` disables all network tools (`web_search`, `fetch_url`), disables
  MCP servers marked `network=true`, and refuses any provider other than
  `ollama`. It also refuses a non-local Ollama URL.
- `--no-web` disables network tools and network MCP servers, but allows cloud
  providers.

## What Butter does not protect against

- **Approved commands run with your full user privileges.** Butter is not a
  sandbox. Use a container or VM for untrusted repositories.
- **The denylist is a safety net, not a guarantee.** A human reading the full
  command in the prompt is the primary control.
- **Approved writes and commands can do anything you can do.** Backups help
  with `/undo` for `write_file`/`edit_file`; they do not cover shell commands or
  external MCP tools.
- **Web content is untrusted.** Butter wraps fetched and MCP text in an
  untrusted-content marker, but you should still review what the agent wants to
  do next.
- **Small models make mistakes.** Use `plan` mode for delicate work.

## Common problems

- **The prompt says `Blocked address: ...; Butter cannot fetch ...`** The URL
  points to localhost, a private range, link-local, or cloud metadata. This is
  a hard block; pick a public URL.
- **The prompt says `Blocked by denylist: ...`** The command matched a
  dangerous pattern. Run a smaller, safer command yourself.
- **`Blocked: path outside workspace`** Paths are resolved against the
  workspace root, with symlinks followed. Use a path inside the workspace.
- **My grant disappeared.** Session grants are in memory. They clear on exit
  and with `/grants clear`.
- **`/mode` says the policy does not support mode switching.** A custom
  `PermissionPolicy` was injected instead of `PermissionEngine`. The CLI always
  uses `PermissionEngine`.
