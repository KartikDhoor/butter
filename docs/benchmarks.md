# Butter Hardware Benchmark Log

Recorded hardware benchmarks and performance tracking on target development hardware.

## Target Hardware Specifications
- **GPU:** NVIDIA GeForce GTX 1650 Ti (4,096 MiB VRAM)
- **System RAM:** 24 GB (23.37 GB visible)
- **Operating System:** Windows 11
- **Local Runtime:** Ollama 0.20.7 (`keep_alive=10m`, `num_parallel=1`, `max_loaded_models=1`)

---

## Benchmark Log Table

| Date | Model | Quant | num_ctx | Task / Prompt | Provider | TTFT (s) | Wall (s) | Tokens/s (Gen) | VRAM Used (MiB) | Sys RAM Avail | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 2026-11-29 | qwen2.5-coder:3b | Q4_K_M (~1.9 GB) | 4096 | "Say hello and name yourself in one sentence." | Ollama (native urllib) | 22.362 s | 22.777 s | 40.98 tok/s | 2,433 / 4,096 | 12.08 GB | Cold load into VRAM; 17 completion tokens; 100% GPU fit. |
| 2026-11-29 | qwen2.5-coder:3b | Q4_K_M (~1.9 GB) | 4096 | "Say hello and name yourself in one sentence." | Ollama (native urllib) | 2.891 s | 3.390 s | 34.05 tok/s | 2,433 / 4,096 | 12.01 GB | Warm call (`keep_alive=10m`); snappy response. |

---

## Observations & Findings (Session 0.6)
1. **GPU Fit:** `qwen2.5-coder:3b` uses ~2,433 MiB of VRAM, fitting fully within the 4 GB VRAM limit of the GTX 1650 Ti with ~1.5 GB headroom for KV cache and context expansion.
2. **Cold vs Warm Latency:**
   - Cold load: **22.36 s TTFT** (well within Part 5's expected 15–90s cold load window).
   - Warm latency: **2.89 s TTFT**, total time **3.39 s**, generating at **34–41 tokens/sec**.
3. **`keep_alive` impact:** The 10-minute keep-alive keeps the model resident in VRAM, eliminating the 20-second model loading penalty on successive turns.

---

## Validation Suite Results — Session 1.11 (2026-11-30)

**Hardware:** GTX 1650 Ti | **Model:** `qwen2.5-coder:3b` (Q4_K_M, ~1.9 GB) | **Ollama:** 0.20.7

### Pre-Fix Run (before wildcard search and tag-pattern parser fixes)

| # | Task | Status | Score | Turns | Calls | Time (s) | Key Failure |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | project_exploration | FAIL | 0.0 | 1 | 0 | ~6s | No tool calls; model answered without exploring |
| 2 | find_handle_functions | FAIL | 0.0 | 3 | 2 | 10.36s | `handle_*` wildcard not expanded in literal search mode |
| 3 | explain_config | PASS | 1.0 | 2 | 1 | 15.22s | All 7 settings identified correctly |
| 4 | find_fetch_user_usages | FAIL | 0.0 | 8 | 8 | 41.77s | Model output `<function_name>: search_files <arguments>: {...}` text; loop without results |

**Pre-fix total: 1.0/4 (73.35s wall time)**

### Bugs Fixed (Session 1.11)

| Bug | Root Cause | Fix |
| :--- | :--- | :--- |
| Task 2: `search_files({'pattern': 'handle_*'})` returned 0 matches | Literal `*` not expanded as glob in `SearchFilesTool` | Added `*`/`?` → regex in `read_tools.py` |
| Task 4: Model outputs `<function_name>: search_files\n<arguments>: {...}` as text | Small-model quirk — doesn't use proper tool call JSON | Added tag-pattern detector at top of `_extract_fallback_tool_calls()` in `ollama.py` |
| `_extract_fallback_tool_calls` returned `list[ToolCall]` | Caller expected cleaned text too | Updated to return `tuple[list[ToolCall], str]` |

### Post-Fix Run (after all fixes applied)

| # | Task | Status | Score | Turns | Calls | Time (s) | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | project_exploration | FAIL | 0.0 | 1 | 0 | 25.78s | No tools used; model answered without exploring workspace |
| 2 | find_handle_functions | FAIL | 0.0 | 3 | 2 | 10.16s | Model called `list_files('./')` instead of `search_files`; couldn't find functions in subdirs |
| 3 | explain_config | PASS | 1.0 | 2 | 1 | 15.01s | Identified all 7 of 7 config settings |
| 4 | find_fetch_user_usages | PASS | 1.0 | 3 | 2 | 16.58s | Found call sites in all 5 target files (tag-parser fix effective) |

**Post-fix total: 2.0/4 (67.54s wall time)**

### Top Failures Analysis

**Task 1 (project_exploration)** — FAIL (tool discipline)
- Root cause: `qwen2.5-coder:3b` answers the question from its own parametric knowledge without calling any tools, even with the system prompt instructing it to use tools to inspect files.
- Status: Fundamental small-model limitation. The evaluation now also requires at least 1 tool call; model must explore to pass.
- Mitigation path: Stronger system prompt instruction (Phase 2) or few-shot examples.

**Task 2 (find_handle_functions)** — FAIL (tool selection)
- Root cause: Model calls `list_files('./')` to see the top-level directory, then gives up because handle functions aren't in root files. It doesn't navigate into `src/taskflow/` subdirectories or use `search_files` with a pattern.
- Status: Model needs to be guided toward `search_files` for pattern matching across subdirectories. `search_files({'pattern': 'handle_'})` would succeed.
- Mitigation path: System prompt examples / tool description improvements (Phase 2).

### Session 1.11 Improvements Over Session 0.6
- Task 3 and Task 4 now **PASS** after fallback parser and wildcard search fixes (though 3B remains non-deterministic on Task 4).
- Total score improved from 1.0/4 to **2.0/4** (50%) on the 2026-11-30 post-fix run.
- Wall time reduced from 73.35s to 67.54s (tag-loop fix eliminated 25-second loop on Task 4).

### Resumed Verification Run (2026-12-02)

Re-ran Tasks 1–4 on `qwen2.5-coder:3b` and Task 1 on `qwen2.5-coder:7b-instruct-q4_K_M`:

| # | Task | Model | Status | Score | Turns | Calls | Time (s) | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | project_exploration | `qwen2.5-coder:3b` | FAIL | 0.0 | 1 | 0 | 25.79s | No tools used; answered without exploring workspace |
| 2 | find_handle_functions | `qwen2.5-coder:3b` | FAIL | 0.0 | 4 | 3 | 13.39s | Called `list_files('./src')` / `read_file('./src/taskflow.py')` instead of `search_files` |
| 3 | explain_config | `qwen2.5-coder:3b` | PASS | 1.0 | 2 | 1 | 17.65s | Identified all 7 of 7 config settings |
| 4 | find_fetch_user_usages | `qwen2.5-coder:3b` | FAIL | 0.0 | 8 | 8 | 42.80s | Repeated `search_files({'pattern': 'fetch_user'})` 8 times, hit 8-turn limit |
| 1 | project_exploration | `qwen2.5-coder:7b-instruct-q4_K_M` | FAIL | 0.0 | 1 | 0 | 65.92s | Even 7B answered from `sample_repo` path/priors with 0 tool calls |

**2026-12-02 3B total:** 1.0/4 (99.63s wall time). **Key finding:** Both 3B and 7B skip tool calls on open-ended project summary prompts when the workspace path (`sample_repo`) hints at a test fixture, and 3B exhibits stochastic turn-looping on multi-file search synthesis.


