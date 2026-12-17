## Session invariants
1. The devlog entry cites the Part/Section implemented.
2. Changes to permissions/, tools/executor.py, tools/repair.py, tools/hints.py, or the workspace guard need new tests in the same session.
3. Any new write tool follows the full write-tool checklist, calls BackupStore.create_backup() before writing, and has a pipeline-level test. Failure paths must not create backup entries.
4. Tools that read or search paths respect is_sensitive_path().
5. Command tools show the full command, enforce a timeout with tree kill, and are denylist-checked at Step 1.
6. Coverage floors, combined statement+branch, with raw counts and no rounding across a floor: permissions/ 100%, tools/ >= 95.5%, agent/ >= 96%.
7. pytest with coverage, ruff check ., and mypy src/butter all pass, run inside the activated `.venv` (`call D:\butter\.venv\Scripts\activate.bat`). No untracked source or test files before proposing a commit.
8. If a session touches model behavior, run a live [HW] check with qwen2.5-coder:3b and record the output verbatim in the devlog.
9. Test at the level where bugs show up: anything reachable from main() or a slash command needs a test through that entry point.
10. Manual checks must run long enough to hit the threshold they test.
11. Never assume an unconfirmed change. If the roadmap and the code disagree, report it and wait.
12. Secrets from config, environment or keyring must never appear in /config, error messages, verbose output, or the devlog. Session files store chat messages verbatim (see open follow-ups). Add a cli.main() test for each new secret-bearing setting.

## End-of-session format

Update docs/progress.md and docs/devlog.md. Show the diff. Add a "How to see it working" section for cmd.exe: call `D:\butter\.venv\Scripts\activate.bat`, `cd /d D:\butter-sandbox`, then `butter --new --workspace D:\butter-sandbox`. List exact commands and expected output, use `exit` (not `/exit`), give create and cleanup commands for sandbox files, tell me to press `n` on any edit I did not request, and not to chat after switching to a cloud preset. Wait for approval before committing with "Session X.Y: <what works now>.", then verify a clean tree, report the hash, and STOP.

## Open follow-ups
- Suppressing model narration before the permission prompt.
- `[e]` explain.
- Resumed-session old-history/tool-calling issue and rebuilding `messages[0]`.
- Bare `/rule` usage message.
- `AGENTS.md`/`.clinerules/` untrusted-content flag.
- Unifying `/rules` + `/context` on `TokenEstimator`.
- Calibration multiplier on static zones.
- Permission-panel diff missing trailing newline.
- 3B unrequested `edit_file` / `write_file` (seen in the 4.2 Exa live run: unrequested `write_file` of `utils.py`, denied by the user).
- Manual `/undo`.
- Compact tool description accuracy on 3B.
- Chat history saving messages verbatim (session files are not audit logs).
- `ContextOverflow`: force compaction then retry once (Part 3 Section 17.2) — not done in Session 3.12.
- Gemini signed-tool-call handoff: test live switching Gemini -> Ollama -> Gemini with real tool calls; unsigned local tool calls may be rejected by Gemini.
