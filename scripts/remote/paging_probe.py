#!/usr/bin/env python3
"""Capture portable per-process paging, compression, footprint and disk-I/O facts."""

from __future__ import annotations

import argparse
import ctypes
import json
import platform
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _run(command: list[str], timeout: int = 30) -> str:
    try:
        completed = subprocess.run(command, text=True, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return completed.stdout if completed.returncode == 0 else completed.stdout or completed.stderr


def _integer_counter(text: str, name: str) -> int | None:
    match = re.search(rf"^{re.escape(name)}:\s*([0-9]+)\.?$", text, flags=re.MULTILINE)
    return int(match.group(1)) if match else None


def _bytes(value: str) -> int | None:
    match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(B|KB|K|MB|M|GB|G|TB|T)", value, flags=re.IGNORECASE)
    if not match:
        return None
    unit = match.group(2).upper()
    scale = {"B": 1, "K": 1024, "KB": 1024, "M": 1024 ** 2, "MB": 1024 ** 2,
             "G": 1024 ** 3, "GB": 1024 ** 3, "T": 1024 ** 4, "TB": 1024 ** 4}[unit]
    return int(float(match.group(1)) * scale)


def _swap_bytes(text: str, field: str) -> int | None:
    match = re.search(rf"{field}\s*=\s*([0-9.]+)([KMGTP]?)", text, flags=re.IGNORECASE)
    if not match:
        return None
    return _bytes(match.group(1) + (match.group(2) or "B"))


def _iostat_mb_per_second(text: str) -> float | None:
    values = [line.split() for line in text.splitlines() if re.fullmatch(r"\s*[0-9.]+(?:\s+[0-9.]+)+\s*", line)]
    if not values:
        return None
    last = values[-1]
    # macOS iostat emits repeating KB/t, tps, MB/s triples; the first line may have
    # any number of disks. Sum the third column of every triple.
    total = 0.0
    for index in range(2, len(last), 3):
        try:
            total += float(last[index])
        except ValueError:
            return None
    return total


def nvidia_smi_path() -> str | None:
    """Resolve PATH or the standard WSL NVIDIA control-plane binary."""
    discovered = shutil.which("nvidia-smi")
    if discovered:
        return discovered
    wsl = Path("/usr/lib/wsl/lib/nvidia-smi")
    return str(wsl) if wsl.exists() else None


def parse_mac_snapshot(
    *,
    vm_stat: str,
    swap: str,
    pressure: str,
    footprint: str,
    iostat: str,
    ps: str,
    ioreg: str = "",
    captured_at: str | None = None,
    rusage: dict[str, int] | None = None,
) -> dict[str, Any]:
    page_match = re.search(r"page size of (\d+) bytes", vm_stat)
    pressure_match = re.search(r"kern\.memorystatus_vm_pressure_level:\s*(\d+)", pressure)
    pressure_value = int(pressure_match.group(1)) if pressure_match else None
    pressure_name = {1: "normal", 2: "warn", 4: "critical"}.get(pressure_value, "unknown")
    footprint_match = re.search(r"phys_footprint:\s*([^\n]+)", footprint)
    peak_match = re.search(r"phys_footprint_peak:\s*([^\n]+)", footprint)
    ps_fields = ps.split()
    rss_kib = int(ps_fields[0]) if ps_fields and ps_fields[0].isdigit() else None
    metal_allocated = re.search(r'"Alloc system memory"\s*=\s*([0-9]+)', ioreg)
    metal_in_use = sum(map(int, re.findall(r'"In use system memory(?: \(driver\))?"\s*=\s*([0-9]+)', ioreg)))
    snapshot = {
        "platform": "mac",
        "captured_at": captured_at or datetime.now(timezone.utc).isoformat(),
        "page_size_bytes": int(page_match.group(1)) if page_match else None,
        "pageins": _integer_counter(vm_stat, "Pageins"),
        "pageouts": _integer_counter(vm_stat, "Pageouts"),
        "compressor_pages": _integer_counter(vm_stat, "Pages occupied by compressor"),
        "wired_pages": _integer_counter(vm_stat, "Pages wired down"),
        "metal_allocated_system_memory_bytes": int(metal_allocated.group(1)) if metal_allocated else None,
        "metal_in_use_system_memory_bytes": metal_in_use or None,
        "swap_total_bytes": _swap_bytes(swap, "total"),
        "swap_used_bytes": _swap_bytes(swap, "used"),
        "pressure_level": pressure_name,
        "pressure_value": pressure_value,
        "process_physical_footprint_bytes": _bytes(footprint_match.group(1)) if footprint_match else None,
        "process_physical_footprint_peak_bytes": _bytes(peak_match.group(1)) if peak_match else None,
        "process_rss_bytes": rss_kib * 1024 if rss_kib is not None else None,
        "iostat_mb_per_second": _iostat_mb_per_second(iostat),
        "process_pageins": rusage.get("pageins") if isinstance(rusage, dict) else None,
        "process_disk_read_bytes": rusage.get("disk_read_bytes") if isinstance(rusage, dict) else None,
    }
    missing = [key for key in (
        "pageins", "pageouts", "compressor_pages", "wired_pages", "pressure_value",
        "iostat_mb_per_second", "metal_allocated_system_memory_bytes",
        "metal_in_use_system_memory_bytes",
    ) if snapshot.get(key) is None]
    snapshot["unknown_reasons"] = {key: "host command did not report this value" for key in missing}
    return snapshot


class _RusageInfoV2(ctypes.Structure):
    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(name, ctypes.c_uint64) for name in (
        "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups", "pageins",
        "wired_size", "resident_size", "phys_footprint", "proc_start_abstime",
        "proc_exit_abstime", "child_user_time", "child_system_time",
        "child_pkg_idle_wkups", "child_interrupt_wkups", "child_pageins",
        "child_elapsed_abstime", "diskio_bytesread", "diskio_byteswritten",
    )]


def mac_process_rusage(pid: int) -> dict[str, int] | None:
    """Read one process's own page-ins and disk reads with proc_pid_rusage (RUSAGE_INFO_V2)."""
    if pid <= 0:
        return None
    try:
        library = ctypes.CDLL("/usr/lib/libproc.dylib")
    except OSError:
        return None
    info = _RusageInfoV2()
    if library.proc_pid_rusage(int(pid), 2, ctypes.byref(info)) != 0:
        return None
    return {"pageins": int(info.pageins), "disk_read_bytes": int(info.diskio_bytesread)}


def parse_rocm_vram_free(text: str) -> int | None:
    """Return the minimum total-minus-used VRAM margin across ROCm cards."""
    try:
        document = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None
    margins = []
    for card in document.values() if isinstance(document, dict) else ():
        if not isinstance(card, dict):
            continue
        fields = {str(key).lower(): value for key, value in card.items()}
        total = next((v for k, v in fields.items() if "vram" in k and "total" in k and "used" not in k), None)
        used = next((v for k, v in fields.items() if "vram" in k and "used" in k), 0)
        try:
            if int(total) >= int(used):
                margins.append((int(total) - int(used)) // (1024 * 1024))
        except (TypeError, ValueError):
            continue
    return min(margins) if margins else None


def parse_ps_snapshot(text: str) -> dict[str, Any]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    first = lines[0].split() if lines else []
    major = int(first[0]) if len(first) >= 1 and first[0].isdigit() else None
    rss = int(first[1]) if len(first) >= 2 and first[1].isdigit() else None
    io_values: dict[str, int] = {}
    for line in lines:
        match = re.fullmatch(r"(read_bytes|write_bytes):\s*(\d+)", line)
        if match:
            io_values[match.group(1)] = int(match.group(2))
    return {
        "platform": "linux",
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "major_faults": major,
        "process_rss_bytes": rss * 1024 if rss is not None else None,
        "read_bytes": io_values.get("read_bytes"),
        "write_bytes": io_values.get("write_bytes"),
    }


def phase_delta(start: dict[str, Any], end: dict[str, Any], *, duration_seconds: float, platform: str) -> dict[str, Any]:
    """Describe one initial-load or sustained-request paging window."""
    if duration_seconds <= 0:
        raise ValueError("phase duration must be positive")
    result: dict[str, Any] = {
        "platform": platform,
        "duration_seconds": duration_seconds,
        "start": start,
        "end": end,
    }
    fields = (
        "pageins", "pageouts", "compressor_pages", "wired_pages", "swap_used_bytes",
        "major_faults", "read_bytes", "process_physical_footprint_bytes",
        "metal_allocated_system_memory_bytes", "metal_in_use_system_memory_bytes",
        "process_pageins", "process_disk_read_bytes",
    )
    for field in fields:
        before, after = start.get(field), end.get(field)
        result[f"{field}_delta"] = after - before if isinstance(before, int) and isinstance(after, int) else None
    if platform == "mac":
        pageins = result["pageins_delta"]
        page_size = end.get("page_size_bytes")
        result["pageins_bytes_per_second"] = pageins * page_size / duration_seconds if isinstance(pageins, int) and isinstance(page_size, int) else None
        result["end_iostat_mb_per_second"] = end.get("iostat_mb_per_second")
        result["pressure_level"] = end.get("pressure_level")
        result["process_footprint_bytes_delta"] = result.pop("process_physical_footprint_bytes_delta")
    else:
        read = result["read_bytes_delta"]
        result["read_bytes_per_second"] = read / duration_seconds if isinstance(read, int) else None
    return result


def snapshot(pid: int, *, operating_system: str | None = None) -> dict[str, Any]:
    if pid < 0:
        raise ValueError("server pid cannot be negative")
    system = operating_system or platform.system().lower()
    if system in {"darwin", "mac", "macos"}:
        vm_stat = _run(["vm_stat"])
        captured_at = datetime.now(timezone.utc).isoformat()
        return parse_mac_snapshot(
            vm_stat=vm_stat,
            swap=_run(["sysctl", "vm.swapusage"]),
            pressure=_run(["sysctl", "kern.memorystatus_vm_pressure_level"]),
            footprint=_run(["footprint", "-p", str(pid)], timeout=45) if pid else "",
            iostat=_run(["iostat", "-d", "-w", "1", "-c", "2"], timeout=10),
            ps=_run(["ps", "-o", "rss=", "-p", str(pid)]) if pid else "",
            ioreg=_run(["ioreg", "-r", "-c", "IOAccelerator", "-d", "1"], timeout=45),
            captured_at=captured_at,
            rusage=mac_process_rusage(pid) if pid else None,
        )
    if not pid:
        return {"platform": "linux", "captured_at": datetime.now(timezone.utc).isoformat(), "major_faults": None, "process_rss_bytes": None, "read_bytes": None, "write_bytes": None}
    process = Path(f"/proc/{pid}")
    io_text = (process / "io").read_text(errors="replace") if process.is_dir() else ""
    document = parse_ps_snapshot(_run(["ps", "-o", "maj_flt=", "-o", "rss=", "-p", str(pid)]) + "\n" + io_text)
    document["process_id"] = pid
    nvidia = nvidia_smi_path()
    gpu_free = _run([nvidia, "--query-gpu=memory.free", "--format=csv,noheader,nounits"]) if nvidia else ""
    values = [int(value.strip()) for value in gpu_free.splitlines() if value.strip().isdigit()]
    rocm = parse_rocm_vram_free(_run(["rocm-smi", "--showmeminfo", "vram", "--json"], timeout=45))
    document["vram_free_mib"] = min(values) if values else rocm
    return document


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--pid", type=int, required=True)
    result.add_argument("--platform")
    return result


def main() -> int:
    args = parser().parse_args()
    try:
        document = snapshot(args.pid, operating_system=args.platform)
    except (OSError, ValueError) as error:
        print(f"paging probe stopped: {error}", file=sys.stderr)
        return 2
    print(json.dumps(document, indent=2, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
