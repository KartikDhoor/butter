---
name: find-in-repo
description: Locate files and symbols quickly without reading whole files.
triggers: [find, search, where, locate, symbol]
---
## compact
1. Use `list_files(path=".")` for layout and `search_files` for symbol names.
2. Call `get_file_outline` on files >200 lines, then `read_file` with `start_line`/`end_line`.

## full
1. Start with `list_files` to see the project structure, avoiding guesses.
2. Use `search_files` with an exact identifier or regex to jump to definitions and call sites.
3. Use `get_file_outline` on large files before reading specific line ranges with `read_file`.
