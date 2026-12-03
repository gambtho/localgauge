#!/usr/bin/env bash
set -euo pipefail

LAB_ROOT="${LAB_ROOT:-$HOME/inference-lab}"
MODEL_ROOT="${MODEL_ROOT:?Set MODEL_ROOT to an external inference-lab/models directory}"
HF_HOME="${HF_HOME:-$(dirname "$MODEL_ROOT")/hf-cache}"
LLAMA_CACHE="${LLAMA_CACHE:-$(dirname "$MODEL_ROOT")/llama-cache}"
export HF_HOME LLAMA_CACHE

mkdir -p "$LAB_ROOT/downloads" "$LAB_ROOT/llama.cpp/current" "$MODEL_ROOT"
archive="$LAB_ROOT/downloads/llama-b12651-bin-macos-arm64.tar.gz"
asset=https://github.com/ggml-org/llama.cpp/releases/download/b12651/llama-b12651-bin-macos-arm64.tar.gz
if [[ ! -f "$archive" ]]; then
  curl -fL "$asset" -o "$archive"
fi
printf '%s  %s\n' '264fd872de61679c45ad57e1e21c2a2a54e29b35734ecf3d50f24166447ab8d2' "$archive" | shasum -a 256 -c -
tar -xzf "$archive" -C "$LAB_ROOT/llama.cpp/current"

HF_CLI="${HF_CLI:-$LAB_ROOT/.venv/bin/hf}"
"$HF_CLI" download unsloth/Inkling-2-Mini-GGUF Inkling-2-Mini-UD-Q3_K_XL.gguf \
  --revision 8078d149286eec7193795413b9e0643da6d11fa1 \
  --local-dir "$MODEL_ROOT/Inkling-2-Mini-GGUF"
"$HF_CLI" download Qwen/Qwen3-8B-GGUF Qwen3-8B-Q4_K_M.gguf \
  --revision 7c41481f57cb95916b40956ab2f0b139b296d974 \
  --local-dir "$MODEL_ROOT/Qwen3-8B-GGUF"

printf '%s  %s\n' 'e2d03e8c92ac21cff0e3309b95f40dfd27d1825184f0d2bc09db249797273639' "$MODEL_ROOT/Inkling-2-Mini-GGUF/Inkling-2-Mini-UD-Q3_K_XL.gguf" | shasum -a 256 -c -
printf '%s  %s\n' 'd98cdcbd03e17ce47681435b5150e34c1417f50b5c0019dd560e4882c5745785' "$MODEL_ROOT/Qwen3-8B-GGUF/Qwen3-8B-Q4_K_M.gguf" | shasum -a 256 -c -
