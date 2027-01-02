# Butter Part 13 — Live Test & Troubleshooting Guide

## 1. Quick Verification Commands

- **Context budget check:** `butter doctor context`
- **Search setup & status:** `butter search status`, `butter search doctor`, `butter search start` / `butter search stop`
- **MCP presets:** `butter mcp add fetch`, `butter mcp list`, `butter mcp remove fetch`
- **CLI attachments:**
  - Interactive: `/attach path/to/doc.pdf`, `/attachments`, `/detach <id>`
  - One-shot: `butter "Summarize this file" --attach-file path/to/doc.pdf`

## 2. Optional Extras

```powershell
pip install -e ".[docs]"    # pypdf, python-docx, openpyxl, pypdfium2
pip install -e ".[ocr]"     # rapidocr, onnxruntime, pillow
pip install -e ".[search]"  # ddgs zero-server DuckDuckGo search
```

## 3. Kill Switches (`~/.butter/config.toml`)

```toml
[attachments]
enabled = true
vision_enabled = false

[web]
search_chain = ["searxng", "ddgs", "tavily", "exa"]

[mcp]
enabled = true
```

## 4. Privacy & Security Notes

- Workspace attachments are stored strictly inside `<workspace>/.butter/attachments/<id>/`.
- `.env`, keys, credentials, executables, archives, and `.butter/`/`.git/` paths are rejected.
- Extracted text is wrapped in `UNTRUSTED_CONTENT` markers; audit logs record only `id`, `path_hash`, and `bytes` (never file contents).
