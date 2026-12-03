#!/usr/bin/env bash
set -euo pipefail

LAB_ROOT="${LAB_ROOT:-$HOME/inference-lab}"
MODEL_ROOT="${MODEL_ROOT:?Set MODEL_ROOT to an external inference-lab/models directory}"
HF_HOME="${HF_HOME:-$(dirname "$MODEL_ROOT")/hf-cache}"
LLAMA_CACHE="${LLAMA_CACHE:-$(dirname "$MODEL_ROOT")/llama-cache}"
HF_CLI="${HF_CLI:-$LAB_ROOT/.venv/bin/hf}"
export HF_HOME LLAMA_CACHE

if [[ ! -x "$HF_CLI" ]]; then
  echo "Hugging Face CLI is required: $HF_CLI (override HF_CLI after installing it)" >&2
  exit 1
fi

mkdir -p "$LAB_ROOT/downloads" "$LAB_ROOT/llama.cpp" "$MODEL_ROOT"
install_lock="$LAB_ROOT/.mac-install.lock"
if ! mkdir "$install_lock" 2>/dev/null; then
  echo "Another install is already using $LAB_ROOT" >&2
  exit 1
fi
trap 'rmdir "$install_lock" 2>/dev/null || true' EXIT

archive="$LAB_ROOT/downloads/llama-b12651-bin-macos-arm64.tar.gz"
asset=https://github.com/ggml-org/llama.cpp/releases/download/b12651/llama-b12651-bin-macos-arm64.tar.gz
if [[ ! -f "$archive" ]] || ! printf '%s  %s\n' '264fd872de61679c45ad57e1e21c2a2a54e29b35734ecf3d50f24166447ab8d2' "$archive" | shasum -a 256 -c - >/dev/null 2>&1; then
  rm -f "$archive"
  curl -fL "$asset" -o "$archive"
fi
printf '%s  %s\n' '264fd872de61679c45ad57e1e21c2a2a54e29b35734ecf3d50f24166447ab8d2' "$archive" | shasum -a 256 -c -

version_dir="$LAB_ROOT/llama.cpp/llama-b12651"
if [[ ! -x "$version_dir/llama-server" ]] || ! "$version_dir/llama-server" --version 2>&1 | grep -q 'build 12651'; then
  staging_dir="$(mktemp -d "$LAB_ROOT/llama.cpp/.b12651.XXXXXX")"
  trap 'rm -rf "$staging_dir"; rmdir "$install_lock" 2>/dev/null || true' EXIT
  tar -xzf "$archive" -C "$staging_dir"
  test -x "$staging_dir/llama-b12651/llama-server"
  "$staging_dir/llama-b12651/llama-server" --version 2>&1 | grep -q 'build 12651'
  rm -rf "$version_dir"
  mv "$staging_dir/llama-b12651" "$version_dir"
  rm -rf "$staging_dir"
  trap 'rmdir "$install_lock" 2>/dev/null || true' EXIT
fi

download_model() (
  local repository="$1" filename="$2" revision="$3" expected="$4" destination="$5"
  local final_file="$destination/$filename"
  mkdir -p "$destination"
  if [[ -f "$final_file" ]] && printf '%s  %s\n' "$expected" "$final_file" | shasum -a 256 -c - >/dev/null 2>&1; then
    return
  fi
  local staging_dir
  staging_dir="$(mktemp -d "$(dirname "$MODEL_ROOT")/.model-download.XXXXXX")"
  trap 'rm -rf "$staging_dir"' EXIT
  "$HF_CLI" download "$repository" "$filename" --revision "$revision" --local-dir "$staging_dir"
  printf '%s  %s\n' "$expected" "$staging_dir/$filename" | shasum -a 256 -c -
  mv "$staging_dir/$filename" "$final_file"
  rm -rf "$staging_dir"
  trap - EXIT
)

download_model \
  unsloth/Inkling-2-Mini-GGUF \
  Inkling-2-Mini-UD-Q3_K_XL.gguf \
  8078d149286eec7193795413b9e0643da6d11fa1 \
  e2d03e8c92ac21cff0e3309b95f40dfd27d1825184f0d2bc09db249797273639 \
  "$MODEL_ROOT/Inkling-2-Mini-GGUF"
download_model \
  Qwen/Qwen3-8B-GGUF \
  Qwen3-8B-Q4_K_M.gguf \
  7c41481f57cb95916b40956ab2f0b139b296d974 \
  d98cdcbd03e17ce47681435b5150e34c1417f50b5c0019dd560e4882c5745785 \
  "$MODEL_ROOT/Qwen3-8B-GGUF"
