#!/usr/bin/env python3
"""Launch a pinned llama.cpp server on loopback with a per-run API key."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any


def read_api_key(path: Path) -> str:
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode != 0o600:
        raise ValueError("API key file must have mode 0600")
    key = path.read_text(encoding="utf-8").strip()
    if not key or any(ord(character) < 32 or ord(character) == 127 for character in key):
        raise ValueError("API key file is empty or contains control characters")
    return key


def _model_file(plan: dict[str, Any], model_root: Path) -> Path:
    files = (plan.get("model") or {}).get("files")
    if not isinstance(files, list) or not files:
        raise ValueError("plan model files are required")
    relative = str((files[0] or {}).get("path") or "")
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or not relative:
        raise ValueError("model path must be relative")
    return model_root / path


def build_llama_server_argv(
    plan: dict[str, Any],
    binary: Path,
    model_root: Path,
    api_key: str,
    *,
    require_files: bool = False,
) -> list[str]:
    """Build a loopback-only llama.cpp command without persisting the key."""
    server = plan.get("server") or {}
    if server.get("host", "127.0.0.1") != "127.0.0.1":
        raise ValueError("server plan must use loopback host 127.0.0.1")
    port = server.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
        raise ValueError("server port must be between 1024 and 65535")
    model = _model_file(plan, Path(model_root))
    if require_files and not model.is_file():
        raise ValueError("first model shard is missing")
    binary_path = Path(binary)
    if require_files and not binary_path.is_file():
        raise ValueError("llama-server binary is missing")
    args = server.get("args") or {}
    command = [
        str(binary_path),
        "--model", str(model),
        "--alias", str(server.get("model_alias") or plan.get("id") or "remote-model"),
        "--host", "127.0.0.1",
        "--port", str(port),
        "--api-key", api_key,
        "--parallel", str(int(args.get("parallel", 1))),
        "--ctx-size", str(int(args.get("ctx_size", 65536))),
        "--batch-size", str(int(args.get("batch_size", 2048))),
        "--ubatch-size", str(int(args.get("ubatch_size", 512))),
        "--cache-type-k", str(args.get("cache_type_k", "q8_0")),
        "--cache-type-v", str(args.get("cache_type_v", "q8_0")),
        "--gpu-layers", str(int(args.get("gpu_layers", 999))),
        "--n-cpu-moe", str(int(args.get("cpu_moe", 0))),
        "--flash-attn", "on" if bool(args.get("flash_attention", True)) else "off",
        "--jinja",
        "--no-mmproj",
        "--load-mode", "none",
    ]
    chat_template_kwargs = args.get("chat_template_kwargs")
    if isinstance(chat_template_kwargs, dict) and chat_template_kwargs:
        command += [
            "--chat-template-kwargs",
            json.dumps(chat_template_kwargs, sort_keys=True, separators=(",", ":")),
        ]
    mtp = int(args.get("mtp", 0))
    if mtp < 0:
        raise ValueError("MTP depth cannot be negative")
    if mtp > 0:
        raise ValueError("positive MTP depth requires an explicit draft-model configuration")
    return command


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def verify_launch_artifacts(plan: dict[str, Any], binary: Path, model_root: Path) -> dict[str, Any]:
    """Bind a launch to the exact binary and first pinned model shard."""
    expected_binary = (plan.get("runtime") or {}).get("executable_sha256")
    if not isinstance(expected_binary, str) or len(expected_binary) != 64:
        raise ValueError("runtime.executable_sha256 is required for llama.cpp launch")
    if not binary.is_file():
        raise ValueError("llama-server binary is missing")
    binary_sha = _file_sha256(binary)
    if binary_sha != expected_binary:
        raise ValueError("llama-server binary SHA-256 does not match the plan")
    files = (plan.get("model") or {}).get("files")
    if not isinstance(files, list) or not files:
        raise ValueError("plan model shards are required")
    shards = []
    for record in files:
        relative = Path(str((record or {}).get("path") or ""))
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            raise ValueError("model shard path must be relative")
        model = model_root / relative
        expected_size = (record or {}).get("size_bytes")
        expected_sha = (record or {}).get("sha256")
        if not model.is_file() or model.stat().st_size != expected_size:
            raise ValueError(f"model shard {model.name} size does not match the plan")
        model_sha = _file_sha256(model)
        if model_sha != expected_sha:
            raise ValueError(f"model shard {model.name} SHA-256 does not match the plan")
        shards.append({"file": model.name, "sha256": model_sha, "size_bytes": model.stat().st_size})
    return {
        "binary_sha256": binary_sha,
        "model_sha256": shards[0]["sha256"],
        "model_size_bytes": shards[0]["size_bytes"],
        "model_file": shards[0]["file"],
        "model_shards": shards,
    }


def portable_command(argv: list[str], *, api_key: str) -> str:
    """Redact secret and absolute runtime/model paths for public receipts."""
    portable: list[str] = []
    previous = ""
    path_flags = {"--model"}
    for index, word in enumerate(argv):
        if word == api_key:
            value = "[REDACTED]"
        elif index == 0 or previous in path_flags:
            path = Path(word)
            value = path.name if path.is_absolute() else word
        else:
            value = word
        portable.append(value)
        previous = word
    return shlex.join(portable).replace("'[REDACTED]'", "[REDACTED]")


def launch(
    *,
    plan_path: Path,
    binary: Path,
    model_root: Path,
    api_key_file: Path,
    log_path: Path,
    pid_path: Path,
    receipt_path: Path,
) -> int:
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("cannot read plan") from error
    key = read_api_key(api_key_file)
    identity = verify_launch_artifacts(plan, binary, model_root)
    command = build_llama_server_argv(plan, binary, model_root, key, require_files=True)
    log_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        process = subprocess.Popen(command, stdout=descriptor, stderr=subprocess.STDOUT, start_new_session=True)
    finally:
        os.close(descriptor)
    for path in (pid_path, receipt_path):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.touch(mode=0o600, exist_ok=True)
        path.chmod(0o600)
    pid_path.write_text(f"{process.pid}\n")
    receipt_path.write_text(json.dumps({
        "schema_version": 1,
        "pid": process.pid,
        "bind": "127.0.0.1",
        "port": plan["server"]["port"],
        "command": portable_command(command, api_key=key),
        "artifacts": identity,
    }, indent=2, sort_keys=True) + "\n")
    return process.pid


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--plan", type=Path, required=True)
    result.add_argument("--binary", type=Path, required=True)
    result.add_argument("--model-root", type=Path, required=True)
    result.add_argument("--api-key-file", type=Path, required=True)
    result.add_argument("--log", type=Path, required=True)
    result.add_argument("--pid", type=Path, required=True)
    result.add_argument("--receipt", type=Path, required=True)
    return result


def main() -> int:
    args = parser().parse_args()
    try:
        pid = launch(
            plan_path=args.plan,
            binary=args.binary,
            model_root=args.model_root,
            api_key_file=args.api_key_file,
            log_path=args.log,
            pid_path=args.pid,
            receipt_path=args.receipt,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"server launch stopped: {error}", file=sys.stderr)
        return 2
    print(f"server pid {pid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
