#!/usr/bin/env bash
set -euo pipefail

LAB_ROOT="${LAB_ROOT:-$HOME/inference-lab}"
MODEL_ROOT="${MODEL_ROOT:?Set MODEL_ROOT to an external inference-lab/models directory}"
MODEL="${MODEL:-$MODEL_ROOT/Inkling-2-Mini-GGUF/Inkling-2-Mini-UD-Q3_K_XL.gguf}"
MODEL_ALIAS="${MODEL_ALIAS:-unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL}"
N_CTX="${N_CTX:-65536}"
CACHE_TYPE_K="${CACHE_TYPE_K:-q8_0}"
CACHE_TYPE_V="${CACHE_TYPE_V:-q8_0}"
BATCH_SIZE="${BATCH_SIZE:-2048}"
UBATCH_SIZE="${UBATCH_SIZE:-64}"
N_CPU_MOE="${N_CPU_MOE:-0}"
TAILNET_IP="$(tailscale ip -4)"
python3 - "$TAILNET_IP" <<'PY'
import ipaddress
import sys

address = ipaddress.ip_address(sys.argv[1])
if address.version != 4 or address not in ipaddress.ip_network("100.64.0.0/10"):
    raise SystemExit("tailscale ip -4 did not return a carrier-grade Tailscale IPv4 address")
PY
BINARY="${BINARY:-$LAB_ROOT/llama.cpp/llama-b12651/llama-server}"
export HF_HOME="${HF_HOME:-$(dirname "$MODEL_ROOT")/hf-cache}"
export LLAMA_CACHE="${LLAMA_CACHE:-$(dirname "$MODEL_ROOT")/llama-cache}"

exec "$BINARY" \
  --model "$MODEL" --alias "$MODEL_ALIAS" \
  --gpu-layers 999 --n-cpu-moe "$N_CPU_MOE" \
  --ctx-size "$N_CTX" --cache-type-k "$CACHE_TYPE_K" --cache-type-v "$CACHE_TYPE_V" --load-mode none \
  --batch-size "$BATCH_SIZE" --ubatch-size "$UBATCH_SIZE" --no-mmproj \
  --flash-attn on --parallel 1 --jinja --reasoning-budget 0 \
  --host "$TAILNET_IP" --port 8080 -lv 5
