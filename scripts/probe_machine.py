#!/usr/bin/env python3
"""Emit portable machine facts for Localgauge without host or user identity."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path
from typing import Any


def _model_name(cpuinfo: str) -> str | None:
    match = re.search(r"^model name\s*:\s*(.+)$", cpuinfo, flags=re.MULTILINE)
    return match.group(1).strip() if match else None


def _mem_mib(meminfo: str) -> int | None:
    match = re.search(r"^MemTotal:\s*(\d+)\s*kB$", meminfo, flags=re.MULTILINE)
    return int(match.group(1)) // 1024 if match else None


def _os_name(os_release: str) -> str | None:
    match = re.search(r'^PRETTY_NAME="?([^"\n]+)"?$', os_release, flags=re.MULTILINE)
    return match.group(1).strip() if match else None


def _llama_build(text: str) -> str | None:
    match = re.search(r"\b(b\d+(?:-[0-9a-f]{6,40})?)\b", text, flags=re.IGNORECASE)
    return match.group(1) if match else None


def machine_record(
    *,
    machine_id: str,
    nvidia_csv: str,
    nvidia_banner: str,
    cpuinfo: str,
    meminfo: str,
    os_release: str,
    llama_version: str,
    os_label: str | None = None,
) -> dict[str, Any]:
    """Build a portable record from raw local probe output."""
    columns = next((line.split(",") for line in nvidia_csv.splitlines() if line.strip()), [])
    columns = [column.strip() for column in columns]
    gpu = columns[0] if columns else None
    try:
        vram = int(columns[1])
    except (IndexError, ValueError):
        vram = None
    driver = columns[2] if len(columns) > 2 and columns[2] else None
    cuda_match = re.search(r"CUDA Version:\s*([0-9.]+)", nvidia_banner)
    os_name = _os_name(os_release)
    if os_name and os_label:
        os_name = f"{os_name} ({os_label})"
    record: dict[str, Any] = {
        "schema_version": 2,
        "id": machine_id,
        "evidence": "measured",
        "gpu": gpu,
        "vram_mib": vram,
        "cpu": _model_name(cpuinfo),
        "ram_mib": _mem_mib(meminfo),
        "os": os_name,
        "driver": driver,
        "cuda": cuda_match.group(1) if cuda_match else None,
        "llama_cpp_build": _llama_build(llama_version),
        "unknown_reasons": {},
    }
    for field in ("gpu", "vram_mib", "cpu", "ram_mib", "os", "driver", "cuda", "llama_cpp_build"):
        if record[field] is None:
            record["unknown_reasons"][field] = "probe did not report this value"
    return record


def _run(command: list[str]) -> str:
    completed = subprocess.run(command, text=True, capture_output=True, timeout=30, check=False)
    if completed.returncode != 0:
        return ""
    return completed.stdout or completed.stderr


def probe(args: argparse.Namespace) -> dict[str, Any]:
    nvidia_csv = _run([
        args.nvidia_smi,
        "--query-gpu=name,memory.total,driver_version",
        "--format=csv,noheader,nounits",
    ])
    nvidia_banner = _run([args.nvidia_smi])
    cpuinfo = Path("/proc/cpuinfo").read_text(errors="replace")
    meminfo = Path("/proc/meminfo").read_text(errors="replace")
    os_release = Path("/etc/os-release").read_text(errors="replace")
    llama_version = args.llama_build or _run([args.llama, "--version"])
    return machine_record(
        machine_id=args.id,
        nvidia_csv=nvidia_csv,
        nvidia_banner=nvidia_banner,
        cpuinfo=cpuinfo,
        meminfo=meminfo,
        os_release=os_release,
        llama_version=llama_version,
        os_label=args.os_label,
    )


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--id", required=True, help="Portable stable machine identifier")
    result.add_argument("--nvidia-smi", default="/usr/lib/wsl/lib/nvidia-smi")
    result.add_argument("--llama", default="llama")
    result.add_argument("--llama-build", help="Measured build string when the binary cannot report it")
    result.add_argument("--os-label", help="Portable host-layer label, for example 'Windows 11 host; WSL2'")
    result.add_argument("--output", type=Path)
    return result


def main() -> int:
    args = parser().parse_args()
    document = probe(args)
    text = json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(text)
    else:
        print(text, end="")
    return 0 if not document["unknown_reasons"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
