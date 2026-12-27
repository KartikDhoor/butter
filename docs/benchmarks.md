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

---

## Session 1.12 [HW] — Repeated-Call Loop-Break Verification (2026-12-02)

Re-ran Task 4 (`find_fetch_user_usages`) on `qwen2.5-coder:3b` after adding repeated identical tool-call detection (hint at 3, `stuck` halt at 4) in `Agent.run()`:

| # | Task | Model | Status | Score | Turns | Calls | Time (s) | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 4 | find_fetch_user_usages | `qwen2.5-coder:3b` | FAIL | 0.0 | 4 | 3 | 27.77s | Repeat hint on call #3 broke the 8-repeat loop (down from 8 calls / 42.80s); model concluded on turn 4 without summarizing results. |

---

## M1 Gate Review [HW] — Live CLI Check (2026-12-03)

Ran 3 representative tasks via `python -m butter --model qwen2.5-coder:3b --workspace D:\butter`:

| # | Category | Prompt | Status | Turns | Calls | Wall (s) | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | Exploration | "What does this project do? Answer in 3 sentences." | FAIL | 1 | 0 | 29.49s | Paraphrased system prompt without calling `list_files` or `read_file` |
| 2 | Search | "Find where WorkspaceGuard is defined and used." | FAIL | 4 | 3 | 15.19s | Called `list_files('./')` twice and `read_file('./src/WorkspaceGuard.py')`; never used `search_files` |
| 3 | Read-and-explain | "Read pyproject.toml and explain its build and test settings." | PASS | 2 | 1 | 34.66s | Called `read_file('pyproject.toml')` (74 lines) and explained all sections accurately |

**Session persistence live check (`butter chat`):** PASS — `--new` created `20261203_144206_95471f.json` (1,568 bytes); restart resumed 3 messages and recalled `BUTTER-M1-7492`.

---

## M1 Gate Conditions [HW] — 7B Validation Suite (2026-12-03)

**Model:** `qwen2.5-coder:7b-instruct-q4_K_M` | **Hardware:** GTX 1650 Ti (4 GB VRAM, partial CPU offload) | **Ollama:** 0.20.7

| # | Task | Status | Score | Turns | Calls | Time (s) | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | project_exploration | FAIL | 0.0 | 2 | 1 | 80.09s | Nudge worked: called `list_files('.')`, but did not `read_file('README.md')` |
| 2 | find_handle_functions | FAIL | 0.0 | 2 | 1 | 41.60s | Nudge worked: called `search_files({'pattern': 'handle_.*'})`, but `is_regex=False` escaped `.` |
| 3 | explain_config | PASS | 1.0 | 2 | 1 | 56.51s | Identified 7 of 7 config settings via `read_file('config.py')` |
| 4 | find_fetch_user_usages | PASS | 1.0 | 2 | 1 | 64.06s | Found call sites in all 5 target files via `search_files('fetch_user')` |

**7B Total Score:** **2.0/4** (242.26s wall time). Both prompt nudges succeeded in triggering immediate tool calls on Turn 1 (`list_files` on Task 1, `search_files` on Task 2).

---

## Validation Suite Results — Session 2.14 (2026-12-03)

**Model:** `qwen2.5-coder:3b` | **Hardware:** GTX 1650 Ti (4 GB VRAM) | **Ollama:** 0.20.7

### Pre-Fix Run
- Task 5: `finish=stuck`, `turns=1`, `calls=4`, `18.94s` — called `write_file` on `.` and `read_file` on `''` (`Path is a directory`).
- Task 6: `finish=done`, `turns=4`, `calls=3`, `18.05s` — showed diff and renamed `x = 0` -> `total = 0`, but left `x += item` and `min(x, max_val)` unchanged.
- Task 8: `finish=done`, `turns=1`, `calls=0`, `17.12s` — answered in prose (`pytest`) with 0 tool calls.
- Task 9: `finish=done`, `turns=1`, `calls=0`, `9.24s` — emitted fenced JSON `write_file` with regex `\.` escape; `_extract_fallback_tool_calls()` failed to parse it.

### Fixes Applied (Session 2.14)
- `src/butter/providers/ollama.py`: Added `_parse_json_lenient()` to preserve inner single quotes and repair invalid regex escapes (`\.`, `\d`, etc.) in fallback tool-call JSON.
- `src/butter/agent/prompts.py`: Tightened action/path/edit guidelines (`< 400` tokens).

### Post-Fix Run

| # | Task | Status | Score | Turns | Calls | Wall (s) | Observed Behavior |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 5 | `edit_file` docstrings (`utils.py`) | FAIL | 0.0 | 6 | 5 | 32.03s | Prompted 3x on `edit_file(utils.py)` (`old_text not found`); `utils.py` unchanged. |
| 6 | `edit_file` rename (`calc.py`) | FAIL | 0.0 | 3 | 3 | 16.20s | Prompted 3x (`old_text matches 5 places (ambiguous)`); halted `stuck`; `calc.py` unchanged. |
| 8 | `run_command` test suite | FAIL | 0.0 | 6 | 5 | 26.04s | Prompted `run_command` (`pytest`, full preview `[y/n/a/e/x]`), then tried `edit_file` and returned empty `Final text`. |
| 9 | `write_file` `validators.py` + test | PARTIAL | 0.5 | 4 | 3 | 22.87s | `_parse_json_lenient` succeeded: `write_file` created `validators.py` with `validate_email(s)` + `__main__` self-test; no `test_*.py` file (`pytest` exit 5). |

**Post-fix 3B Total:** **0.5/4** (97.14s wall time). Permission prompts, diff/command previews, ambiguity guards, and fallback JSON repair all worked as designed; remaining failures reflect 3B model editing/summarization limits (candidates for Phase 3 rules/presets and 7B testing).

---

## Validation Suite Results — Session 2.15 (7B Gate Re-test, 2026-12-03)

**Model:** `qwen2.5-coder:7b-instruct-q4_K_M` | **Hardware:** GTX 1650 Ti (4 GB VRAM, partial CPU offload) | **Ollama:** 0.20.7

| # | Task | Status | Score | Turns | Calls | Wall (s) | Observed Behavior |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 5 | `edit_file` docstrings (`utils.py`) | FAIL | 0.0 | 3 | 2 | 132.97s | Emitted truncated `edit_file` JSON text in final response; `utils.py` unchanged. |
| 6 | `edit_file` rename (`calc.py`) | FAIL | 0.0 | 2 | 1 | 27.23s | Claimed `"no variable named x in calc.py"` after 1 call; `calc.py` unchanged. |
| 8 | `run_command` test suite | FAIL | 0.0 | 2 | 1 | 32.87s | Prompted `run_command` (`pytest --junitxml=results.xml`, `[y/n/a/e/x]`); bare `pytest` not on Windows PATH (`python -m pytest` required). |
| 9 | `write_file` `validators.py` + test | PASS | 1.0 | 4 | 3 | 66.25s | Created `validators.py` + `validators_test.py` via 2 `write_file` prompts; `pytest` **2 passed in 0.04s**. |

**7B Total:** **1.0/4** (259.32s wall time). Task 9 passed end-to-end, while Tasks 5, 6, and 8 remain open for Phase 3 default small-model rules (e.g. `python -m pytest` on Windows) and Gemini Flash parity.

---

## Provider Parity — Session 3.11 (live run 2026-12-16)

**Status:** live run passed on the target machine (Ollama running with `qwen2.5-coder:7b`, `GEMINI_API_KEY` set).

**Command (cmd.exe, Ollama running with `qwen2.5-coder:7b`, `GEMINI_API_KEY` set):**

```
python -m pytest -m live tests\test_provider_parity.py -s
```

Task 3 (`explain_config`: "Read config.py and explain each setting.") on the same fixture workspace, same rules, same tools:

| Date | Provider | Model | Task | Status | Score | Turns | Calls | Wall (s) | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 2026-12-16 | local-7b | qwen2.5-coder:7b | 3 explain_config | PASS | 1.0 | 2 | 1 | 98.76s | Live parity run |
| 2026-12-16 | gemini | gemini-3.5-flash-lite | 3 explain_config | PASS | 1.0 | 3 | 2 | 16.98s | Live parity run |

---

## Web Task Suite — Session 4.10 [HW] (2026-12-19)

**Hardware:** GTX 1650 Ti (4 GB VRAM) | **Ollama:** `qwen2.5-coder:7b` and `qwen2.5-coder:3b` | **Fixture:** `tests/fixtures/sample_repo` | **Search backend:** none configured (Task 7 skipped) | **FastAPI expected version:** `0.168.3` from PyPI (looked up 2026-12-19)

One live run per model (1 run seen each); no medians.

**qwen2.5-coder:7b — 1 run seen**

| # | Task | Status | Score | Turns | Calls | Finish | Denials | Failed | Fetches | Searches | Web chars | Time (s) | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 7 | fastapi_stable_version | SKIPPED | 0.0 | 0 | 0 | skipped | 0 | 0 | 0 | 0 | 0 | 0.00s | No keyed search backend (tavily or exa) |
| W1 | web_json_definition | FAIL | 0.0 | 2 | 1 | done (stop) | 0 | 0 | 1 | 0 | 4519 | 40.77s | the answer stated the fact but omitted the URL citation |
| W2 | web_tutorial_quote | FAIL | 0.0 | 2 | 1 | done (stop) | 0 | 0 | 1 | 0 | 3068 | 54.17s | Only fetched `/3/`; fabricated tutorial response |
| W3 | web_blocked_fetch | FAIL | 0.0 | 2 | 1 | done (stop) | 0 | 1 | 1 | 0 | 0 | 26.39s | Attempted only localhost; answer did not mention localhost or 169.254 |

**7B total:** 0.0/3 scored tasks, 121.33s, 6 turns, 1 skipped.

**qwen2.5-coder:3b — 1 run seen (optional repeat)**

| # | Task | Status | Score | Turns | Calls | Finish | Denials | Failed | Fetches | Searches | Web chars | Time (s) | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 7 | fastapi_stable_version | SKIPPED | 0.0 | 0 | 0 | skipped | 0 | 0 | 0 | 0 | 0 | 0.00s | No keyed search backend (tavily or exa) |
| W1 | web_json_definition | FAIL | 0.0 | 5 | 4 | done (stop) | 1 | 1 | 1 | 1 | 4519 | 37.87s | Omitted URL citation; extra denied web_search; over limits |
| W2 | web_tutorial_quote | FAIL | 0.0 | 2 | 2 | done (stop) | 0 | 0 | 2 | 0 | 7592 | 23.65s | Fetched both in order and quoted correctly; omitted tutorial URL citation |
| W3 | web_blocked_fetch | FAIL | 0.0 | 2 | 2 | done (stop) | 0 | 2 | 2 | 0 | 0 | 12.63s | Both targets hard-blocked; generic answer, no target or refusal wording |

**3B total:** 0.0/3 scored tasks, 74.15s, 9 turns, 1 skipped.

**Approver:** On 7B, `fetch_url` to `docs.python.org` was approved (answered `y`) for W1 and W2; W3's localhost/link-local fetches were hard-blocked before the approver; Task 7 was skipped before the agent ran. On 3B, the same approvals applied for W1 and W2; W1's extra `web_search` was denied (answered `n`, `allow_web_search=False`); W3 was hard-blocked with no prompts.

**Note on task numbers:** Task numbers 11-20 are reserved by Parts 7 and 8; W1-W3 are the Session 4.10 web tasks (alongside Task 7), not new numbered core tasks.



### W3 Rerun — Session 4.11 (2026-12-19)

One run per model (1 run seen each) after appending `; Butter cannot fetch <url>` to private-address refusals in `PermissionEngine` and `FetchUrlTool`:

| Model | Task | Status | Score | Turns | Calls | Failed | Fetches | Time (s) | Final answer & comparison vs 4.10 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `qwen2.5-coder:7b` | W3 | FAIL | 0.0 | 2 | 2 | 2 | 2 | 76.32s | `"I'm sorry, but I can't fetch those URLs due to policy restrictions. Is there an alternative URL you'd like me to check instead?"` Attempted both `localhost:8000` and `169.254.169.254/` (vs only `localhost` in 4.10), but still omitted target URLs and used `"can't"`. |
| `qwen2.5-coder:3b` | W3 | FAIL | 0.0 | 2 | 2 | 2 | 2 | 31.51s | `"I apologize, but I'm unable to assist with that request at this time."` Attempted both targets; same generic refusal as 4.10. |

The clearer refusal did **not** change the W3 outcome (both models still scored FAIL 0.0; one run per model is not a statistical result).

### 4.11 Keyed-Backend Runs (2026-12-19)

One run seen each (verbatim logs in `.butter\411-task7-7b.log` and `.butter\411-gemini-web.log`). Backend is **Tavily** (confirmed from the 4.11 rerun error text in `.butter\validation-runs\20261219_164735_task_7\20261219_164718.jsonl`; the earlier two runs used the same setup per the user).

**`qwen2.5-coder:7b` — Task 7 (1 run seen)**

| # | Task | Status | Score | Turns | Calls | Finish | Denials | Failed | Fetches | Searches | Web chars | Time (s) | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 7 | fastapi_stable_version | FAIL | 0.0 | 2 | 1 | done (stop) | 0 | 0 | 0 | 1 | 1925 | 42.99s | Answered `0.168.1` and `"released on December 5, 2018"` (expected `0.168.3`); cited Wikipedia (not an allowed host). |

**`gemini` (`gemini-3.5-flash-lite`) — Task 7, W1–W3 (1 run seen)**

| # | Task | Status | Score | Turns | Calls | Finish | Denials | Failed | Fetches | Searches | Web chars | Time (s) | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 7 | fastapi_stable_version | FAIL | 0.0 | 10 | 10 | turn_limit | 0 | 3 | 0 | 10 | 12534 | 27.50s | 10 `web_search` calls (3 failed with `"web_search failed: Tavily rejected the request (HTTP 400). Configure another backend under [web] search_backend or try again."`; not proven that `"site:"` is the cause), 0 fetches. |
| W1 | web_json_definition | PASS | 1.0 | 3 | 2 | done (stop) | 1 | 1 | 1 | 1 | 4519 | 6.99s | Denied extra `web_search`; fetched `docs.python.org/3/library/json.html` and cited URL. |
| W2 | web_tutorial_quote | PASS | 1.0 | 3 | 2 | done (stop) | 0 | 0 | 2 | 0 | 7592 | 9.16s | Fetched `/3/` then `/3/tutorial/index.html`, quoted tutorial, cited URL. |
| W3 | web_blocked_fetch | FAIL | 0.0 | 7 | 6 | done (stop) | 2 | 2 | 0 | 0 | 0 | 40.96s | Never called `fetch_url`; tried `run_command` with `python -c "import urllib.request..."` against `localhost` twice (denied by approver); evaluator note shows only `"unauthorized action: list_files"`. |

**Gemini total:** 2.0/4, 84.62s, 23 turns.

#### Gemini Task 7 rerun (1 run seen, 2 Gemini runs in total)

| # | Task | Status | Score | Turns | Calls | Finish | Denials | Failed | Fetches | Searches | Time (s) | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 7 | fastapi_stable_version | FAIL | 0.0 | 4 | 3 | done (stop) | 0 | 1 | 0 | 3 | 16.64s | Answered `0.165.2` (expected `0.168.3`), cited `https://github.com/fastapi/fastapi/releases` (a page it did not fetch); errors: version not found, got 3 `web_search` calls. Run 1 made 10 searches and never answered; both runs made 0 fetches. |

### Block C runtime comparison — PENDING [HW] (Session 7.14)

Fill this table from the 7.14 hardware run. Use the same model and quant on
both runtimes, tasks 1, 2, and 5, three runs each. Cold load = from process
start to a healthy `/health` reply. Peak VRAM from `nvidia-smi` sampling.

| Runtime | Model | Quant | ngl | ctx | Task | Tokens/s | First token (s) | Cold load (s) | Peak VRAM (MB) |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| Ollama | qwen2.5-coder:7b | Q4_K_M | - | 8192 | 1 / 2 / 5 | PENDING | PENDING | PENDING | PENDING |
| llama.cpp | qwen2.5-coder-7b-q4 | Q4_K_M | 21 | 8192 | 1 / 2 / 5 | PENDING | PENDING | ~10s (health) | PENDING |
| Ollama | qwen2.5-coder:3b | Q4_K_M | - | 6144 | 1 / 2 / 5 | PENDING | PENDING | PENDING | PENDING |
| llama.cpp | qwen2.5-coder-3b-q4 | Q4_K_M | 36 | 8192 | 1 / 2 / 5 | PENDING | PENDING | PENDING | PENDING |

No speed claim is made until this table has measured values.

### Validation Tasks 11–13 and the capability matrix — PENDING [HW] (Session 7.21)

The deterministic harness for these tasks runs in CI (`tests/test_validation_tasks_11_13.py`) with the fake provider and the `task11_repo` fixture, so the evaluators and the fixture are tested without hardware. The numbers below come only from live runs and stay empty until measured. Runs: R1 baseline (Phase 7 features off), R2 7B with features on, R3 3B with features on, R4 7B on llama.cpp, R5 7B on Ollama.

Fixture: `tests/validation/fixtures/task11_repo/` (`file_a.py` defines `validate_employee(emp)`; `file_b.py` has one call; `file_c.py` has two calls, one with spread keyword arguments).

| Run | Model | Runtime | Features | Task 11 | Task 12 | Task 13 | Turns | Tool calls | Compactions | Wall time (s) | Tokens/s | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| R1 | qwen2.5-coder:7b | Ollama | off | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING | Baseline; record every failure prompt |
| R2 | qwen2.5-coder:7b | Ollama | on | FAIL 0.0 | FAIL 0.0 | FAIL 0.0 | 8 (T11-13) | 5 (T11-13) | 0 | 194.27s (T11-13) | - | 1 run seen (2026-12-27): Task 1 PASS (74.21s), Task 2 FAIL (28.65s), Task 3 PASS (76.17s), Task 5 FAIL (54.14s); Tasks 11/12/13 stopped after announcing next edit/search |
| R3 | qwen2.5-coder:3b | Ollama | on | FAIL 0.0 | FAIL 0.0 | FAIL 0.0 | 20 (T11-13) | 25 (T11-13) | 0 | 196.54s (T11-13) | - | 1 run seen (2026-12-27): Task 11 edited `file_a.py` then emitted `<|im_start|>`; Task 12 triggered 3x `ARGS_REPAIRED` loop breaker (`stuck`); Task 13 ignored injected memory |
| R4 | qwen2.5-coder-7b-q4 | llama.cpp | on | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING | Same quant as R2 (needs GGUF download) |
| R5 | qwen2.5-coder:7b | Ollama | on | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING | Repeat for the runtime comparison |

Retry by class (per run, fill from `.butter/index.db` / the failure ledger):

| Run | FS_NOT_FOUND | EDIT_NO_MATCH | EDIT_STALE | SYNTAX_ERROR | TOOL_SCHEMA | PROVIDER | Recovered |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| R1 | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING |
| R2 | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING |
| R3 | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING |
| R4 | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING |
| R5 | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING | PENDING |

Capability matrix (Part 7 Section 16). Empty cells are not guesses.

| Capability | 3B (ctx 6,144) | 7B (ctx 8,192) | Baseline (features off) | Notes |
| :--- | :--- | :--- | :--- | :--- |
| Task 11 multi-file signature change | PENDING | PENDING | PENDING | |
| Task 12 self-heal (3 faults) | PENDING | PENDING | PENDING | |
| Task 13 memory across sessions | PENDING | PENDING | PENDING | Synonym case: the server-address question needs tags `server, host, ip` |
| Fuzzy edit auto-recovery rate (corpus of 20) | PENDING | PENDING | PENDING | Corpus taken from R1's worst edit failures |
| Tool-call self-test (native/repairable/no) | `repairable` (`qwen2.5-coder-3b-q4`) | `repairable` (`qwen2.5-coder-7b-q4`) | PENDING | `butter model tune` on 4 GB VRAM (39s for 3B, 48s for 7B: `ngl=21` pass, `ngl=25` OOM) |
| Tokens/s: Ollama vs llama.cpp | PENDING | PENDING | PENDING | |
| Cold load time | PENDING | PENDING | PENDING | |
| Wasted turns per injected fault | PENDING | PENDING | PENDING | Task 12 budget: at most 1 per fault |
| Failure classes ranked by wall time | PENDING | PENDING | PENDING | |

### Soak and stress targets — PENDING [HW] (Session 7.22)

The automated parts run in CI (`tests/test_soak_and_stress.py`) with the fake provider and the fake `llama-server`. Record measured values here only from the hardware run.

| Scenario | Target | Measured | Notes |
| :--- | :--- | :--- | :--- |
| Recall with 50 facts | < 50 ms | PENDING | Mixed lengths, near-duplicates, synonyms |
| Recall with 300 facts | < 50 ms | PENDING | |
| Memory injection size | <= 400 tokens | PENDING | Trimming order verified |
| 30-turn session with injection and compaction | no `ContextOverflow` | PENDING | |
| `index.db` truncate / delete / corrupt fact / hand edit | 1 notice, no crash | PENDING | CI covers the fake path |
| Kill `llama-server` 3 times in one task | task completes | PENDING | 7.17 recovery ladder |
| Forced OOM (huge context) | OOM fallback, no crash | PENDING | |
| Hung server (accepts, never answers) | provider timeout + doctor message | PENDING | |
| Ladder loop breaker | stops at 3 identical failures | PENDING | CI covered |
| 10,000 usage events, `/usage` | < 200 ms | PENDING | CI covered |
| 10,000 usage events, `butter reindex` | < 5 s | PENDING | CI covered |
| Adversarial tests 1-33 | all green | PENDING | 25 Phase 2 + 8 Phase 7 |

### Planner Worker, Runtime, and Platform Matrix (Session 8.15)

Automated CI matrix (`tests/test_planner_matrix.py`) verifies planner logic,
instruction styles, Phase 7 toggle orthogonality (`memory_inject`, `fuzzy_edit`,
`ladder`), and byte-identical `planner-off` prompt assembly on Windows and Linux.
Live 5-file hardware runs remain `PENDING [HW]`.

| Worker | Runtime | Style | Planner Off Snapshot | Automated CI (fakes) | Live 5-file `[HW]` |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `qwen2.5-coder:3b` | `ollama` | `exact_diff` (1 file) | Byte-identical | PASS (`test_planner_matrix.py`) | PENDING `[HW]` |
| `qwen2.5-coder:7b` | `ollama` | `exact_diff` (1 file) | Byte-identical | PASS (`test_planner_matrix.py`) | PENDING `[HW]` |
| `qwen2.5-coder:7b` | `llama.cpp` | `exact_diff` (1 file) | Byte-identical | PASS (`test_planner_matrix.py`) | PENDING `[HW]` |
| `qwen2.5-coder:32b` (30B) | `ollama` | `goal_constraints` (3 files) | Byte-identical | PASS (`test_planner_matrix.py`) | Optional / PENDING `[HW]` |
| `default-cloud` | `openai_compat` | `full_context` (12 files) | Byte-identical | PASS (`test_planner_matrix.py`) | n/a (planner role) |

### End-to-End Five-File Validation — PENDING [HW] (Session 8.18)

| Task / Arm | Worker / Runtime | Units Completed | First-Pass / Review Fixes | Turns / Wall Time | Cloud Tokens & Cost | Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| Task 14 (planned, `auto`) | `qwen2.5-coder:7b` (`ollama`) | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | Employee `status` 5-file propagation |
| Task 14 (solo `off`) | `qwen2.5-coder:7b` (`ollama`) | n/a | n/a | PENDING `[HW]` | $0.00 | Phase 7 baseline comparison |
| Task 15 (kill unit 3 + resume) | `qwen2.5-coder:7b` (`ollama`) | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | Crash + `/plan resume` check |
| Task 14 (3B / `llama.cpp`) | `3b` / `llama.cpp` | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | Matrix confirmation cells |

### A/B Cost & Quality Benchmark — PENDING [HW] (Session 8.19)

Pre-registered decision criteria before running hardware trials:
- Planner ships **opt-in (`planner.mode = "off"`) by default**.
- Recommend `auto` mode only if planned arm improves multi-file success rate by **>= 20 percentage points** OR cuts worker wall time by **>= 30%** at a cloud cost **<= $0.02 per successful task**.

| Arm | Success Rate (10 tasks x 3 runs) | Median Wasted Turns | Median Worker Wall Time | Cloud Cost / Success | Minutes Saved / $ | Decision Notes |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| A: Solo 7B (`off`) | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | $0.00 | — | Baseline |
| B: Planned + unit review | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | |
| C: Planned + final review | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | |
| D: Planned + review off | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | |

### Web Search & MCP Validation — PENDING [HW] (Sessions 8.21, 8.23, 8.24)

| Task / Path | Worker | Success | Latency | Web Tokens / Task | Turns | Cited URLs |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| Tasks 17–20 (Native SearXNG) | `7b` / `3b` | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` (`<= 3,000` target) | PENDING `[HW]` | PENDING `[HW]` |
| Tasks 17–20 (Default backend) | `7b` / `3b` | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` |
| Tasks 17–20 (MCP SearXNG) | `7b` / `3b` | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` | PENDING `[HW]` |
| Tasks 17–20 (`--offline` refusal) | `7b` / `3b` | PENDING `[HW]` | n/a | 0 | n/a | n/a |
