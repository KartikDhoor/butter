# BUTTER Part 13: Attachments and OCR, Fit-to-Context Engine, Search (SearXNG) and MCP, VS Code Panels, Rules/Skills Audit, Cloud-Safe Tiers

> **Status:** Planned (Blocks 13A–13K). Paste ONE BLOCK AT A TIME into Antigravity (13A first). After each block: run the block's tests, commit, push, and send the report table.

---

## 0. Operating rules for the coding agent (apply to every block)

1. **Be conservative.** If a change could break existing behaviour or tests, do NOT make it; list it under `"Skipped (risk)"` with the reason. Verify in the code first and report `"already fine"` when it is.
2. **Small models (1.5B to 7B) are the priority**, but NOTHING in this part may change what cloud or bigger models (DeepSeek, Gemini, Claude API, 32B+ local) receive unless the feature is used. Add a golden test per block: with no attachment, no search, no MCP, the provider payload for a cloud profile is byte-identical to before.
3. **Every new feature is behind a `ModelProfile` capability flag or a config switch.** Defaults must keep today's behaviour when the dependency is missing (optional extras, lazy imports, clear `"not installed"` message, never a crash).
4. **Security (do not weaken):** attachments and OCR text are UNTRUSTED content (wrap in the existing `UNTRUSTED_CONTENT` markers); sensitive files (`.env`, keys, credentials) can never be attached or sent; `.butter/` and `.git/` stay internal (the model reads attachments only through the new tool, never by path); per-workspace isolation; permission modes `Ask/Auto/Full/Locked` are honoured; cloud payloads go through the outbound guard.
5. **Windows first** (paths, CRLF, file locks, long paths), Linux second. CI matrix is Windows and Ubuntu x Python 3.11/3.12/3.13: every new dependency must have wheels for all six or be an optional extra with a graceful fallback.
6. **Token honesty:** anything the model is told must come from real tool results. Extend the existing `"Actions:"` truth footer for new actions (`attached`, `extracted`, `digested`, `searched`).
7. **Verification & report:** Each step ends with `ruff`, `mypy`, related `pytest`. Each block ends with a full run of its test files and a report table: `Done / Already fine / Skipped (risk)`, tests run, files changed, and `"extension changed? yes/no"` (rebuild the VSIX when yes).

---

## 1. What exists today (verified in repo)

- **Attachments:** only text files by path. `serve.py: prepare_prompt_with_attachments` inlines files with a per-file character budget; `chatView.ts` keeps `attachedFiles` (path only) from the `@` picker. No images, no PDF, no OCR, no paste or drag and drop, no upload from the browser side.
- **Context fit:** `agent/budget.py` has zones, history compaction (70% trigger), tool-result demotion. It does not know about large attachments.
- **Rules:** `rules/loader.py` plus one default file `rules/defaults/01_small_model_rules.md` (12 rules, ~300 tokens).
- **Skills:** `skills/loader.py` (compact/full tiers, triggers). Wired at the entry points only: `cli.py` and `serve.py` call `select_skills_for_prompt(..., window_tokens=...)`. Not yet verified live that a skill reaches a 3B prompt in compact form.
- **Search:** `search_backend.py` has DuckDuckGoLite, Tavily, Exa. No SearXNG, no `ddgs`. `tools/web_search.py` is the tool. Config: `[web] search_backend` in `~/.butter/config.toml`.
- **MCP:** `mcp/` (client, manager, config, policy, loop) and `/mcp` in the CLI. The extension only shows a hint to edit `.butter/config.toml`.
- **VS Code:** one webview (`chatView.ts`) with inner panels `cmdPanel`, `historyPanel`, `modesPanel`, `rulesPanel`, `settingsPanel`. Other files: `extension.ts`, `serveClient.ts`, `editorContext.ts`, `hunkReview.ts`, `modelPicker.ts`, `butterTerminal.ts`.

## 2. Facts checked on the web (re-verify before relying on a number)

- **RapidOCR:** current recommended install is `pip install rapidocr onnxruntime` (older `rapidocr-onnxruntime` lists Python `<3.13`, so do NOT use it; confirm `rapidocr` wheels on 3.13 in CI).
- **Ollama multimodal:** Gemma 3, Llama 4, Qwen VL families (`Qwen2.5-VL` 3B/7B/72B) are roughly 3–6 GB. On a laptop already using 5.5 GB for the 7B coder (50% CPU/GPU), a second model means unload/reload (slow). Default image path is OCR; vision model is opt-in and sequential.
- **SearXNG:** JSON API is OFF by default (`html` only). Must enable `search: formats: [html, json]` in `settings.yml` or API returns HTTP 403. Docker is the supported easy route; official non-Docker steps target Linux servers. `simplexng` on PyPI is an optional third-party wrapper (pin version, read code before use).
- **Claude API:** accepts images (PNG, JPEG, GIF first frame, WebP) and PDFs as content blocks (PDF pages converted to images + text; dense PDFs can fill the context window before the page limit), plus a native web search tool. For Claude we send native blocks and skip OCR.

## 3. Defaults chosen (tell me to change any)

- **D1** Image understanding for small local models: OCR (RapidOCR, optional extra) by default; vision model via Ollama only when the user picks one.
- **D2** PDF: text layer first (`pypdf` or `pdfminer.six`, permissive licences; avoid PyMuPDF/AGPL); scanned pages rendered with `pypdfium2` then OCR. Page cap 30 per attachment (configurable).
- **D3** Search default: built-in `ddgs` (pure pip, no server, no Docker), then SearXNG if configured, then Tavily/Exa if keys exist. SearXNG is the recommended "power" backend, managed by Butter (Docker if found).
- **D4** Large attachment strategy: never inline beyond budget; store on disk in `.butter/attachments/`, give the model a digest plus a `read_attachment` tool.
- **D5** MCP tools are hidden from models with windows `<= 8k` unless the user enables them for that session (token cost).
- **D6** Cloud: native image/PDF blocks only for providers that support them (Claude, Gemini); DeepSeek text path. Cost confirmation before sending large attachments to a paid API.

---

## BLOCK 13A: Carry-over fixes from the live runs (do this first, small)

- **Step 1.** Model shown = model running. Make the SERVER the only source of truth: the webview shows `"connecting..."` until `GET /settings` answers, never a hardcoded label; `butter serve --model` flag (add if missing); after `setModel` the reply carries the real `provider.model` and the pill is updated from it; heartbeat model mismatch shows a visible warning. Check for a race (settings message arriving before the webview script is ready). Test: unit test for the race, plus a manual fresh-start check.
- **Step 2.** Read-only questions must finish. For read-only questions (`_is_read_only_question`), if the answer ends with future-intent text (`"Next,"`, `"Let's"`, `"I will"`) and fewer than 2 read tools ran, nudge once: `"Call read_file now, then answer the question."` Test both paths.
- **Step 3.** Named-file mismatch footer. Compare file names in the prompt (regex for `name.ext`) versus paths written. If a named file was not written, or a written file was not named in a `"create/write <file>"` prompt, add to the footer: `"Note: you named test_calc.py but it was not written; calc.py was written."` Do not block the write. Tests.
- **Step 4.** Footer polish: fix trailing semicolon (`"Actions: wrote test_calc.py;"`) caused by empty `truth_log` entry or joined empty note. Test.
- **Step 5.** Slow 7B on laptops (report only): what `num_ctx` and `keep_alive` Butter sends, whether the system prompt is re-sent fully each turn (Ollama prompt cache reuse needs a stable prefix), and whether the tool schema block can be shortened when few tools are visible. List safe options (keep 7B at 6144; do not raise it).
- **Step 5b.** Context meter versus reality: check whether (a) the meter counts full schemas while the provider sends compact ones, or (b) the provider sends full descriptions on 3B. Verify with `prompt_eval_count`, fix whichever is wrong, and show the breakdown (`system`, `rules`, `tools`, `memory`, `pinned`, `other`) in the meter tooltip.
- **Step 5c.** Lean tier for windows `<= 6144`: move to a lean prompt for small windows (shorter tool descriptions, drop inapplicable guidelines, merge rules 1–12 into the 6 that matter most for 3B; target `< 1,200` tokens at 6144) while keeping full tier for `>= 8192` and cloud (golden test).
- **Step 6.** Prompt-injection check for new nudges (`"You did not call any tool"`, `"You stopped early"`): ensure they are never triggered by text inside `UNTRUSTED_CONTENT`. Test with a fake tool result containing `"Let's run..."`.
- **Step 7.** Block test run: all touched test files, plus the full suite in the background. List known failures separately (`test_health_doctor` x2, timing tests).
- **Step 8.** Report table. State whether the extension changed.

---

## BLOCK 13B: Attachment model and store (no UI yet)

- **Step 9.** New package `src/butter/attachments/` with `models.py`: `Attachment(id, kind[text|code|pdf|docx|xlsx|csv|image|other], name, source[picker|drop|paste|cli|path], sha256, bytes, created_at, status, pages, tokens_estimate, extractor, warnings)`. Stable id = short hash of content.
- **Step 10.** `store.py`: per-workspace store in `<workspace>/.butter/attachments/<id>/` with `original.*`, `text.md`, `chunks.jsonl`, `digest.md`, `meta.json`. Dedupe by `sha256`. Size caps: 25 MB per file, 100 MB store, oldest-first cleanup (14 days unless referenced). Atomic writes. Windows long-path safe.
- **Step 11.** Safety gate `attachments/policy.py`: reject sensitive names and content (reuse `@` picker / outbound guard rules), block paths outside the workspace unless picked in the file dialog (then COPY into store, never reference original path), reject executables and archives by default, zip-bomb/decompression limits, image pixel limit, PDF page limit, timeouts per extractor.
- **Step 12.** Untrusted wrapping: every extracted text returned to the model is wrapped in `UNTRUSTED_CONTENT` markers with `source`, `id`, and `"digest|exact"` mode. Add prompt-injection tests.
- **Step 13.** `ModelProfile` capability fields: `supports_images: bool`, `supports_pdf: bool`, `attachment_mode: "extract"|"native"`, `max_attachment_tokens`. Defaults: local text models `extract`; Claude and Gemini `native`; DeepSeek `extract`.
- **Step 14.** Token estimate function for attachments (`estimate_tokens`; images estimated after OCR; native images use a documented fixed estimate per provider).
- **Step 15.** Audit log entry for every attach/read (path hash, id, bytes), no content.
- **Step 16.** Tests: store round trip, dedupe, retention, sensitive rejection, path traversal, Windows path cases, corrupted files.

---

## BLOCK 13C: Extractors (text, code, PDF, Office, images)

- **Step 17.** Extractor interface `Extractor.extract(path, limits) -> ExtractResult(text_md, pages[], warnings, confidence)`; registry by extension and sniffed type. Lazy imports; missing dependency = clear `"install butter[docs]"` message.
- **Step 18.** Text/code/markdown/csv/json/yaml: encoding detection (UTF-8, UTF-8-BOM, UTF-16, Latin-1 fallback), keep CRLF info, code files get an outline (`tools/outline.py`) as the first section of the digest.
- **Step 19.** PDF (extra `butter[docs]`): `pypdf` or `pdfminer.six` for text layer, `[page N]` markers, simple table preservation, header/footer deduplication. Detect scanned pages and mark for OCR.
- **Step 20.** Scanned PDF and images: render with `pypdfium2` (page limit, DPI 150–200), then OCR page-by-page, freeing memory. Progress events.
- **Step 21.** OCR engine wrapper `ocr.py` (extra `butter[ocr]`): RapidOCR with `onnxruntime` CPU; singleton lazy init (`"loading OCR"`); returns text + per-line confidence + low-confidence warning in digest. Pre-processing: downscale large images, grayscale, optional deskew. Verify Python 3.13 wheels in CI.
- **Step 22.** Vision option (off by default): `[attachments] vision_model = "qwen2.5vl:3b"`. Sequential swap (`keep_alive=0` unload coder -> load vision -> describe/transcribe once -> cache -> unload -> reload coder). Warn on low-memory machines; never auto-run below free memory threshold.
- **Step 23.** DOCX and XLSX (extra `butter[docs]`): `python-docx` and `openpyxl` read-only; cap rows/columns; formulas as values + formula text; macros never executed. HTML: reuse `tools/fetch_url.py: _html_to_text` + main-content selection.
- **Step 24.** Normalized markdown output with stable chunk boundaries (heading, page, function), target 300–500 tokens/chunk, overlap 40 tokens. `chunks.jsonl` keeps page/line ranges.
- **Step 25.** Per-extractor tests with tiny generated fixtures (text PDF, scanned PDF, PNG with text, DOCX, XLSX, CSV, Latin-1, 0-byte, password-protected PDF, malformed PDF).
- **Step 26.** Performance budget test (30-page text PDF); skip OCR tests cleanly when extra is missing.

---

## BLOCK 13D: Fit-to-Context engine (small window, big document)

- **Step 27.** Budget solver `attachments/fit.py`: `attachment_budget = window - fixed_overhead - output_reserve - min_history - memory/pinned`, using real numbers from `agent/budget.py`. Returns `inline | outline+retrieval | digest | map-reduce`.
- **Step 28.** Level 0 inline: inline exact text wrapped as untrusted if it fits budget.
- **Step 29.** Level 1 structure: headings, function outlines, table headers, page titles (no model call), always first.
- **Step 30.** Level 2 retrieval: pure-Python BM25 over chunks; `read_attachment(id, chunk|range|query)` tool scaled by window (~1500 chars on 6k windows). Cite chunk ids.
- **Step 31.** Level 3 digest (map-reduce): sequential ~120-token chunk digests with the SELECTED model, cached by chunk hash; tree reduction; cancellable, progress events (`"digesting 7/18"`), resumable. Labelled `"Based on digests of N chunks, not exact text"`.
- **Step 32.** Iterative re-fit: on context-length error (including Ollama `prompt_eval_count` vs `num_ctx` truncation), drop one level (`inline -> retrieval -> digest`), shrink chunk caps by 30%, retry up to 3 times, then report clearly.
- **Step 33.** Compaction interaction: exclude attachment content from history compaction; keep pinned attachment list (`id, name, mode, tokens`, max 150 tokens).
- **Step 34.** Tests with fake small-window provider (3 MB text, 200-page PDF, 40 images) + cloud regression test (inlines within large window).

---

## BLOCK 13E: UI and CLI parity for attachments

- **Step 35–40 (VS Code):** paperclip attach button (`showOpenDialog`, authenticated upload), drag-and-drop + clipboard image paste with drop overlay, attachment chips (status, remove, preview, retry), transcript chips + `"Used attachment X (...)"` card integrated with truth footer, `attachment_progress`/`ready`/`failed` SSE events + Stop cancellation, `@` picker `"Recent attachments"` section.
- **Step 41 (CLI):** `/attach <path>...`, `butter ask --attach file`, `/attachments`, `/detach <id>`, progress bar + Ctrl+C cancel.
- **Step 42 (Tests & manual checklist):** extension tests (chip lifecycle, drag/drop, paste), `serve.py` upload/security tests, CLI command tests, manual checklist.

---

## BLOCK 13F: Rules and Skills audit for small models

- **Step 43.** `butter doctor context` (CLI) + `"Context"` panel in VS Code using the real agent token breakdown.
- **Step 44.** Rules audit: verify default 12 rules fit `min(1500, 18% of window)`, workspace rules override/extend, per-path rules load only for touched paths, priority-order dropping on tiny windows (4096, 6144, 8192, 32768).
- **Step 45.** Skills audit: capture provider payload on both CLI and serve paths; confirm `## compact` for 3B/6144, `## full` for 32B/cloud, truncated fallback, trigger matching, and zone budget.
- **Step 46.** Ship 3 built-in small-model skills (`<120` tokens compact): `write-and-run-tests`, `safe-edit`, `find-in-repo` (off under 5k unless triggered).
- **Step 47.** Conditional feature rules (~60 tokens total, injected only when attachments or search are active).
- **Step 48.** Measured token table for 3B (`6144`), 7B (`6144` & `8192`), 32B (`16384`), cloud (`65536`).

---

## BLOCK 13G: Web search (ddgs + managed SearXNG)

- **Step 49–51.** Add `DdgsBackend` (`butter[search]`), `SearxngBackend` (`http://127.0.0.1:8888`, 403/connection-refused hints), and configurable fallback chain (`["searxng", "ddgs", "tavily", "exa"]`) with 5-minute circuit breaker.
- **Step 52–53.** Managed SearXNG (`butter search setup|start|stop|status|doctor`): Docker route (`~/.butter/searxng/settings.yml` with `json` enabled, `127.0.0.1` only), optional `simplexng` after prompt, or `ddgs` fallback. Idempotent `~/.butter/search_state.json`; `butter serve` lifecycle + VS Code status chip.
- **Step 54–58.** Small-model formatting (3–5 results, ~100 tokens each, domain/URL dedupe, `[web] block_domains`, `freshness`, untrusted labelling), `fetch_url` main-content + window cap + net guard, 24h sqlite cache + max 3 searches/turn under 8B, memory safety, and local fake-server tests.

---

## BLOCK 13H: MCP without token bloat

- **Step 59–64.** `butter mcp add <preset>` (`searxng`, `fetch`, `filesystem`) + `list|remove|test`, schema trimming (120-char descriptions, compact mode), hidden for `<= 8k` unless enabled or keyword-matched (BM25 top-3), `mcp/policy.py` allowlist/timeouts/untrusted wrapping, fake stdio MCP server tests, and token cost report (0, 3, 10 MCP tools on 6144).

---

## BLOCK 13I: VS Code panels redesign (wait for screenshots before changing visuals)

- **Step 65.** Audit `cmdPanel`, `historyPanel`, `modesPanel`, `rulesPanel`, `settingsPanel` at 300/400/600 px (dark & light) and produce a one-page redesign proposal before coding.
- **Step 66–72b.** Shared `--vscode-*` design system + codicons, unified tabbed drawer (`Sessions`, `Context`, `Rules and Skills`, `Modes`, `Search and MCP`, `Settings`), unit tests, and screenshot checklist.

---

## BLOCK 13J: Cloud and bigger models

- **Step 73–78.** Data-driven capability table in `profiles.py`, native image/PDF content blocks for Claude & Gemini (with cost confirm above threshold), DeepSeek extract path + stable prefix caching, optional `[web] native_search`, golden payload snapshot tests (byte-identical when unused), and mid-session model switching (`3B -> Claude -> 3B`).

---

## BLOCK 13K: Quality gates, docs, release

- **Step 79–84.** CI matrix jobs (core vs `ocr`/`docs`/`search` extras + coverage gates), `docs/live-test-part13.md`, user guide & troubleshooting/privacy docs, separate-process OCR memory cap, config kill switches (`[attachments] enabled`, `[web] search_chain`, `[mcp] enabled`), and final report.

---

## Open Questions (defaults in Section 3 apply if unanswered)

- **Q1:** Vision model option now (3–6 GB extra + model swap), or OCR only for the first release?
- **Q2:** Is Docker Desktop acceptable for SearXNG, or must search work with zero extra programs (`ddgs` default)?
- **Q3:** Which file types matter first: images, PDF, DOCX, XLSX, others?
- **Q4:** Maximum PDF pages usually attached (default cap 30)?
- **Q5:** For cloud APIs: ask before every large attachment, or only above the cost threshold?
- **Q6:** Share screenshots of any VS Code panels (`sessions`, `rules`, `modes`, `settings`, `commands`) before Block 13I.
