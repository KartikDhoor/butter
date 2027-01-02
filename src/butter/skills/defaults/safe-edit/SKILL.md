---
name: safe-edit
description: Make surgical edits to existing files without breaking unrelated code.
triggers: [edit, fix, refactor, update, bug]
---
## compact
1. Call `read_file` on the target line range before calling `edit_file`.
2. Replace the smallest exact block needed; never rewrite the whole file.
3. Re-run tests or syntax checks after editing.

## full
1. Locate the exact symbol or block with `search_files` and read surrounding lines with `read_file`.
2. Use `edit_file` with an exact `old_text` snippet including indentation, keeping unrelated code intact.
3. Verify the change with tests or linter commands via `run_command`.
