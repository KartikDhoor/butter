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
