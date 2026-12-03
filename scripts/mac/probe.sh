#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "$0")/../.." && pwd)}"
TAILNET_IP="${TAILNET_IP:-$(tailscale ip -4)}"
if [[ -z "$TAILNET_IP" ]]; then
  echo "TAILNET_IP is empty; set it or make tailscale ip -4 available" >&2
  exit 1
fi
MODEL="${MODEL:-unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL}"
OUTPUT_DIR="${OUTPUT_DIR:-results}"
MACHINE_ID="${MACHINE_ID:-apple-m6-mac-mini-24gb}"

cd "$REPO_ROOT"
args=(
  --base-url "http://$TAILNET_IP:8080/v1"
  --model "$MODEL"
  --machine-id "$MACHINE_ID"
)
if [[ -n "${SERVER_COMMAND:-}" ]]; then
  args+=(--server-command "$SERVER_COMMAND")
fi
python3 -m bench.speed_probe "${args[@]}" \
  --prompt-token-targets 1000 5000 15000 \
  --repetitions 3 --max-tokens 256 --temperature 0 \
  --output-dir "$OUTPUT_DIR"
