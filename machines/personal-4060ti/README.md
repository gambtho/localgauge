# Reference machine: 4060 Ti 16 GB

Portable facts for the reference machine. The reusable benchmark does not depend on this file.

## Reference hardware

- Reference machine: RTX 4060 Ti 16 GB, Ryzen 9 5900X, 128 GB DDR4, WSL2
- Windows 11 host; Ubuntu 24.04.5 under WSL2
- About 62 GiB assigned to WSL2
- NVIDIA driver 577.00, CUDA 12.9
- llama.cpp build 12652, commit `212c547fe`
- Model: `unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M`, UD-Q4_K_M weights

## Supplied server command (do not run without owner approval)

```bash
llama serve -hf unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M --gpu-layers 999 --n-cpu-moe 6 \
  --ctx-size 65536 --cache-type-k q8_0 --cache-type-v q8_0 --load-mode none \
  --batch-size 2048 --ubatch-size 128 --no-mmproj --flash-attn on --parallel 1 --jinja \
  --host 127.0.0.1 --port 8080 -lv 5 2>&1 | tee ~/inkling-server-64k-tools.log
```

This command was recorded as the intended configuration for the earlier benchmark work. The measured run stopped and started the server only under explicit approval, then restored this exact command as its final state.

## Measurement notes

- 2026-11-30: an initial check found no listener after a WSL reboot, so no benchmark was attempted then.
- The reference configuration later reported `/health` 200, `/props` `n_ctx=65536`, build `b12652-212c547fe`, one slot, and 15,754 MiB GPU memory used.
- A direct check found the server healthy, with the same build and context, one slot, 15,754 MiB used / 16,380 MiB total, and 0% utilization while idle.
- The wrapper read live `n_ctx` from `/props`; no hard-coded context size was used for the normal local profile.
- The earlier benchmark used llama.cpp `cache_prompt: false` for cold measurements after unrelated prompts failed to evict the prior retained branch. Authorized restarts are recorded below.

## Server configurations

All commands bind only to loopback and use the same llama.cpp build. The committed results and fit evidence live under `results/reference/`; the comparison is in `docs/quantization-comparison.md`.

### Q3_K_XL 64K

```bash
llama serve -hf unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL --gpu-layers 999 --n-cpu-moe 0 \
  --ctx-size 65536 --cache-type-k q8_0 --cache-type-v q8_0 --load-mode none \
  --batch-size 2048 --ubatch-size 128 --no-mmproj --flash-attn on --parallel 1 --jinja \
  --host 127.0.0.1 --port 8080 -lv 5
```

128K Q4-KV capacity check:

```bash
llama serve -hf unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL --gpu-layers 999 --n-cpu-moe 0 \
  --ctx-size 131072 --cache-type-k q4_0 --cache-type-v q4_0 --load-mode none \
  --batch-size 2048 --ubatch-size 64 --no-mmproj --flash-attn on --parallel 1 --jinja \
  --host 127.0.0.1 --port 8080 -lv 5
```

### IQ4_XS 64K

```bash
llama serve -hf unsloth/Inkling-2-Mini-GGUF:UD-IQ4_XS --gpu-layers 999 --n-cpu-moe 1 \
  --ctx-size 65536 --cache-type-k q8_0 --cache-type-v q8_0 --load-mode none \
  --batch-size 2048 --ubatch-size 64 --no-mmproj --flash-attn on --parallel 1 --jinja \
  --host 127.0.0.1 --port 8080 -lv 5
```

128K Q4-KV capacity command:

```bash
llama serve -hf unsloth/Inkling-2-Mini-GGUF:UD-IQ4_XS --gpu-layers 999 --n-cpu-moe 3 \
  --ctx-size 131072 --cache-type-k q4_0 --cache-type-v q4_0 --load-mode none \
  --batch-size 2048 --ubatch-size 32 --no-mmproj --flash-attn on --parallel 1 --jinja \
  --host 127.0.0.1 --port 8080 -lv 5
```

### Q4_K_M 32K

```bash
llama serve -hf unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M --gpu-layers 999 --n-cpu-moe 6 \
  --ctx-size 32768 --cache-type-k q8_0 --cache-type-v q8_0 --load-mode none \
  --batch-size 2048 --ubatch-size 256 --no-mmproj --flash-attn on --parallel 1 --jinja \
  --host 127.0.0.1 --port 8080 -lv 5
```

### Q4_K_M 64K with reasoning budget 4096

```bash
llama serve -hf unsloth/Inkling-2-Mini-GGUF:UD-Q4_K_M --gpu-layers 999 --n-cpu-moe 6 \
  --ctx-size 65536 --cache-type-k q8_0 --cache-type-v q8_0 --load-mode none \
  --batch-size 2048 --ubatch-size 128 --reasoning on --reasoning-budget 4096 \
  --no-mmproj --flash-attn on --parallel 1 --jinja --host 127.0.0.1 --port 8080 -lv 5
```

### Q8_K_XL 64K non-fit record

The best 64K load-only attempt used Q4 KV, `--n-cpu-moe 7`, and `--ubatch-size 16`. It loaded but a 5,015-token prompt exceeded 1500 seconds. Do not treat this as a usable server command. Earlier Q8-KV `n-cpu-moe 7/8` attempts completed the same probe at only 21-25 prefill t/s and 5.9-6.4 generation t/s.

`nvidia-smi` is available at `/usr/lib/wsl/lib/nvidia-smi` in this environment.
