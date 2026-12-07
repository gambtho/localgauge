#!/usr/bin/env python3
"""Run fixed-length llama-batched-bench rows with paging snapshots."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from typing import Any, Callable
from pathlib import Path


def command(binary: Path, model: Path, args: dict, prompt: int) -> list[str]:
    return [
        str(binary), "-m", str(model),
        "-c", "65536",
        "-b", str(args.get("batch_size", 2048)),
        "-ub", str(args.get("ubatch_size", 512)),
        "-ctk", str(args.get("cache_type_k", "q8_0")),
        "-ctv", str(args.get("cache_type_v", "q8_0")),
        "-ngl", str(args.get("gpu_layers", 999)),
        "-ncmoe", str(args.get("cpu_moe", 0)),
        "-fa", "on" if args.get("flash_attention", True) else "off",
        "-npp", str(prompt),
        "-ntg", "256",
        "-npl", "1,2,4",
        "--output-format", "jsonl",
        "-v",
    ]


def run_process_with_samples(
    process: subprocess.Popen[str],
    *,
    sample: Callable[[int], dict[str, Any]],
    timeout: float,
    sample_interval: float = 1.0,
) -> tuple[str, list[dict[str, Any]]]:
    """Collect live process counters while bounding and reaping the child."""
    deadline = time.monotonic() + timeout
    samples: list[dict[str, Any]] = []
    try:
        samples.append(sample(process.pid))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(process.args, timeout)
            try:
                stdout, _ = process.communicate(timeout=min(sample_interval, remaining))
                return stdout, samples
            except subprocess.TimeoutExpired:
                if process.poll() is None:
                    samples.append(sample(process.pid))
                if time.monotonic() >= deadline:
                    raise
    except BaseException:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
        raise


def snapshot(paging_script: Path, pid: int) -> dict:
    completed = subprocess.run(
        [sys.executable, str(paging_script), "--pid", str(pid)],
        text=True, capture_output=True, timeout=120, check=False,
    )
    return json.loads(completed.stdout) if completed.returncode == 0 and completed.stdout else {}


def run(args: argparse.Namespace) -> dict:
    plan = json.loads(args.plan.read_text())
    server = plan["server"]
    relative = Path(plan["model"]["files"][0]["path"])
    model = args.model_root / relative
    if not args.binary.is_file() or not model.is_file():
        raise ValueError("batched benchmark binary or model is missing")
    before_host = snapshot(args.paging_script, 0)
    rows = []
    for prompt in (512, 8192):
        argv = command(args.binary, model, server["args"], prompt)
        with args.output.open("ab") if rows else args.output.open("wb") as log:
            process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            stdout, samples = run_process_with_samples(
                process,
                sample=lambda pid: snapshot(args.paging_script, pid),
                timeout=3 * 60 * 60,
            )
            log.write(stdout.encode("utf-8", errors="replace"))
        running = samples[0] if samples else {}
        after = samples[-1] if samples else {}
        rows.append({
            "prompt_tokens": prompt,
            "returncode": process.returncode,
            "command": [Path(value).name if index in {0} else value for index, value in enumerate(argv)],
            "running": running,
            "finished": after,
            "stdout_sha256": __import__("hashlib").sha256(stdout.encode()).hexdigest(),
        })
    return {"schema_version": 1, "record_type": "batched_bench", "before_host": before_host, "rows": rows}


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--plan", type=Path, required=True)
    result.add_argument("--binary", type=Path, required=True)
    result.add_argument("--model-root", type=Path, required=True)
    result.add_argument("--paging-script", type=Path, required=True)
    result.add_argument("--output", type=Path, required=True)
    return result


def main() -> int:
    args = parser().parse_args()
    try:
        document = run(args)
    except (OSError, ValueError, subprocess.SubprocessError, json.JSONDecodeError) as error:
        print(f"batched benchmark stopped: {error}", file=sys.stderr)
        return 2
    print(json.dumps(document, indent=2, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
