# Recording Script — 90-second Demo

This page gives the exact steps to record the README demo GIF and the launch
recording. The README recording slot is a `TODO(user):` placeholder until the
recording exists.

## What to prepare

1. A clean sample workspace (for example a copy of
   `tests/fixtures/sample_repo`).
2. Ollama running, with `qwen2.5-coder:3b` pulled (`ollama pull
   qwen2.5-coder:3b`).
3. A terminal window at 100 columns x 30 rows, font size readable at 720p.
4. Clear local state so the session starts fresh:
   remove `.butter/sessions/` inside the sample workspace only.
   Do not delete your real `~/.butter` data.

## Recording steps (about 90 seconds)

Record with a screen recorder (for example Xbox Game Bar on Windows, or
`asciinema` + a GIF converter). Keep the clip under 90 seconds.

1. **Show the version (3 s).**

   ```bash
   butter --version
   ```

   Expected: `butter 0.1.0`.

2. **Start Butter in the sample workspace (5 s).**

   ```bash
   cd <sample-workspace>
   butter --model qwen2.5-coder:3b
   ```

   Expected first lines: the `Butter v0.1.0 | model: ... | rules: 1 |
   workspace: ...` banner, then `Type a prompt to begin, or 'exit' / Ctrl+C to
   quit.`

3. **Ask for a small edit (30-45 s).**

   ```text
   butter> Add a short docstring to the function in calc.py.
   ```

   Show the read tools running, then the **Permission Required (WRITE)** panel
   with the full diff. Answer `y`. Show the `[tool] edit_file(...)` line and the
   final summary.

4. **Show undo (10 s).**

   ```text
   butter> /undo
   ```

   Show the preview and answer `y`. The file returns to its original text.

5. **Show plan mode (10 s).**

   ```text
   butter> /mode plan
   butter> Rename the variable x to total in calc.py.
   ```

   Show that Butter explains the plan and does not write. Switch back with
   `/mode ask` if you continue.

6. **Quit (2 s).**

   ```text
   butter> /exit
   ```

7. **Save the recording.** Put the GIF (under 5 MB if possible) in `docs/` and
   replace the `TODO(user):` line in `README.md` with an image link, for
   example `![Butter demo](docs/demo.gif)`.

## Cut points

- Cut waits longer than 5 seconds, but keep one full permission prompt and one
  diff visible.
- Do not cut the `/undo` confirmation; that is the trust moment.
- Do not add captions that claim benchmark numbers; the README benchmark table
  is separate.

## After recording

- Run the steps once without recording to confirm the prompts match the
  installed version.
- If the model picks a different tool on the day (small models are not
  deterministic), retake step 3 or use a clearer prompt such as
  `Edit calc.py: rename x to total.`.
