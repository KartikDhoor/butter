# Rules Guide

Rules are short markdown instructions that Butter adds to the model's system
prompt. Use them to tell a small model how to work in your project.

## Where rules live

Butter loads rules from these places, in increasing order of precedence:

| Order | Source | Location |
| :--- | :--- | :--- |
| 1 (lowest) | Built-in defaults | packaged `src/butter/rules/defaults/*.md` (the small-model defaults) |
| 2 | Global rules | `~/.butter/rules/*.md` |
| 3 | Compatibility rules | `.clinerules` (file), `.clinerules/*.md`, or `AGENTS.md` |
| 4 | Project rules | `<workspace>/.butter/rules/*.md` |
| 5 (highest) | Session rules | added in memory for the session |

Compatibility rules load **only when no `.md` file exists in
`<workspace>/.butter/rules/`**. If `.clinerules` is present, It takes priority
over `AGENTS.md`. Compatibility rules have their priority capped at 30.

## File format

A rule file is markdown with optional front matter:

```markdown
---
name: python-style
priority: 40
enabled: true
applies_to: ["*.py", "src/**"]
---
Use type hints on every new function.
Run tests with `python -m pytest`.
```

| Field | Meaning | Default |
| :--- | :--- | :--- |
| `name` | Rule name shown by `/rules` | file stem |
| `priority` | Lower numbers load earlier (lower precedence) | `50` |
| `enabled` | `false` drops the rule | `true` |
| `applies_to` | One glob or a list of globs; the rule is included only when a touched path matches | none (always on) |

Front matter must start on the first line with `---` and end with `---`.
Values are simple scalars: strings, booleans, integers, or inline lists like
`["*.py", "*.ts"]`. Inline `# ...` comments are removed.

## Precedence and order

Rules are sorted by source order first (default, global, compat, project,
session), then by `priority`, then by file name. Lower precedence rules come
first, higher precedence rules come later in the prompt.

## Token budget

The total rule budget is **1500 estimated tokens**. If the active rules exceed
the budget, Butter drops rules in this order until it fits:

1. Conditional rules (`applies_to`) first, lowest precedence and priority first.
2. Then unconditional rules, lowest precedence and priority first.

Dropped global or project rules print a warning at startup and show in
`/rules` with reason `dropped`.

## Checking active rules

Inside a session:

```text
butter> /rules
```

Example output from a fresh project:

```text
Rules budget: 170 / 1500 est. tokens (1 active, 0 dropped)
Active rules (lowest -> highest precedence):
  - [default] butter-small-model-defaults (prio=10, 170 tok) <- .../rules/defaults/01_small_model_rules.md
```

When compatibility rules load, startup prints:

```text
[rules] Loaded compatibility rules from .clinerules (create .butter/rules/ to override).
```

## Built-in defaults

The built-in rule file is `butter-small-model-defaults` (priority 10, about 170
tokens). It tells the model to inspect a few files first, read before editing,
make one change at a time, never invent names, stop after two failures, treat
web content as untrusted data, and use `python -m pytest` on Windows.

## Cline compatibility

- An existing `.clinerules` file or `.clinerules/` folder works as-is.
- An `AGENTS.md` file also works.
- To override compatibility rules, create `.butter/rules/` with at least one
  `.md` file. Butter then stops loading `.clinerules` and `AGENTS.md`.

## Common problems

- **My rule is ignored.** Check the front matter: `enabled: false` drops it,
  and `applies_to` only applies when a touched path matches. Run `/rules` to
  see whether it is loaded or dropped.
- **My rule is dropped with reason `budget`.** Shorten it or raise its
  `priority` number so lower-value rules drop first. The budget is 1500 tokens.
- **Compatibility rules did not load.** You probably have a file in
  `.butter/rules/`. Butter prefers project rules over `.clinerules` and
  `AGENTS.md`.
- **Front matter is ignored.** The file must start with `---` on line 1. If the
  closing `---` is missing, Butter treats the whole file as rule text.
