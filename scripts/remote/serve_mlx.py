#!/usr/bin/env python3
"""Launch mlx_lm.server on loopback behind the run's authenticated proxy."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import stat
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen
from pathlib import Path
from typing import Any


def build_mlx_commands(
    plan: dict[str, Any],
    *,
    python: Path,
    proxy_script: Path,
    model_root: Path,
    api_key_file: Path,
    upstream_port: int,
) -> dict[str, list[str]]:
    server = plan.get("server") or {}
    port = server.get("port")
    context = int((server.get("args") or {}).get("ctx_size") or 32768)
    parallel = int((server.get("args") or {}).get("parallel") or 1)
    if not isinstance(port, int) or not 1024 <= port <= 65535 or not 1024 <= upstream_port <= 65535 or upstream_port == port:
        raise ValueError("MLX ports must be distinct valid loopback ports")
    if server.get("host", "127.0.0.1") != "127.0.0.1":
        raise ValueError("MLX server must use loopback host")
    return {
        "mlx": [
            str(python), "-m", "mlx_lm.server",
            "--model", str(model_root),
            "--host", "127.0.0.1",
            "--port", str(upstream_port),
            "--max-tokens", "8192",
            "--decode-concurrency", str(parallel),
            "--prompt-concurrency", str(parallel),
        ],
        "proxy": [
            str(python), str(proxy_script),
            "--upstream-port", str(upstream_port),
            "--listen-port", str(port),
            "--api-key-file", str(api_key_file),
            "--model-alias", str(server.get("model_alias") or "mlx-model"),
            "--context-window", str(context),
            "--slots", str(parallel),
            "--build-info", "mlx-lm 0.32.2",
        ],
    }


def wait_for_services(processes: list[Any], probe, *, timeout: float = 180, poll_interval: float = 0.2) -> None:
    """Require launched MLX/proxy children to remain alive until health is served."""
    deadline = time.monotonic() + timeout
    last_error = None
    while time.monotonic() < deadline:
        for process in processes:
            if process.poll() is not None:
                raise RuntimeError("MLX child exited before authenticated endpoint health")
        try:
            probe()
            return
        except (OSError, TimeoutError, URLError) as error:
            last_error = error
            time.sleep(poll_interval)
    raise RuntimeError(f"MLX services did not become healthy: {type(last_error).__name__}")


def _portable_argv(argv: list[str]) -> list[str]:
    path_flags = {"--model", "--api-key-file"}
    result = []
    previous = ""
    for index, value in enumerate(argv):
        if index == 0 or previous in path_flags or Path(value).is_absolute():
            if Path(value).is_absolute():
                value = Path(value).name
        result.append(value)
        previous = argv[index]
    return result


def portable_receipt(processes: list[dict[str, Any]], *, key: str, commands: dict[str, list[str]]) -> dict[str, Any]:
    serialized = {
        "schema_version": 1,
        "bind": "127.0.0.1",
        "processes": processes,
        "commands": {name: shlex.join(_portable_argv(argv)) for name, argv in commands.items()},
    }
    text = json.dumps(serialized, sort_keys=True)
    if key and key in text:
        raise ValueError("API key appeared in portable MLX receipt")
    return serialized


def launch(args: argparse.Namespace) -> dict[str, Any]:
    plan = json.loads(args.plan.read_text())
    mode = stat.S_IMODE(args.api_key_file.stat().st_mode)
    if mode != 0o600:
        raise ValueError("API key file must have mode 0600")
    key = args.api_key_file.read_text().strip()
    if not key:
        raise ValueError("API key file is empty")
    commands = build_mlx_commands(
        plan,
        python=args.python,
        proxy_script=args.proxy_script,
        model_root=args.model_root,
        api_key_file=args.api_key_file,
        upstream_port=args.upstream_port,
    )
    for path in (args.mlx_log, args.proxy_log, args.pid_file, args.receipt):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    process_list = []
    process_handles = []
    try:
        for name, log_path in (("mlx", args.mlx_log), ("proxy", args.proxy_log)):
            descriptor = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            process = subprocess.Popen(commands[name], stdout=descriptor, stderr=subprocess.STDOUT, start_new_session=True)
            os.close(descriptor)
            process_list.append({"name": name, "pid": process.pid})
            process_handles.append(process)
        wait_for_services(
            process_handles,
            lambda: urlopen(f"http://127.0.0.1:{args.upstream_port}/health", timeout=2).close(),
        )
        args.pid_file.write_text(json.dumps(process_list, sort_keys=True) + "\n")
        args.pid_file.chmod(0o600)
        receipt = portable_receipt(process_list, key=key, commands=commands)
        args.receipt.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
        args.receipt.chmod(0o600)
    except BaseException:
        for item in process_list:
            try:
                os.killpg(item["pid"], 15)
            except ProcessLookupError:
                pass
        raise
    return receipt


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--plan", type=Path, required=True)
    result.add_argument("--python", type=Path, required=True)
    result.add_argument("--proxy-script", type=Path, required=True)
    result.add_argument("--model-root", type=Path, required=True)
    result.add_argument("--api-key-file", type=Path, required=True)
    result.add_argument("--upstream-port", type=int, default=18081)
    result.add_argument("--mlx-log", type=Path, required=True)
    result.add_argument("--proxy-log", type=Path, required=True)
    result.add_argument("--pid-file", type=Path, required=True)
    result.add_argument("--receipt", type=Path, required=True)
    return result


def main() -> int:
    try:
        launch(parser().parse_args())
    except (OSError, ValueError, subprocess.SubprocessError, json.JSONDecodeError) as error:
        print(f"MLX server launch stopped: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
