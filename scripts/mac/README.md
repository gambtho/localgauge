# Apple Silicon Metal commands

The commands below keep model files and Hugging Face state off the internal SSD. Set `MODEL_ROOT` to an external volume's `inference-lab/models` directory. `LAB_ROOT` defaults to `~/inference-lab`.

## Install

First create a writable model directory on the external volume. Then run:

```bash
MODEL_ROOT=/path/to/external/inference-lab/models scripts/mac/install.sh
```

The script installs only the prebuilt llama.cpp b12651 macOS arm64 archive under `~/inference-lab`, verifies its published SHA-256, downloads the two approved GGUF files to `MODEL_ROOT`, and verifies their model-file checksums.

## Serve Inkling at 64K

```bash
MODEL_ROOT=/path/to/external/inference-lab/models scripts/mac/serve.sh
```

The server uses one slot, Metal, q8 K/V cache, flash attention, Jinja, `--reasoning-budget 0`, and binds only to the IPv4 address returned by `tailscale ip -4` on port 8080. It runs in the foreground so process ownership stays explicit.

For Qwen3-8B, stop Inkling and run the same wrapper with its measured 32K settings:

```bash
MODEL_ROOT=/path/to/external/inference-lab/models \
MODEL=/path/to/external/inference-lab/models/Qwen3-8B-GGUF/Qwen3-8B-Q4_K_M.gguf \
MODEL_ALIAS='Qwen/Qwen3-8B-GGUF:Q4_K_M' N_CTX=32768 UBATCH_SIZE=128 \
scripts/mac/serve.sh
```

## Probe

With the target endpoint running:

```bash
MODEL='unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL' scripts/mac/probe.sh
MODEL='Qwen/Qwen3-8B-GGUF:Q4_K_M' OUTPUT_DIR=results/mac-mini-qwen scripts/mac/probe.sh
```

Each command measures roughly 1K, 5K and 15K input tokens, cold and warm, three times, with generation capped at 256 tokens and temperature zero. It records server `cache_n`, prompt/generation rates, TTFT, and wall time.

No command uses sudo, Homebrew, launch agents, shell-startup changes, or a system configuration change.
