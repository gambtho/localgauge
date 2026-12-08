# Published benchmarks (not reproduced)

> **External evidence only.** These rows are published benchmark measurements, not Localgauge reproductions. They are not read by the benchmark suite and are not mixed with `results/`.

Labels distinguish independent measurements, developer/vendor reports, and aggregator rows that still need an underlying source. Treat differing model, quantization, engine, metric, depth, or residency as separate comparability groups.

The full field set, including hardware bandwidth, operating system, driver, engine build, flags, repetitions, dates, limitations, and contradictions, is maintained in [evidence/external/rows.csv](../evidence/external/rows.csv).

### comparable-moe/llama-cpp/mxfp4/decode/medium-depth/unknown/mtp-unknown

- `AP-B3-D` — M2 Ultra / n/s (likely 76) / n/s / 800; llama.cpp b7948 (b828e18c7), FA on, ub 2048; decode **130 tokens/s** at d0/4K/8K/16K/32K; batched B=1..32; concurrency 1; unknown; developer-vendor; [source](https://github.com/ggml-org/llama.cpp/blob/master/benches/mac-m2-ultra/mac-m2-ultra.md)
- `GP-P8-D` — 4090, 7950X; llama.cpp b11669; decode **238.6 tokens/s** at ~15K document; concurrency 1; unknown; independent; [source](https://measuredlocally.com/rtx-4090-desktop.html)

### comparable-moe/llama-cpp/mxfp4/decode/short-depth/unknown/mtp-unknown

- `GP-P1-D` — RTX 5090; llama.cpp a094f38 (b6210) / a6d3cfe; decode **282.51 tokens/s** at tg128; concurrency 1; unknown; developer-vendor; [source](https://github.com/ggml-org/llama.cpp/discussions/15396)

### comparable-moe/llama-cpp/mxfp4/prefill/medium-depth/unknown/mtp-unknown

- `AP-B3-P` — M2 Ultra / n/s (likely 76) / n/s / 800; llama.cpp b7948 (b828e18c7), FA on, ub 2048; prefill **2713 tokens/s** at d0/4K/8K/16K/32K; batched B=1..32; concurrency 1; unknown; developer-vendor; [source](https://github.com/ggml-org/llama.cpp/blob/master/benches/mac-m2-ultra/mac-m2-ultra.md)
- `GP-P8-P` — 4090, 7950X; llama.cpp b11669; prefill **9940 tokens/s** at ~15K document; concurrency 1; unknown; independent; [source](https://measuredlocally.com/rtx-4090-desktop.html)
- `GP-P19-P` — GMKtec EVO-X2 (395) ROCm vs Spark; llama.cpp ~b6816; prefill **999.6 tokens/s** at d0 / d32768; concurrency 1; unknown; independent; [source](https://github.com/ggml-org/llama.cpp/discussions/16578)

### comparable-moe/llama-cpp/mxfp4/prefill/short-depth/unknown/mtp-unknown

- `GP-P1-P` — RTX 5090; llama.cpp a094f38 (b6210) / a6d3cfe; prefill **9848.38 tokens/s** at pp2048; concurrency 1; unknown; developer-vendor; [source](https://github.com/ggml-org/llama.cpp/discussions/15396)

### comparable-moe/llama-cpp/nvfp4/decode/medium-depth/unknown/mtp-unknown

- `AP-B1-D` — M5 Ultra Mac Studio / n/s / 256 GB / measured 1,132 GB/s read; mlx-lm 0.32.2 (+author MTP/scheduler/padding patch), mlx-vlm, vLLM 0.32 + Metal plugin, llama.cpp; decode **157 tokens/s** at 2K/8K/16K; RAG ~11.3K avg; concurrency 1; unknown; independent; [source](https://ure.us/articles/m5-ultra-vs-rtx-pro-6000/)

### comparable-moe/llama-cpp/q4-k-m/decode/long-depth/unknown/mtp-on

- `GP-P24-D` — Ryzen AI Max+ 388, 64 GB; llama.cpp b11065 ROCm; decode **68.0 tokens/s** at 8K / 32K / 256K input; concurrency 1; unknown; developer-vendor; [source](https://github.com/GEEKOMOfficial/geekom-a9-mega-local-llm-benchmarks)

### comparable-moe/llama-cpp/q4-k-m/decode/medium-depth/unknown/mtp-unknown

- `GP-P9-D` — HP ZBook G1a Strix Halo 64 GB; llama.cpp b11669 Vulkan; decode **52.3 tokens/s** at ~19K document; concurrency 1; unknown; independent; [source](https://measuredlocally.com/strix-halo.html)
- `GP-P28-D` — RTX Spark N1X laptops; llama.cpp b11669 / b12110; decode **72.1 tokens/s** at 19K doc / 32K prompt; concurrency 1; unknown; independent; [source](https://measuredlocally.com/rtx-spark.html)

### comparable-moe/llama-cpp/q4-k-m/decode/short-depth/spill/mtp-unknown

- `GP-P6-D` — 3090, 420 W limit, 380–407 W draw; llama.cpp v0.7.0; decode **162.2 tokens/s** at d0 / d4096; concurrency 1; spill; independent; [source](https://insiderllm.com/guides/nemotron-3-5-bolt-24gb-rtx-3090/)

### comparable-moe/llama-cpp/q4-k-m/decode/short-depth/unknown/mtp-unknown

- `GP-P7-D` — 4090; llama.cpp b8931; decode **160.6 tokens/s** at 4K prompt; concurrency 1; unknown; independent; [source](https://llm-speed.com/r/r_m6j1zxwvp-f)
- `GP-P10-D` — 5090 FE, 9950X, PCIe5 x8; llama.cpp b11910 CUDA 13.4; decode **274 tokens/s** at pp512 / tg128; concurrency 1; unknown; independent; [source](https://gruency.com/research/local-ai-two-rtx-5090)
- `GP-P12-D` — 3090, 5600X, 32 GB; llama.cpp b11804; decode **172.4 tokens/s** at 12 slots × 4K; concurrency 1; unknown; independent; [source](https://llm-benchmark.de/benchmark/run-20261024-084507-2c110a)

### comparable-moe/llama-cpp/q4-k-m/decode/unknown-depth/unknown/mtp-on

- `GP-P23-D` — GMKtec EVO-X2, quiet 54 W STAPM; llama.cpp Vulkan; decode **57.4 tokens/s** at short; concurrency 1; unknown; independent; [source](https://bryanlurer.com/posts/llm-bench/)

### comparable-moe/llama-cpp/q4-k-m/prefill/long-depth/unknown/mtp-on

- `GP-P24-P` — Ryzen AI Max+ 388, 64 GB; llama.cpp b11065 ROCm; prefill **1240 tokens/s** at 8K / 32K / 256K input; concurrency 1; unknown; developer-vendor; [source](https://github.com/GEEKOMOfficial/geekom-a9-mega-local-llm-benchmarks)

### comparable-moe/llama-cpp/q4-k-m/prefill/medium-depth/unknown/mtp-on

- `GP-P21-P` — MS-S1 MAX (395) vs DGX Spark; llama.cpp Vulkan / vLLM 0.30; prefill **1380 tokens/s** at 10K cold prompt; concurrency 1; unknown; independent; [source](https://vitorpontual.com/posts/two-ai-boxes-3-the-benchmarks/)

### comparable-moe/llama-cpp/q4-k-m/prefill/medium-depth/unknown/mtp-unknown

- `GP-P9-P` — HP ZBook G1a Strix Halo 64 GB; llama.cpp b11669 Vulkan; prefill **1006 tokens/s** at ~19K document; concurrency 1; unknown; independent; [source](https://measuredlocally.com/strix-halo.html)
- `GP-P28-P` — RTX Spark N1X laptops; llama.cpp b11669 / b12110; prefill **2339 tokens/s** at 19K doc / 32K prompt; concurrency 1; unknown; independent; [source](https://measuredlocally.com/rtx-spark.html)

### comparable-moe/llama-cpp/q4-k-m/prefill/short-depth/spill/mtp-unknown

- `GP-P6-P` — 3090, 420 W limit, 380–407 W draw; llama.cpp v0.7.0; prefill **4362 tokens/s** at d0 / d4096; concurrency 1; spill; independent; [source](https://insiderllm.com/guides/nemotron-3-5-bolt-24gb-rtx-3090/)

### comparable-moe/llama-cpp/q4-k-m/prefill/short-depth/unknown/mtp-unknown

- `GP-P4-P` — R9700 Vulkan vs ROCm; llama.cpp c5a778891; prefill **3033 tokens/s** at ctx 128 → 4K; concurrency 1; unknown; independent; [source](https://github.com/ggml-org/llama.cpp/discussions/19890)
- `GP-P7-P` — 4090; llama.cpp b8931; prefill **4589 tokens/s** at 4K prompt; concurrency 1; unknown; independent; [source](https://llm-speed.com/r/r_m6j1zxwvp-f)
- `GP-P10-P` — 5090 FE, 9950X, PCIe5 x8; llama.cpp b11910 CUDA 13.4; prefill **10494 tokens/s** at pp512 / tg128; concurrency 1; unknown; independent; [source](https://gruency.com/research/local-ai-two-rtx-5090)
- `GP-P12-P` — 3090, 5600X, 32 GB; llama.cpp b11804; prefill **2763 tokens/s** at 12 slots × 4K; concurrency 1; unknown; independent; [source](https://llm-benchmark.de/benchmark/run-20261024-084507-2c110a)

### comparable-moe/llama-cpp/q4-k-xl/decode/long-depth/unknown/mtp-on

- `GP-P14-D` — 7900 XTX; llama.cpp ROCm; decode **87.2 tokens/s** at 2K / 16K / 64K / 245K; concurrency 1; unknown; independent; [source](https://gist.github.com/AshyIsMe/ef9dc0e57d7af5626f3935f55c38543a)

### comparable-moe/llama-cpp/q4-k-xl/decode/unknown-depth/unknown/mtp-unknown

- `AP-B5-D` — M4 Max / n/s / 128 GB; MLX, llama.cpp, Ollama (no versions), macOS 26.3; decode **126 tokens/s** at short; concurrency 1; unknown; independent; [source](https://antekapetanovic.com/blog/qwen3.5-apple-silicon-benchmark/)
- `GP-P3-D` — RTX 5090 (9900X); llama.cpp 244641955; decode **194.0 tokens/s** at tg n/s; concurrency 1; unknown; independent; [source](https://github.com/ggml-org/llama.cpp/discussions/19890)

### comparable-moe/llama-cpp/q4-k-xl/prefill/long-depth/unknown/mtp-on

- `GP-P14-P` — 7900 XTX; llama.cpp ROCm; prefill **2724 tokens/s** at 2K / 16K / 64K / 245K; concurrency 1; unknown; independent; [source](https://gist.github.com/AshyIsMe/ef9dc0e57d7af5626f3935f55c38543a)

### comparable-moe/llama-cpp/q4-k-xl/prefill/short-depth/unknown/mtp-unknown

- `GP-P3-P` — RTX 5090 (9900X); llama.cpp 244641955; prefill **7026 tokens/s** at pp512; concurrency 1; unknown; independent; [source](https://github.com/ggml-org/llama.cpp/discussions/19890)

### comparable-moe/llama-cpp/q4/decode/long-depth/unknown/mtp-unknown

- `GP-P11-D` — 3090; llama.cpp CUDA; decode **139.6 tokens/s** at ~90K ctx, 2.5K prompt; concurrency 1; unknown; independent; [source](https://www.gilesthomas.com/2026/07/benchmarking-qwen-3-6-35b-moe-rtx-3090)

### comparable-moe/llama-cpp/q4/prefill/long-depth/unknown/mtp-unknown

- `GP-P11-P` — 3090; llama.cpp CUDA; prefill **3360 tokens/s** at ~90K ctx, 2.5K prompt; concurrency 1; unknown; independent; [source](https://www.gilesthomas.com/2026/07/benchmarking-qwen-3-6-35b-moe-rtx-3090)

### comparable-moe/llama-cpp/q6-k/decode/long-depth/unknown/mtp-unknown

- `GP-P16-D` — R9700 + 9070 XT layer split; llama.cpp b11434 ROCm; decode **72.0 tokens/s** at 128K depth; concurrency 1; unknown; independent; [source](https://github.com/kr4ckhe4d/local-llm-benchmarks/blob/main/r9700%2Brx9070.md)

### comparable-moe/llama-cpp/q6-k/prefill/long-depth/unknown/mtp-unknown

- `GP-P16-P` — R9700 + 9070 XT layer split; llama.cpp b11434 ROCm; prefill **3170 tokens/s** at 128K depth; concurrency 1; unknown; independent; [source](https://github.com/kr4ckhe4d/local-llm-benchmarks/blob/main/r9700%2Brx9070.md)

### comparable-moe/llama-cpp/q8-0/decode/medium-depth/unknown/mtp-unknown

- `GP-P18-D` — DGX Spark; llama.cpp CUDA; decode **20 tokens/s** at d0 / 4K / 8K / 16K / 32K; concurrency 1; unknown; developer-vendor; [source](https://raw.githubusercontent.com/ggml-org/llama.cpp/master/benches/dgx-spark/dgx-spark.md)

### comparable-moe/llama-cpp/q8-0/prefill/short-depth/unknown/mtp-unknown

- `GP-P22-P` — Corsair AI 300 (395), Balanced; llama.cpp Vulkan vs ROCm; prefill **911 tokens/s** at pp8192; concurrency 1; unknown; independent; [source](https://howquant.dev/benchmarks/strix-halo-rocm-vs-vulkan/)

### comparable-moe/llama-cpp/unknown-quant/decode/short-depth/unknown/mtp-unknown

- `AP-B14-D` — M4 Max Mac Studio / n/s; MLX 0.32.2/mlx-lm 0.31.3; llama.cpp b8680; Core AI; decode **100 tokens/s** at 512p/1024g; 256 tg; concurrency 1; unknown; independent; [source](https://github.com/eejd/py-apple-silicon-llm-bench)
- `GP-P17-D` — R9700 / 4090 / GB10 (Dell); llama.cpp; decode **163.3 tokens/s** at pp4096; concurrency 1; unknown; independent; [source](https://github.com/geerlingguy/ai-benchmarks/issues/35)

### comparable-moe/llama-cpp/unknown-quant/prefill/short-depth/unknown/mtp-unknown

- `AP-B14-P` — M4 Max Mac Studio / n/s; MLX 0.32.2/mlx-lm 0.31.3; llama.cpp b8680; Core AI; prefill **1528 tokens/s** at 512p/1024g; 256 tg; concurrency 1; unknown; independent; [source](https://github.com/eejd/py-apple-silicon-llm-bench)
- `GP-P17-P` — R9700 / 4090 / GB10 (Dell); llama.cpp; prefill **2613 tokens/s** at pp4096; concurrency 1; unknown; independent; [source](https://github.com/geerlingguy/ai-benchmarks/issues/35)

### comparable-moe/mainline-9f102a14/q4-0/decode/medium-depth/unknown/mtp-unknown

- `GP-P5-D` — 3090 Ti (UV/OC); mainline 9f102a14; decode **152.6 tokens/s** at d0 / 8K / 16K / 32K / 57K; concurrency 1; unknown; independent; [source](https://github.com/ggml-org/llama.cpp/discussions/19890)

### comparable-moe/mainline-9f102a14/q4-0/prefill/medium-depth/unknown/mtp-unknown

- `GP-P5-P` — 3090 Ti (UV/OC); mainline 9f102a14; prefill **4256 tokens/s** at d0 / 8K / 16K / 32K / 57K; concurrency 1; unknown; independent; [source](https://github.com/ggml-org/llama.cpp/discussions/19890)

### comparable-moe/mlx-lm/4-bit/decode/short-depth/unknown/mtp-unknown

- `AP-B9-D` — M5 Ultra / n/s / 256 GB; mlx-lm 0.32.2 / MLX 0.32.4; decode **162 tokens/s** at 512 / 8,192 prompt; concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/gpus/apple-m5-ultra/)

### comparable-moe/mlx/fp8/decode/long-depth/unknown/mtp-unknown

- `AP-B8-D` — M3 Ultra 512 GB vs M5 Ultra 512 GB; 2–4× M5 Ultra over RDMA/TB5; MLX (jaccl ≥0.30.1), mlx\_lm.benchmark -b 1, 128 gen; decode **12 tokens/s** at 8,192 (65K for some); concurrency 1; unknown; developer-vendor; [source](https://machinelearning.apple.com/research/mlx-distributed-inference)

### comparable-moe/omlx/4-bit/decode/medium-depth/unknown/mtp-unknown

- `AP-B10-D` — M6 / 12 / 32 GB / 170; oMLX v0.8.4, 8-bit KV; decode **71 tokens/s** at 1K→32K; concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/gpus/apple-m6/)
- `AP-B11-D` — M4 Max / 40 / 128 GB / 546; oMLX v0.8.4; decode **140 tokens/s** at 1K–16K; concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/gpus/apple-m4-max/)

### comparable-moe/omlx/4-bit/prefill/medium-depth/unknown/mtp-unknown

- `AP-B10-P` — M6 / 12 / 32 GB / 170; oMLX v0.8.4, 8-bit KV; prefill **1767 tokens/s** at 1K→32K; concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/gpus/apple-m6/)
- `AP-B11-P` — M4 Max / 40 / 128 GB / 546; oMLX v0.8.4; prefill **1905 tokens/s** at 1K–16K; concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/gpus/apple-m4-max/)

### comparable-moe/same/mxfp4/decode/medium-depth/unknown/mtp-unknown

- `GP-P2-D` — PRO 6000 / Max-Q; same; decode **196.3 tokens/s** at pp2048 → pp32768; concurrency 1; unknown; developer-vendor; [source](https://github.com/ggml-org/llama.cpp/discussions/15396)

### comparable-moe/same/mxfp4/prefill/medium-depth/unknown/mtp-unknown

- `GP-P2-P` — PRO 6000 / Max-Q; same; prefill **5518 tokens/s** at pp2048 → pp32768; concurrency 1; unknown; developer-vendor; [source](https://github.com/ggml-org/llama.cpp/discussions/15396)

### comparable-moe/various/unknown-quant/decode/unknown-depth/unknown/mtp-unknown

- `AP-B15-D` — M5 Max/Ultra, M3 Ultra, M6; various; decode **106 tokens/s** at various; concurrency 1; unknown; independent; [source](https://llmcheck.net/benchmarks)

### comparable-moe/various/unknown-quant/prefill/unknown-depth/unknown/mtp-unknown

- `AP-B15-P` — M5 Max/Ultra, M3 Ultra, M6; various; prefill **3061 tokens/s** at various; concurrency 1; unknown; independent; [source](https://llmcheck.net/benchmarks)

### comparable-moe/vllm/nvfp4/decode/medium-depth/unknown/mtp-on

- `GP-P20-D` — DGX Spark; vLLM 0.31.0, 128K ctx, 1 user; decode **78.1 tokens/s** at 46K prompt; concurrency 1; unknown; independent; [source](https://ctala.github.io/local-llm-agentic-workflows/benchmarks/)

### comparable-moe/vllm/nvfp4/decode/medium-depth/unknown/mtp-unknown

- `GP-P25-D` — PRO 6000 Max-Q, 300 W cap; vLLM b12x FP4 MoE; decode **261 tokens/s** at 2K / 8K / 16K; concurrency 1; unknown; independent; [source](https://ure.us/articles/m5-ultra-vs-rtx-pro-6000/)

### comparable-moe/vllm/unknown-quant/decode/unknown-depth/unknown/mtp-unknown

- `AP-B12-D` — M4 Max / n/s / 128 GB; vllm-mlx (version n/s); decode **123 tokens/s** at n/s; concurrency 1; unknown; developer-vendor; [source](https://vllm-mlx.is-a.dev/benchmarks/llm/)

### qwen4-exact/engine-n-s/unknown-quant/decode/unknown-depth/unknown/mtp-unknown

- `AP-A10-D` — M3 Max MBP / n/s / 128 GB; engine n/s; decode **73 tokens/s** at n/s; concurrency 1; unknown; independent; [source](https://thomaswildetech.com/software-development/ai-agents/hardware-comparison/qwen4-35b-a3b/)

### qwen4-exact/engine-n-s/unknown-quant/prefill/unknown-depth/unknown/mtp-unknown

- `AP-A10-P` — M3 Max MBP / n/s / 128 GB; engine n/s; prefill **840 tokens/s** at n/s; concurrency 1; unknown; independent; [source](https://thomaswildetech.com/software-development/ai-agents/hardware-comparison/qwen4-35b-a3b/)

### qwen4-exact/gufo-mtp-plain-tabl/q4-k-xl/decode/unknown-depth/unknown/mtp-unknown

- `GP-F6-D` — Strix Halo 128 GB; Gufo (+MTP) / plain table; decode **61.6 tokens/s** at n/s; concurrency 1; unknown; aggregator-unverified; [source](https://llamaperf.com/model/qwen4)

### qwen4-exact/gufo-mtp-plain-tabl/q4-k-xl/prefill/unknown-depth/unknown/mtp-unknown

- `GP-F6-P` — Strix Halo 128 GB; Gufo (+MTP) / plain table; prefill **2861.5 tokens/s** at n/s; concurrency 1; unknown; aggregator-unverified; [source](https://llamaperf.com/model/qwen4)

### qwen4-exact/hrx-loom-0-3-0-amd/q4-k-m/decode/unknown-depth/unknown/mtp-on

- `GP-R4-D` — Radeon AI PRO R9700 32 GB (and 2× R9700) | R9700, TR PRO 9965WX; hrx-loom 0.3.0 (AMD); decode **191 tokens/s** at n/s; concurrency 1; unknown; developer-vendor; [source](https://www.neoteo.com/en/qwen4-amd-gpu-benchmarks-rates-and-test-setups)

### qwen4-exact/llama-cpp/4-bit/decode/long-depth/unknown/mtp-on

- `GP-E1-D` — RX 7900 XTX 24 GB | 7900 XTX; llama.cpp ROCm (&quot;10.2&quot;); decode **118 tokens/s** at 128K ctx, vision on; concurrency 1; unknown; independent; [source](https://x.com/jaredctate/status/2128704099705311560)

### qwen4-exact/llama-cpp/4-bit/prefill/long-depth/unknown/mtp-on

- `GP-E1-P` — RX 7900 XTX 24 GB | 7900 XTX; llama.cpp ROCm (&quot;10.2&quot;); prefill **3200 tokens/s** at 128K ctx, vision on; concurrency 1; unknown; independent; [source](https://x.com/jaredctate/status/2128704099705311560)

### qwen4-exact/llama-cpp/4-bit/prefill/unknown-depth/spill/mtp-unknown

- `GP-R1-P` — Radeon AI PRO R9700 32 GB (and 2× R9700) | R9700; n/s (mostly llama.cpp); prefill **9400 tokens/s** at n/r; concurrency 1; spill; aggregator-unverified; [source](https://llamaperf.com/model/qwen4)

### qwen4-exact/llama-cpp/iq2-m/decode/long-depth/unknown/mtp-on

- `AP-A23-D` — M5 (base) / 10 / 24 GB / 154; llama.cpp b13005 Metal, -ub 256, KV q4\_0, Engram lazy from SSD; decode **39 tokens/s** at 2K / 48K / 98K; concurrency 1; unknown; independent; [source](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/discussions/44)

### qwen4-exact/llama-cpp/iq2-m/prefill/long-depth/unknown/mtp-on

- `AP-A23-P` — M5 (base) / 10 / 24 GB / 154; llama.cpp b13005 Metal, -ub 256, KV q4\_0, Engram lazy from SSD; prefill **495 tokens/s** at 2K / 48K / 98K; concurrency 1; unknown; independent; [source](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/discussions/44)

### qwen4-exact/llama-cpp/iq4-nl/decode/long-depth/unknown/mtp-unknown

- `GP-A2-D` — RTX 5090 32 GB | 5090, 32 GB+ RAM; llama.cpp 1.1.0-dev CUDA 13; decode **198 tokens/s** at 131K ctx, q8\_0 KV, -np 1; concurrency 1; unknown; independent; [source](https://akitaonrails.com/en/2026/12/04/llm-open-source-benchmark-qwen-4-35b-the-new-champion/)
- `GP-F3-D` — Strix Halo, 64 GB carve-out + 31 GB GTT; llama.cpp ROCm 7.2.1; decode **44.9 tokens/s** at 4K / 32K / 101K; concurrency 1; unknown; independent; [source](https://akitaonrails.com/en/2026/12/04/llm-open-source-benchmark-qwen-4-35b-the-new-champion/)

### qwen4-exact/llama-cpp/iq4-nl/prefill/long-depth/unknown/mtp-unknown

- `GP-A2-P` — RTX 5090 32 GB | 5090, 32 GB+ RAM; llama.cpp 1.1.0-dev CUDA 13; prefill **8300 tokens/s** at 131K ctx, q8\_0 KV, -np 1; concurrency 1; unknown; independent; [source](https://akitaonrails.com/en/2026/12/04/llm-open-source-benchmark-qwen-4-35b-the-new-champion/)
- `GP-F3-P` — Strix Halo, 64 GB carve-out + 31 GB GTT; llama.cpp ROCm 7.2.1; prefill **1157 tokens/s** at 4K / 32K / 101K; concurrency 1; unknown; independent; [source](https://akitaonrails.com/en/2026/12/04/llm-open-source-benchmark-qwen-4-35b-the-new-champion/)

### qwen4-exact/llama-cpp/iq4-xs/decode/long-depth/unknown/mtp-off

- `GP-C1-D130K` — RTX 3090 24 GB (single) and 2× 3090 | 3090, 390 W limit, Linux; llama.cpp b12974 (72a780e); decode **98.2 tokens/s** at 130K; concurrency 1; unknown; independent; [source](https://github.com/sudoingX/qwen4-35b-mtp)

### qwen4-exact/llama-cpp/iq4-xs/decode/long-depth/unknown/mtp-on

- `GP-B2-D` — RTX 4090 24 GB | same; llama.cpp b12966; decode **202.5 tokens/s** at 56K / 88K / 120K filled; concurrency 1; unknown; independent; [source](https://github.com/adeism/qwen4-35b-a3b-rtx4090-audit)

### qwen4-exact/llama-cpp/iq4-xs/decode/medium-depth/unknown/mtp-unknown

- `AP-A24-D` — M5 / ? / 32 GB / 153; llama.cpp b12977, -fa on, KV q8\_0, lazy Engram, per\_layer\_token\_embd on CPU; decode **30 tokens/s** at 10.2K prompt; concurrency 1; unknown; independent; [source](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/discussions/44)

### qwen4-exact/llama-cpp/iq4-xs/decode/short-depth/unknown/mtp-off

- `GP-C1-D` — RTX 3090 24 GB (single) and 2× 3090 | 3090, 390 W limit, Linux; llama.cpp b12974 (72a780e); decode **121.0 tokens/s** at 1K; concurrency 1; unknown; independent; [source](https://github.com/sudoingX/qwen4-35b-mtp)

### qwen4-exact/llama-cpp/iq4-xs/prefill/long-depth/unknown/mtp-off

- `GP-C1-P130K` — RTX 3090 24 GB (single) and 2× 3090 | 3090, 390 W limit, Linux; llama.cpp b12974 (72a780e); prefill **3500 tokens/s** at 130K prompt TTFT; concurrency 1; unknown; independent; [source](https://github.com/sudoingX/qwen4-35b-mtp)

### qwen4-exact/llama-cpp/iq4-xs/prefill/long-depth/unknown/mtp-on

- `GP-B2-P` — RTX 4090 24 GB | same; llama.cpp b12966; prefill **7538 tokens/s** at 56K / 88K / 120K filled; concurrency 1; unknown; independent; [source](https://github.com/adeism/qwen4-35b-a3b-rtx4090-audit)

### qwen4-exact/llama-cpp/iq4-xs/prefill/medium-depth/unknown/mtp-unknown

- `AP-A24-P` — M5 / ? / 32 GB / 153; llama.cpp b12977, -fa on, KV q8\_0, lazy Engram, per\_layer\_token\_embd on CPU; prefill **293 tokens/s** at 10.2K prompt; concurrency 1; unknown; independent; [source](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/discussions/44)

### qwen4-exact/llama-cpp/iq4-xs/prefill/short-depth/unknown/mtp-off

- `GP-C1-P` — RTX 3090 24 GB (single) and 2× 3090 | 3090, 390 W limit, Linux; llama.cpp b12974 (72a780e); prefill **3051 tokens/s** at pp512; concurrency 1; unknown; independent; [source](https://github.com/sudoingX/qwen4-35b-mtp)

### qwen4-exact/llama-cpp/q4-k-m/decode/long-depth/spill/mtp-on

- `GP-C2-D` — RTX 3090 24 GB (single) and 2× 3090 | 3090; llama.cpp b13023; decode **43.6 tokens/s** at 128K input; concurrency 1; spill; independent; [source](https://github.com/lifeidle/Qwen4-35B-A3B-Benchmarks)

### qwen4-exact/llama-cpp/q4-k-m/decode/long-depth/spill/mtp-unknown

- `GP-R3-D` — Radeon AI PRO R9700 32 GB (and 2× R9700) | R9700; llama.cpp (backend n/s); decode **75.5 tokens/s** at ~150-token and ~120K prompt, 128 gen, reasoning off, 1 pass; concurrency 1; spill; independent; [source](https://www.neoteo.com/en/qwen4-amd-gpu-benchmarks-rates-and-test-setups)

### qwen4-exact/llama-cpp/q4-k-m/decode/long-depth/unknown/mtp-on

- `AP-A20-D` — M5 Ultra Mac Studio / 80 / 96 GB / 1,228; wired limit 84 GiB; macOS 27.2.1; llama.cpp b12977 (+b13004/5, b13043/4), oMLX 0.8.5 &amp; 0.8.6rc1, Splash 1.7.7, Strata 0.2.28, LM Studio 0.4.29–30, mlx-lm PR #2141; decode **100 tokens/s** at 4K→977K; concurrency 1; unknown; independent; [source](https://libre-software.net/ai/qwen4-35b-a3b-mac-studio-m5-ultra/)

### qwen4-exact/llama-cpp/q4-k-m/decode/medium-depth/unknown/mtp-on

- `GP-B4-D` — RTX 4090 24 GB | rented 4090 host; llama.cpp b12973 CUDA 12.8; decode **157.9 tokens/s** at 32K ctx, ~400-token answer; concurrency 1; unknown; independent; [source](https://computingforgeeks.com/run-qwen4-35b-a3b-locally/)

### qwen4-exact/llama-cpp/q4-k-m/prefill/long-depth/unknown/mtp-on

- `AP-A20-P` — M5 Ultra Mac Studio / 80 / 96 GB / 1,228; wired limit 84 GiB; macOS 27.2.1; llama.cpp b12977 (+b13004/5, b13043/4), oMLX 0.8.5 &amp; 0.8.6rc1, Splash 1.7.7, Strata 0.2.28, LM Studio 0.4.29–30, mlx-lm PR #2141; prefill **3087 tokens/s** at 4K→977K; concurrency 1; unknown; independent; [source](https://libre-software.net/ai/qwen4-35b-a3b-mac-studio-m5-ultra/)

### qwen4-exact/llama-cpp/q4-k-xl/decode/long-depth/spill/mtp-unknown

- `GP-B1-D` — RTX 4090 24 GB | 4090, i9-13900K, 128 GB, Win11; llama.cpp b12966; decode **101.7 tokens/s** at fill 2K / 8K / 32K / 64K / 120K; concurrency 1; spill; independent; [source](https://github.com/adeism/qwen4-35b-a3b-rtx4090-audit)

### qwen4-exact/llama-cpp/q4-k-xl/decode/long-depth/unknown/mtp-unknown

- `AP-A9-D` — M4 Max Mac Studio / n/s (546 BW → 40c) / 128 GB; llama.cpp master Metal, no MTP; decode **72 tokens/s** at 64K ctx; concurrency 1; unknown; independent; [source](https://thomaswildetech.com/software-development/ai-agents/hardware-comparison/qwen4-35b-a3b/)

### qwen4-exact/llama-cpp/q4-k-xl/decode/medium-depth/unknown/mtp-on

- `GP-B7-D` — RTX 4090 24 GB | 4090; llama.cpp b12973; decode **149.6 tokens/s** at 32K; concurrency 1; unknown; independent; [source](https://github.com/lifeidle/Qwen4-35B-A3B-Benchmarks)

### qwen4-exact/llama-cpp/q4-k-xl/decode/medium-depth/unknown/mtp-unknown

- `AP-A7-D` — M5 Max MBP (Mac17,6) / 40 / 64 GB / 614; Ollama 0.40.21; llama.cpp master (no hash) llama-server Metal; mlx-lm PR #2141; decode **90 tokens/s** at 512–17K prompts; concurrency 1; unknown; independent; [source](https://github.com/eppser/qwen4-mac-bench)
- `AP-A32-D` — M5 Max 128 GB; llama.cpp (n/s); decode **87 tokens/s** at 0.5K / 32K; concurrency 1; unknown; independent; [source](https://llmcheck.net/benchmarks)

### qwen4-exact/llama-cpp/q4-k-xl/decode/unknown-depth/unknown/mtp-on

- `GP-A1-D` — RTX 5090 32 GB; llama.cpp mainline ≥ PR #33626, CUDA; decode **174.9 tokens/s** at short (not stated); concurrency 1; unknown; developer-vendor; [source](https://unsloth.ai/docs/models/qwen4)
- `GP-G7-D` — DGX Spark / GB10 128 GB (~273 GB/s) | &quot;RTX Spark (128 GB)&quot;; llama.cpp; decode **62.8 tokens/s** at short; concurrency 1; unknown; developer-vendor; [source](https://unsloth.ai/docs/models/qwen4)

### qwen4-exact/llama-cpp/q4-k-xl/decode/unknown-depth/unknown/mtp-unknown

- `AP-A2-D` — M5 Max / ? / 128 GB / 614; llama.cpp mainline Metal (build n/s); decode **91 tokens/s** at not stated; greedy, thinking off; concurrency 1; unknown; developer-vendor; [source](https://unsloth.ai/docs/models/qwen4)

### qwen4-exact/llama-cpp/q4-k-xl/prefill/long-depth/spill/mtp-unknown

- `GP-B1-P` — RTX 4090 24 GB | 4090, i9-13900K, 128 GB, Win11; llama.cpp b12966; prefill **2189 tokens/s** at fill 2K / 8K / 32K / 64K / 120K; concurrency 1; spill; independent; [source](https://github.com/adeism/qwen4-35b-a3b-rtx4090-audit)

### qwen4-exact/llama-cpp/q4-k-xl/prefill/long-depth/yes/mtp-on

- `GP-A3-P` — RTX 5090 32 GB | 5090, 128 GB RAM; llama.cpp b12977 vs Strata 0.2.26; prefill **3520 tokens/s** at 44K and 176K prompts; concurrency 1; yes; independent; [source](https://www.mykolaaleksandrov.dev/posts/2026/12/strata-vs-llamacpp-qwen4/)

### qwen4-exact/llama-cpp/q4-k-xl/prefill/medium-depth/unknown/mtp-on

- `GP-B7-P` — RTX 4090 24 GB | 4090; llama.cpp b12973; prefill **5233 tokens/s** at 32K; concurrency 1; unknown; independent; [source](https://github.com/lifeidle/Qwen4-35B-A3B-Benchmarks)

### qwen4-exact/llama-cpp/q4-k-xl/prefill/medium-depth/unknown/mtp-unknown

- `AP-A32-P` — M5 Max 128 GB; llama.cpp (n/s); prefill **1557 tokens/s** at 0.5K / 32K; concurrency 1; unknown; independent; [source](https://llmcheck.net/benchmarks)

### qwen4-exact/llama-cpp/q6-k-xl/decode/long-depth/unknown/mtp-on

- `GP-F2-D` — Strix Halo (Ryzen AI Max+ 395, 8060S, ~256 GB/s) | 395, 96 GB (48 GB carve-out), Windows; llama.cpp a274a3948 Vulkan; decode **42 tokens/s** at llama-bench pp512 / 2K / 8K / 32K. Server 6.2K / 24.5K / 74.5K; concurrency 1; unknown; independent; [source](https://blog.zakaria.lu/qwen4-35b-a3b-on-a-strix-halo-apu-41-tok-s-37-with-mtp-and-a-75k-token-needle)

### qwen4-exact/llama-cpp/q6-k-xl/prefill/long-depth/unknown/mtp-on

- `GP-F2-P` — Strix Halo (Ryzen AI Max+ 395, 8060S, ~256 GB/s) | 395, 96 GB (48 GB carve-out), Windows; llama.cpp a274a3948 Vulkan; prefill **784 tokens/s** at llama-bench pp512 / 2K / 8K / 32K. Server 6.2K / 24.5K / 74.5K; concurrency 1; unknown; independent; [source](https://blog.zakaria.lu/qwen4-35b-a3b-on-a-strix-halo-apu-41-tok-s-37-with-mtp-and-a-75k-token-needle)

### qwen4-exact/llama-cpp/q8-0/decode/long-depth/unknown/mtp-unknown

- `AP-A26-D` — M1 Max MBP / n/s / 64 GB / 400; llama.cpp b12973 Metal; MLX 0.32.5 + mlx-lm PR #2141; Ollama 0.40.21-rc0; decode **41 tokens/s** at pp512/tg128; 21K/52K/99K/80K; concurrency 1; unknown; independent; [source](https://lilting.ch/en/articles/qwen4-35b-a3b-evo-x2-m1max-test)

### qwen4-exact/llama-cpp/q8-0/prefill/long-depth/unknown/mtp-unknown

- `AP-A26-P` — M1 Max MBP / n/s / 64 GB / 400; llama.cpp b12973 Metal; MLX 0.32.5 + mlx-lm PR #2141; Ollama 0.40.21-rc0; prefill **668 tokens/s** at pp512/tg128; 21K/52K/99K/80K; concurrency 1; unknown; independent; [source](https://lilting.ch/en/articles/qwen4-35b-a3b-evo-x2-m1max-test)

### qwen4-exact/mlx/unknown-quant/decode/short-depth/unknown/mtp-unknown

- `AP-A1-D` — M5 Max MBP / 40? (not stated) / 128 GB / 614; mlx 0.32.5 (mlx\_lm); decode **75 tokens/s** at 512, 4096 prompt; 128 gen; concurrency 1; unknown; developer-vendor; [source](https://unsloth.ai/docs/models/qwen4)

### qwen4-exact/mlx/unknown-quant/prefill/short-depth/unknown/mtp-unknown

- `AP-A1-P` — M5 Max MBP / 40? (not stated) / 128 GB / 614; mlx 0.32.5 (mlx\_lm); prefill **2711 tokens/s** at 512, 4096 prompt; 128 gen; concurrency 1; unknown; developer-vendor; [source](https://unsloth.ai/docs/models/qwen4)

### qwen4-exact/n-s/4-bit/decode/unknown-depth/unknown/mtp-unknown

- `GP-E3-D` — RX 7900 XTX 24 GB | 7900 XTX; n/s; decode **214.8 tokens/s** at n/r; concurrency 1; unknown; aggregator-unverified; [source](https://llamaperf.com/model/qwen4)

### qwen4-exact/not-named/4-bit/decode/unknown-depth/unknown/mtp-unknown

- `GP-A9-D` — RTX 5090 32 GB | 5090; not named; decode **512.9 tokens/s** at n/r; concurrency 1; unknown; aggregator-unverified; [source](https://llamaperf.com/model/qwen4)

### qwen4-exact/omlx/oq3e-mtp/decode/long-depth/unknown/mtp-on

- `AP-A29-D` — M6 / 12 / 32 GB; oMLX 0.8.5; decode **62 tokens/s** at 1K…64K TG; concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/gpus/apple-m6/)

### qwen4-exact/omlx/oq3e-mtp/decode/short-depth/unknown/mtp-on

- `AP-A27-D` — M6 / 12 / 24 GB / 170; oMLX v0.8.5, macOS 27.2.1, TurboQuant KV 4-bit; decode **49 tokens/s** at 4K; concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/gpus/apple-m6/)

### qwen4-exact/omlx/oq3e-mtp/prefill/short-depth/unknown/mtp-on

- `AP-A27-P` — M6 / 12 / 24 GB / 170; oMLX v0.8.5, macOS 27.2.1, TurboQuant KV 4-bit; prefill **1312 tokens/s** at 4K; concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/gpus/apple-m6/)

### qwen4-exact/omlx/oq3e-oq4e-oq6e-mtp/prefill/long-depth/unknown/mtp-on

- `AP-A22-P` — M5 Ultra / 64 &amp; 80 / 96–512 GB; oMLX 0.8.5; prefill **5539 tokens/s** at 1K→195K (TG); concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/gpus/apple-m5-ultra/)

### qwen4-exact/omlx/oq4e-mtp-oq6e/decode/short-depth/unknown/mtp-on

- `AP-A30-D` — M2 Max 96 GB; M2 Ultra 60c 192 GB; M1 Max 64 GB; M5 Pro 64 GB; oMLX 0.8.5; decode **75 tokens/s** at 4K; concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/mac/)

### qwen4-exact/omlx/oq4e-mtp-oq6e/prefill/short-depth/unknown/mtp-on

- `AP-A30-P` — M2 Max 96 GB; M2 Ultra 60c 192 GB; M1 Max 64 GB; M5 Pro 64 GB; oMLX 0.8.5; prefill **856 tokens/s** at 4K; concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/mac/)

### qwen4-exact/omlx/oq4e-mtp/decode/long-depth/unknown/mtp-off

- `AP-A12-D` — M4 Max / 40 / 48 GB / 546; oMLX v0.8.5, macOS 27.2.1; decode **118 tokens/s** at 1K→128K; concurrency 1; unknown; independent; [source](https://omlx.ai/benchmarks/performance/32i8nj70)
- `AP-A13-D` — M4 Max / 40 / 128 GB / 546; oMLX v0.8.5, macOS 15.3.2; decode **81 tokens/s** at 1K→64K; concurrency 1; unknown; independent; [source](https://omlx.ai/benchmarks/performance/qprf6wk2)
- `AP-A16-D` — M3 Max / 40 / 128 GB / 400; oMLX v0.8.5, macOS 26.6.2; decode **93 tokens/s** at 1K→195K; concurrency 1; unknown; independent; [source](https://omlx.ai/benchmarks/performance/wd3nqrme)

### qwen4-exact/omlx/oq4e-mtp/decode/long-depth/unknown/mtp-on

- `AP-A3-D` — M5 Max / 40 / 64 GB / 614; oMLX v0.8.5, macOS 27.2.1; decode **166 tokens/s** at 1K→195K sweep; concurrency 1; unknown; independent; [source](https://omlx.ai/benchmarks/performance/z5gi0tqt)
- `AP-A4-D` — M5 Max / 40 / 128 GB / 614; oMLX v0.8.5, macOS 26.7; decode **152 tokens/s** at 1K→195K; concurrency 1; unknown; independent; [source](https://omlx.ai/benchmarks/performance/7z53oi16)
- `AP-A11-D` — M1 Ultra Mac Studio / n/s / 128 GB / 800; oMLX 0.8.5; decode **100 tokens/s** at 1K(4K PP)/262K/524K/1,048K; concurrency 1; unknown; independent; [source](https://thomaswildetech.com/software-development/ai-agents/hardware-comparison/qwen4-35b-a3b/)
- `AP-A17-D` — M3 Ultra / 80 / 512 GB / 819; oMLX v0.8.5, macOS 26.3.1; decode **127 tokens/s** at 1K→195K; concurrency 1; unknown; independent; [source](https://omlx.ai/benchmarks/performance/oyte7r7s)
- `AP-A21-D` — M5 Ultra / 80 / 256 GB; oMLX 0.8.5; decode **207 tokens/s** at 4K/16K/32K/64K; concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/gpus/apple-m5-ultra/)

### qwen4-exact/omlx/oq4e-mtp/decode/medium-depth/unknown/mtp-on

- `AP-A28-D` — M6 / 12 / 32 GB / 170; oMLX v0.8.5, macOS 27.0; decode **34 tokens/s** at 1K→32K; concurrency 1; unknown; independent; [source](https://omlx.ai/benchmarks/performance/v2uvyzpu)

### qwen4-exact/omlx/oq4e-mtp/prefill/long-depth/unknown/mtp-off

- `AP-A12-P` — M4 Max / 40 / 48 GB / 546; oMLX v0.8.5, macOS 27.2.1; prefill **1624 tokens/s** at 1K→128K; concurrency 1; unknown; independent; [source](https://omlx.ai/benchmarks/performance/32i8nj70)
- `AP-A13-P` — M4 Max / 40 / 128 GB / 546; oMLX v0.8.5, macOS 15.3.2; prefill **1447 tokens/s** at 1K→64K; concurrency 1; unknown; independent; [source](https://omlx.ai/benchmarks/performance/qprf6wk2)
- `AP-A16-P` — M3 Max / 40 / 128 GB / 400; oMLX v0.8.5, macOS 26.6.2; prefill **1401 tokens/s** at 1K→195K; concurrency 1; unknown; independent; [source](https://omlx.ai/benchmarks/performance/wd3nqrme)

### qwen4-exact/omlx/oq4e-mtp/prefill/long-depth/unknown/mtp-on

- `AP-A4-P` — M5 Max / 40 / 128 GB / 614; oMLX v0.8.5, macOS 26.7; prefill **1637 tokens/s** at 1K→195K; concurrency 1; unknown; independent; [source](https://omlx.ai/benchmarks/performance/7z53oi16)
- `AP-A11-P` — M1 Ultra Mac Studio / n/s / 128 GB / 800; oMLX 0.8.5; prefill **1258 tokens/s** at 1K(4K PP)/262K/524K/1,048K; concurrency 1; unknown; independent; [source](https://thomaswildetech.com/software-development/ai-agents/hardware-comparison/qwen4-35b-a3b/)
- `AP-A17-P` — M3 Ultra / 80 / 512 GB / 819; oMLX v0.8.5, macOS 26.3.1; prefill **2013 tokens/s** at 1K→195K; concurrency 1; unknown; independent; [source](https://omlx.ai/benchmarks/performance/oyte7r7s)
- `AP-A21-P` — M5 Ultra / 80 / 256 GB; oMLX 0.8.5; prefill **10913 tokens/s** at 4K/16K/32K/64K; concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/gpus/apple-m5-ultra/)
- `AP-A3-P64K` — M5 Max / 40 / 64 GB / 614; oMLX v0.8.5, macOS 27.2.1; prefill **5625 tokens/s** at 64K prompt; concurrency 1; unknown; independent; [source](https://omlx.ai/benchmarks/performance/z5gi0tqt)

### qwen4-exact/omlx/oq4e-mtp/prefill/medium-depth/unknown/mtp-on

- `AP-A28-P` — M6 / 12 / 32 GB / 170; oMLX v0.8.5, macOS 27.0; prefill **250 tokens/s** at 1K→32K; concurrency 1; unknown; independent; [source](https://omlx.ai/benchmarks/performance/v2uvyzpu)

### qwen4-exact/omlx/oq4e-mtp/prefill/short-depth/unknown/mtp-on

- `AP-A3-P` — M5 Max / 40 / 64 GB / 614; oMLX v0.8.5, macOS 27.2.1; prefill **6103 tokens/s** at 8K prompt; concurrency 1; unknown; independent; [source](https://omlx.ai/benchmarks/performance/z5gi0tqt)

### qwen4-exact/omlx/oq4e/decode/short-depth/unknown/mtp-off

- `AP-A6-D` — M5 Max / 40 / 64 GB; oMLX 0.8.5; decode **123.9 tokens/s** at 1K; concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/gpus/apple-m5-max/)
- `AP-A14-D` — M4 Max / 40 / 64 GB; oMLX 0.8.5; decode **104.7 tokens/s** at 1K; concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/gpus/apple-m4-max/)
- `AP-A15-D` — M4 Max / 32 / 36 GB / 410; oMLX 0.8.5; decode **87 tokens/s** at 1K; concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/gpus/apple-m4-max/)
- `AP-A6-D4K` — M5 Max / 40 / 64 GB; oMLX 0.8.5; decode **75.9 tokens/s** at 4K; concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/gpus/apple-m5-max/)

### qwen4-exact/omlx/oq6e-oq4e/decode/long-depth/unknown/mtp-unknown

- `AP-A18-D` — M3 Ultra / 60 / 256 &amp; 96 GB / 819; oMLX 0.8.5; decode **127 tokens/s** at 1K→195K (TG only); concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/gpus/apple-m3-ultra/)

### qwen4-exact/omlx/oq6e/decode/long-depth/unknown/mtp-off

- `AP-A5-D` — M5 Max / 40 / 128 GB; oMLX 0.8.5; decode **121 tokens/s** at 1K, 64K, 128K, 195K; concurrency 1; unknown; aggregator-unverified; [source](https://getrigbase.com/gpus/apple-m5-max/)

### qwen4-exact/omlx/oq8e-mtp/decode/short-depth/unknown/mtp-on

- `AP-A8-D` — M5 Max MBP / n/s / 128 GB; oMLX + MTP; decode **149 tokens/s** at 8K prompt; concurrency 1; unknown; independent; [source](https://thomaswildetech.com/software-development/ai-agents/hardware-comparison/qwen4-35b-a3b/)

### qwen4-exact/omlx/oq8e-mtp/prefill/short-depth/unknown/mtp-on

- `AP-A8-P` — M5 Max MBP / n/s / 128 GB; oMLX + MTP; prefill **5793 tokens/s** at 8K prompt; concurrency 1; unknown; independent; [source](https://thomaswildetech.com/software-development/ai-agents/hardware-comparison/qwen4-35b-a3b/)

### qwen4-exact/qengine-1-7-2/unknown-quant/decode/long-depth/unknown/mtp-on

- `GP-C4-D` — RTX 3090 24 GB (single) and 2× 3090 | 3090; QEngine 1.7.2; decode **148.3 tokens/s** at 262K; concurrency 1; unknown; aggregator-unverified; [source](https://llamaperf.com/model/qwen4)

### qwen4-exact/sglang/nvfp4/decode/long-depth/unknown/mtp-unknown

- `GP-G4-D` — DGX Spark / GB10 128 GB (~273 GB/s) | same; SGLang PR #55182; decode **49.1 tokens/s** at 262K; concurrency 1; unknown; independent; [source](https://github.com/tonyd2wild/Qwen4-35B-A3B-DGX-Spark)

### qwen4-exact/splash/iq2-m/decode/long-depth/unknown/mtp-unknown

- `AP-A25-D` — M5 / ? / 24 GB; Splash 1.7.7 + DFlash2, int8 KV, expert streaming from SSD; decode **69 tokens/s** at 2K–96K; concurrency 1; unknown; independent; [source](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/discussions/65)

### qwen4-exact/splash/iq2-m/prefill/long-depth/unknown/mtp-unknown

- `AP-A25-P` — M5 / ? / 24 GB; Splash 1.7.7 + DFlash2, int8 KV, expert streaming from SSD; prefill **1100 tokens/s** at 2K–96K; concurrency 1; unknown; independent; [source](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/discussions/65)

### qwen4-exact/strata/iq4-xs/decode/long-depth/unknown/mtp-on

- `GP-B3-D` — RTX 4090 24 GB | same; Strata q4-lite 0.1.74; decode **241.3 tokens/s** at 120K / 234K prompt; concurrency 1; unknown; independent; [source](https://github.com/adeism/qwen4-35b-a3b-rtx4090-audit)

### qwen4-exact/strata/iq4-xs/prefill/long-depth/unknown/mtp-on

- `GP-B3-P` — RTX 4090 24 GB | same; Strata q4-lite 0.1.74; prefill **7176 tokens/s** at 120K / 234K prompt; concurrency 1; unknown; independent; [source](https://github.com/adeism/qwen4-35b-a3b-rtx4090-audit)

### qwen4-exact/strata/q4-k-xl/prefill/long-depth/unknown/mtp-on

- `GP-R5-P` — Radeon AI PRO R9700 32 GB (and 2× R9700) | R9700, Ryzen 5 3600, 64 GB DDR4, Win11, ROCm 7.16.2; Strata 0.1.73 (unmerged qwen4 port, HIP); prefill **2818 tokens/s** at 262K / 512K / 1M ctx; concurrency 1; unknown; independent; [source](https://github.com/Niko1221/Strata/issues/8030)

### qwen4-exact/tensorfold-source-build/nvfp4/decode/long-depth/unknown/mtp-unknown

- `GP-G3-D` — DGX Spark / GB10 128 GB (~273 GB/s) | same; TensorFold (source build); decode **59.7 tokens/s** at 8 × 262K; concurrency 1; unknown; independent; [source](https://github.com/tonyd2wild/Qwen4-35B-A3B-DGX-Spark)

### qwen4-exact/tensorfold-zig/fp8/decode/long-depth/unknown/mtp-unknown

- `GP-G5-D` — DGX Spark / GB10 128 GB (~273 GB/s) | GB10; TensorFold Zig; decode **79.4 tokens/s** at 512K; concurrency 1; unknown; independent; [source](https://mia-ai.net/models/Qwen4-35B-FP8-DGX-Spark)

### qwen4-exact/tensorfold-zig/fp8/prefill/long-depth/unknown/mtp-unknown

- `GP-G5-P` — DGX Spark / GB10 128 GB (~273 GB/s) | GB10; TensorFold Zig; prefill **5377.7 tokens/s** at 512K; concurrency 1; unknown; independent; [source](https://mia-ai.net/models/Qwen4-35B-FP8-DGX-Spark)

### qwen4-exact/vllm/fp8/decode/long-depth/unknown/mtp-on

- `GP-A8-D` — RTX 5090 32 GB | 2× 5090; vLLM, pipeline parallel; decode **172.6 tokens/s** at 262K/seq, 660 and 2,481 in; concurrency 1; unknown; independent; [source](https://hwbusters.com/systems/qwen4-on-four-gb10s-and-two-rtx-5090s/)
- `GP-G6-D` — DGX Spark / GB10 128 GB (~273 GB/s) | 1× GB10; vLLM (version n/s); decode **43.7 tokens/s** at 262K, 26 GiB KV budget; concurrency 1; unknown; independent; [source](https://hwbusters.com/systems/qwen4-on-four-gb10s-and-two-rtx-5090s/)

### qwen4-exact/vllm/fp8/decode/short-depth/unknown/mtp-on

- `GP-B6-D` — RTX 4090 24 GB | 2× 4090; vLLM qwen4 image, TP2; decode **150.4 tokens/s** at 8K ctx; concurrency 1; unknown; independent; [source](https://computingforgeeks.com/run-qwen4-35b-a3b-locally/)

### qwen4-exact/vllm/fp8/prefill/long-depth/unknown/mtp-on

- `GP-G1-P` — DGX Spark / GB10 128 GB (~273 GB/s) | GB10, driver 580.178, CUDA 13.0; vLLM qwen4 image TP1; prefill **4000 tokens/s** at 262K, fp8 KV; concurrency 1; unknown; independent; [source](https://github.com/tonyd2wild/Qwen4-35B-A3B-DGX-Spark)

### qwen4-exact/vllm/iq4r-v4/decode/long-depth/unknown/mtp-unknown

- `GP-R6-D` — Radeon AI PRO R9700 32 GB (and 2× R9700) | 1× and 2× R9700; Radiance 2.6.0 (vLLM-style ROCm fork); decode **180.4 tokens/s** at 262K/request, 8 slots, INT8 KV; concurrency 1; unknown; independent; [source](https://github.com/Dylan997S/r9700x4-local-inference)

### qwen4-exact/vllm/nvfp4/decode/long-depth/unknown/mtp-unknown

- `GP-A5-D` — RTX 5090 32 GB | 5090 stock 600 W, Ryzen 5 5600, PCIe4 x16; vLLM 0.35.0rc1.dev272+g98c7ff973, FlashInfer 0.7.6; decode **632.6 tokens/s** at 131K ctx, 824K KV pool; concurrency 1; unknown; independent; [source](https://github.com/jakubjasionka/qwen4-35b-a3b-rtx5090-vllm)

### qwen4-exact/vllm/nvfp4/decode/medium-depth/unknown/mtp-on

- `GP-H2-D` — RTX PRO 6000 Blackwell 96 GB (budget ceiling) | 2× PRO 6000, TR 7970X; vLLM f247de72b TP2; decode **266.5 tokens/s** at prefill 8K / 32K, decode at 0 ctx; concurrency 1; unknown; independent; [source](https://www.localmaxxing.com/en/inference-benchmarks/cmx9ken5o000po801zbgqyf5j)

### qwen4-exact/vllm/nvfp4/decode/short-depth/unknown/mtp-on

- `GP-A7-D` — RTX 5090 32 GB | 5090, Core Ultra 7, 64 GB; vLLM 0.1.dev26393+gf247de72b; decode **185.7 tokens/s** at 3,584 in / 4,096 out; concurrency 1; unknown; independent; [source](https://discuss.vllm.ai/t/qwen4-35b-nvfp4-rtx5090-3000tk-seg-1m-context/3281)

### qwen4-exact/vllm/nvfp4/prefill/long-depth/unknown/mtp-unknown

- `GP-A5-P` — RTX 5090 32 GB | 5090 stock 600 W, Ryzen 5 5600, PCIe4 x16; vLLM 0.35.0rc1.dev272+g98c7ff973, FlashInfer 0.7.6; prefill **31314 tokens/s** at 131K ctx, 824K KV pool; concurrency 1; unknown; independent; [source](https://github.com/jakubjasionka/qwen4-35b-a3b-rtx5090-vllm)
