#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "$0")/../.." && pwd)}"
TAILNET_IP="$(tailscale ip -4)"
python3 - "$TAILNET_IP" <<'PY'
import ipaddress
import sys

address = ipaddress.ip_address(sys.argv[1])
if address.version != 4 or address not in ipaddress.ip_network("100.64.0.0/10"):
    raise SystemExit("tailscale ip -4 did not return a carrier-grade Tailscale IPv4 address")
PY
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
