# Getting Started

This walkthrough takes you from zero to a first successful session. It matches
the commands in the README. All commands in this page were run on Windows 11
with Python 3.13 and Ollama 0.20.7.

## 1. Install Butter from the checkout (about 2 minutes)

From the repository root:

```bash
python -m venv .venv
.venv\Scripts\activate
python -m pip install -e .
butter --version
```

Expected output:

```text
butter 0.1.0
```

`python -m butter --version` prints the same text.

## 2. Make sure Ollama has a model

```bash
ollama list
ollama pull qwen2.5-coder:3b
```

Expected: `qwen2.5-coder:3b` appears in the list (about 1.9 GB).

## 3. Open your project

Pick any small project folder and start Butter there:

```bash
cd my-project
butter --model qwen2.5-coder:3b
```

Expected startup lines (the session id and workspace path differ for you):

```text
Butter v0.1.0 | model: qwen2.5-coder:3b | rules: 1 | workspace: C:/path/to/my-project
[session] Started new session 20261220_155538_daa2c9.
Type a prompt to begin, or 'exit' / Ctrl+C to quit.
```

The first line shows the version, the model, how many rules loaded, and the
workspace root. `rules: 1` means the one built-in small-model rule file loaded.

## 4. Your first prompt

Type at `butter>`:

```text
butter> Say hello in one short sentence.
```

Butter talks to Ollama, streams the answer, and saves the session under
`.butter/sessions/` inside the project. The same run in plain mode looked like
this when the model decided to call a tool:

```text
butter> Say hello in one short sentence.

+--- Permission Required (WRITE) ---+
| Tool:    write_file
| Risk:    write
| Preview: New file hello.txt (1 lines):
Hello, world!
| Reason:  Confirmation required for write tool.
| Choices: [y] allow once  [n] deny  [a] always allow  [x] deny and stop
+------------------------------------------+
Allow? [y/n/a/x]:
```

Answer `y` to allow once, `n` to deny, `a` to allow the same tool for the rest
of this session, or `x` to deny and stop the task. In the run above the answer
was `exit`, so the write was denied and Butter showed the denial result.

## 5. Switch modes

```text
butter> /mode plan
```

Expected: `[mode] Switched to 'plan' mode (read-only tools only).`
In plan mode the model only sees read tools, so it cannot write or run
commands. Switch back with `/mode ask`.

## 6. Inspect the session

```text
butter> /rules
butter> /context
butter> /tools
butter> /exit
```

- `/rules` shows the active rules, their source, and token size.
- `/context` shows the token budget for the system prompt, rules, tools, and
  history.
- `/tools` shows the tool list and the MCP slot budget.
- `/exit` leaves Butter. The session is saved.

Start Butter again in the same folder and it resumes the latest session. Use
`--new` to start a fresh one, or `--resume <id>` to pick a saved session.

## 7. Optional: cloud provider

```bash
set GEMINI_API_KEY=your-key-here
butter --provider gemini
```

Or inside a session:

```text
butter> /provider gemini
```

Butter never writes your key to a log. See [`providers.md`](providers.md).

## Optional: offline mode

```bash
butter --offline
```

Expected extra line at startup:

```text
Offline mode: network tools disabled, local provider only.
```

Offline mode also refuses any provider name other than `ollama` and refuses an
Ollama URL that is not localhost.

## Where your data lives

Butter writes project data under `.butter/` in the workspace:

- `.butter/sessions/` — session history
- `.butter/backups/` — pre-edit backups for `/undo`
- `.butter/log/` — audit log (secrets masked)
- `.butter/rules/` — your project rules (optional)

`.butter/.gitignore` contains `*`, so this folder is ignored by git inside the
project. The global rules folder is `~/.butter/rules/`.

## Common problems

- **`No API key found for provider ...`** Set the environment variable named in
  the error, or switch to `--provider ollama`.
- **Connection error to Ollama** Make sure `ollama list` works in the same
  terminal and the app is running. Default URL: `http://localhost:11434`.
- **Model not found** Run `ollama pull <model>` with the name shown in the
  error.
- **`butter` is not recognized** Activate the virtual environment where you
  installed Butter, or run `python -m butter`.

More fixes are in [`troubleshooting.md`](troubleshooting.md).

## Use Butter from an editor (VS Code)

Butter can take editor context with two flags:

```bash
butter --file src/calc.py "Explain this file."
butter --file src/calc.py --selection "return a + b" "Review this selection."
```

- `--file PATH` attaches a workspace file (UTF-8 text, cut at 20,000 characters).
  Paths outside the workspace or binary files are refused with exit code 2.
- `--selection TEXT` attaches selected text.
- With a single task, the context is added before the task. In interactive mode
  (`butter chat`), the context is added to the first prompt only.

Copy `examples/vscode/tasks.json` into `.vscode/tasks.json` of your project to
get three tasks: **Butter: Explain current file**, **Butter: Ask about
selection**, and **Butter: Chat in terminal**. The example assumes `butter` is
on PATH (see the install steps above). Run the tasks from **Terminal > Run
Task**.

### Automatic editor context (Phase 7)

The VS Code extension writes `.butter/editor-context.json` when you save or
change focus: the active file, up to 20 open tabs, and up to 50 diagnostics.
Butter reads it at session start and adds a short summary to the rules. Type
`/editor` to reload it after you open a new file. A broken file prints one
warning and the session continues; with no file, Butter behaves exactly as
before.

The extension never receives model output and never runs prompts.

### Share stable facts with Continue

`butter memory export --continue` writes `.continue/rules/butter-memory.md`
with facts tagged `stable` (or used 3 or more times), capped at about 600
tokens. Facts tagged `private` are never exported. The export is one way and
static: run it again to refresh. Butter never reads Continue's files.

To keep one GPU free, point both tools at one server. Start `llama-server` with
Butter, then run Butter again with attach mode (`--attach` or
`llama.attach = true`) so it never starts a second copy:

```bash
butter --provider llama --attach "Explain this file."
```
