# Planner & Web Search Guide (Phase 8 / v1.1.0-alpha)

## Optional Planner Role

The planner is **off by default** (`planner.mode = "off"`). All Phase 7
single-model behavior stays byte-identical until you opt in.

### Modes and Consent

| Setting | Values | Default | Notes |
| :--- | :--- | :--- | :--- |
| `planner.mode` | `off \| auto \| always` | `off` | `auto` routes 2+ files or multi-file cues to the planner; single-file tasks stay local. |
| `planner.approve` | `ask \| auto \| never` | `ask` | `ask` pauses for `[a/e/d/r/n]`; `never` saves the plan without calling the worker. |
| `planner.review` | `off \| unit \| final` | `unit` | Advisory review only; local permission prompts remain the gate. |
| `planner.confirm_send` | `true \| false` | `true` | Shows exact token count, file list, and SHA-256 before sending. |

Enable per project with `/planner consent` (creates `.butter/planner-consent.json`,
revoked anytime with `/planner revoke`). Preview without sending using
`/planner preview <task>` or probe your endpoint with `butter planner test`.

### Privacy Statement (Sections 10 & 11A.8)

- **Sent (after consent):** restated task text, workspace-relative file paths,
  file outlines (signatures/line numbers), compact rules summary, non-private
  recalled facts, and (for review/escalation) one capped diff or nearest region.
- **Never sent:** sensitive files (`.env`, keys, `.butter/config`), `.butter/planner-ignore`
  matches, `private`-tagged memory facts, API keys (masked as `[REDACTED]`),
  full conversation history, or untrusted web/MCP content (unless `planner.include_web = true`).
- **Web search privacy:** native SearXNG queries go only to your configured
  loopback instance (`http://127.0.0.1:8888`) and upstream engines; `fetch_url`
  never receives a loopback exemption.

### Cost & Troubleshooting

- View per-stage spend (`plan | unit | review | escalate`) with `/usage --by-stage`,
  estimated-vs-actual variance with `/usage --variance`, and web backend counts
  with `/usage --web`.
- **Caps:** `planner.max_plan_tokens`, `planner.max_task_tokens`, `usage.daily_usd_cap`,
  and `usage.weekly_token_budget`. Tripping a cap mid-task finishes the current
  unit cleanly and continues remaining units solo with one notice.
- **Peak hours:** `planner.peak_hours` (default `"00:30-16:30"` UTC for DeepSeek)
  shows local off-peak start in `/planner status`.
- **Failure fallback:** timeouts, 401/429s, or twice-invalid JSON fall back
  to solo execution without losing the session or leaving partial unit edits.
