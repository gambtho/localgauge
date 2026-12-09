#!/usr/bin/env python3
"""Launch pinned oMLX on one loopback port with isolated operator-private state."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen


def build_omlx_command(
    plan: dict[str, Any],
    *,
    python: Path,
    model_root: Path,
    base_path: Path,
) -> list[str]:
    server = plan.get("server") or {}
    args = server.get("args") or {}
    port = server.get("port")
    concurrency = args.get("max_concurrent_requests")
    if not isinstance(port, int) or not 1024 <= port <= 65535:
        raise ValueError("oMLX port must be a valid loopback port")
    if concurrency != 1:
        raise ValueError("oMLX is C1-only in this serving path")
    model_alias = str(server.get("model_alias") or "")
    if not model_alias or model_root.name != model_alias:
        raise ValueError("oMLX model directory name must match server.model_alias")
    if server.get("host", "127.0.0.1") != "127.0.0.1":
        raise ValueError("oMLX server must use loopback host")
    return [
        str(python), "-m", "omlx.cli", "serve",
        "--model-dir", str(model_root),
        "--base-path", str(base_path),
        "--host", "127.0.0.1",
        "--port", str(port),
        "--max-concurrent-requests", "1",
        "--paged-ssd-cache-dir", str(base_path / "cache" / "paged"),
        "--paged-ssd-cache-max-size", "10GB",
        "--hot-cache-max-size", "2GB",
        "--headless",
    ]


def portable_receipt(
    *,
    process: dict[str, Any],
    key: str,
    command: list[str],
) -> dict[str, Any]:
    portable: list[str] = []
    previous = ""
    for value in command:
        if Path(value).is_absolute() or previous in {
            "--model-dir", "--base-path", "--paged-ssd-cache-dir",
        }:
            value = Path(value).name
        portable.append(value)
        previous = value
    serialized = {
        "schema_version": 1,
        "bind": "127.0.0.1",
        "process": process,
        "command": shlex.join(portable),
    }
    if key and key in json.dumps(serialized, sort_keys=True):
        raise ValueError("API key appeared in portable oMLX receipt")
    return serialized


def prepare_pid_file(path: Path) -> None:
    """Remove a stale record, or preserve and refuse a still-live oMLX owner."""
    if not path.exists():
        return
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"oMLX PID record is invalid: {error}") from error
    if not isinstance(records, list) or not records:
        raise RuntimeError("oMLX PID record is invalid")
    live = []
    for record in records:
        if not isinstance(record, dict) or record.get("name") != "omlx":
            raise RuntimeError("oMLX PID record has an unexpected owner")
        pid = record.get("pid")
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            raise RuntimeError("oMLX PID record has an invalid process id")
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            continue
        except PermissionError:
            live.append(pid)
        else:
            live.append(pid)
    if live:
        raise RuntimeError(f"refusing oMLX relaunch while live oMLX process exists: {live}")
    path.unlink()


def wait_for_health(
    *,
    port: int,
    api_key: str,
    process: subprocess.Popen[Any],
    timeout: float = 240,
    poll_interval: float = 0.2,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("oMLX exited before endpoint health")
        request = Request(
            f"http://127.0.0.1:{port}/health",
            headers={"Accept": "application/json", "Authorization": f"Bearer {api_key}"},
        )
        try:
            with urlopen(request, timeout=3) as response:
                document = json.load(response)
            if document.get("status") == "healthy":
                return document
            last_error = RuntimeError(str(document))
        except (OSError, TimeoutError, URLError, ValueError, json.JSONDecodeError) as error:
            last_error = error
        time.sleep(poll_interval)
    raise RuntimeError(f"oMLX endpoint did not become healthy: {last_error}")


def launch(args: argparse.Namespace) -> dict[str, Any]:
    plan = json.loads(args.plan.read_text())
    mode = stat.S_IMODE(args.api_key_file.stat().st_mode)
    if mode != 0o600:
        raise ValueError("API key file must have mode 0600")
    key = args.api_key_file.read_text(encoding="utf-8").strip()
    if not key:
        raise ValueError("API key file is empty")
    command = build_omlx_command(
        plan,
        python=args.python,
        model_root=args.model_root,
        base_path=args.base_path,
    )
    for path in (args.log, args.pid_file, args.receipt):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    cache = args.base_path / "cache"
    temporary = args.base_path / "tmp"
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary.mkdir(parents=True, exist_ok=True, mode=0o700)
    environment = os.environ.copy()
    environment.update({
        "OMLX_API_KEY": key,
        "HF_HOME": str(cache / "huggingface"),
        "HF_HUB_CACHE": str(cache / "huggingface" / "hub"),
        "HUGGINGFACE_HUB_CACHE": str(cache / "huggingface" / "hub"),
        "XDG_CACHE_HOME": str(cache / "xdg"),
        "UV_CACHE_DIR": str(cache / "uv"),
        "TMPDIR": str(temporary),
    })
    descriptor = os.open(args.log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    prepare_pid_file(args.pid_file)
    process = None
    try:
        process = subprocess.Popen(
            command,
            stdout=descriptor,
            stderr=subprocess.STDOUT,
            env=environment,
            start_new_session=True,
        )
        os.close(descriptor)
        descriptor = -1
        process_record = {"name": "omlx", "pid": process.pid}
        args.pid_file.write_text(json.dumps([process_record], sort_keys=True) + "\n")
        args.pid_file.chmod(0o600)
        wait_for_health(port=int(plan["server"]["port"]), api_key=key, process=process)
        receipt = portable_receipt(process=process_record, key=key, command=command)
        args.receipt.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
        args.receipt.chmod(0o600)
        return receipt
    except BaseException:
        if process is not None:
            try:
                os.killpg(process.pid, 15)
            except ProcessLookupError:
                pass
        raise
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--plan", type=Path, required=True)
    result.add_argument("--python", type=Path, required=True)
    result.add_argument("--model-root", type=Path, required=True)
    result.add_argument("--api-key-file", type=Path, required=True)
    result.add_argument("--base-path", type=Path, required=True)
    result.add_argument("--log", type=Path, required=True)
    result.add_argument("--pid-file", type=Path, required=True)
    result.add_argument("--receipt", type=Path, required=True)
    return result


def main() -> int:
    try:
        launch(parser().parse_args())
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, json.JSONDecodeError) as error:
        print(f"oMLX server launch stopped: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
