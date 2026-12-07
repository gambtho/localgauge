#!/usr/bin/env python3
"""Emit portable machine and paging facts without host or user identity."""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


_HOST_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_PORTABLE_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")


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


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        text = str(value).strip().rstrip(".,")
        if not text or text.lower() in {"n/a", "unknown"}:
            return None
        return int(float(text))
    except (TypeError, ValueError):
        return None


def _lscpu_value(text: str, key: str) -> str | None:
    match = re.search(rf"^{re.escape(key)}:\s+(.+?)\s*$", text, flags=re.MULTILINE)
    return match.group(1).strip() if match else None


def _nvidia_devices(csv: str) -> list[dict[str, Any]]:
    devices = []
    for line in csv.splitlines():
        if not line.strip():
            continue
        columns = [column.strip() for column in line.split(",")]
        columns += [""] * (9 - len(columns))
        slot = re.sub(r"^00000000:", "", columns[8]) or None
        devices.append({
            "backend": "cuda",
            "name": columns[0] or None,
            "vram_mib": _int(columns[1]),
            "driver": columns[2] or None,
            "clocks_mhz": {
                "graphics": _int(columns[3]),
                "memory": _int(columns[4]),
            } if _int(columns[3]) is not None or _int(columns[4]) is not None else None,
            "power_limit_w": _int(columns[5]),
            "pcie": {
                "generation": _int(columns[6]),
                "width": _int(columns[7]),
                "slot": slot,
            } if any((columns[6], columns[7], slot)) else None,
            "topology": {"source": "nvidia-smi pci.bus_id"} if slot else None,
        })
    return devices


def _nested_card_values(value: Any) -> tuple[str | None, Any | None]:
    if isinstance(value, dict):
        text = value.get("Card series") or value.get("name") or value.get("product_name")
        return (str(text) if text is not None else None), value
    return None, None


def parse_rocm_json(text: str) -> list[dict[str, Any]]:
    """Normalize common rocm-smi/amd-smi JSON card shapes."""
    try:
        document = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(document, dict):
        return []
    cards = []
    for key, candidate in document.items():
        if not isinstance(candidate, dict):
            continue
        name, raw = _nested_card_values(candidate)
        if raw is None:
            continue
        flattened = {str(k).lower(): v for k, v in raw.items()}
        driver = next((v for k, v in flattened.items() if "driver" in k and "version" in k), None)
        memory_bytes = next((
            v for k, v in flattened.items()
            if "total" in k and "used" not in k and "vram" in k and any(unit in k for unit in ("byte", "memory"))
        ), None)
        if memory_bytes is None:
            memory_bytes = next((v for k, v in flattened.items() if "memory" in k and "total" in k and "used" not in k), None)
        memory_value = _int(memory_bytes)
        if memory_value is not None and memory_value > 10_000_000:
            memory_value //= 1024 * 1024
        power = next((v for k, v in flattened.items() if "power" in k and any(x in k for x in ("average", "limit", "current"))), None)
        slot = str(next((v for k, v in flattened.items() if "bus" in k or "bdf" in k), "") or "")
        slot = re.sub(r"^0{4}:", "", slot) or None
        cards.append({
            "backend": "rocm",
            "name": name or f"ROCm card {len(cards) + 1}",
            "vram_mib": memory_value,
            "driver": str(driver) if driver is not None else None,
            "clocks_mhz": None,
            "power_limit_w": _int(power),
            "pcie": {"generation": None, "width": None, "slot": slot} if slot else None,
            "topology": {"source": key} if slot else None,
        })
    return cards


def _vulkan_devices(text: str) -> list[dict[str, Any]]:
    devices = []
    pattern = re.compile(
        r"GPU\d+:\s*(?P<name>.+?)\s*\(type:\s*[^)]+\)",
        flags=re.IGNORECASE,
    )
    names = [match.group("name").strip() for match in pattern.finditer(text)]
    if not names:
        names = [line.split("=", 1)[1].strip() for line in text.splitlines() if line.strip().startswith("deviceName")]
    for name in names:
        devices.append({
            "backend": "vulkan",
            "name": name,
            "vram_mib": None,
            "driver": None,
            "clocks_mhz": None,
            "power_limit_w": None,
            "pcie": None,
            "topology": {"source": "vulkaninfo --summary"},
        })
    return devices


def _numa_record(lscpu: str, numa: str) -> dict[str, Any]:
    text_nodes = _int(_lscpu_value(lscpu, "NUMA node(s)"))
    match = re.search(r"available:\s*(\d+)\s+nodes?", numa, flags=re.IGNORECASE)
    nodes = int(match.group(1)) if match else text_nodes
    return {
        "nodes": nodes,
        "method": "lscpu/numactl",
        "reason": None if nodes is not None else "NUMA topology was not reported",
    }


def measure_memory_bandwidth(*, buffer_mib: int = 32, repetitions: int = 3) -> dict[str, Any]:
    """Measure a warmed sequential process-local copy, not system STREAM bandwidth."""
    if buffer_mib < 1 or repetitions < 1:
        raise ValueError("memory bandwidth inputs must be positive")
    byte_count = buffer_mib * 1024 * 1024
    source = bytearray(os.urandom(byte_count))
    target = bytearray(byte_count)
    memoryview(target)[:] = memoryview(source)
    rates = []
    for _ in range(repetitions):
        started = time.perf_counter_ns()
        memoryview(target)[:] = memoryview(source)
        elapsed = time.perf_counter_ns() - started
        if elapsed <= 0:
            raise ValueError("memory bandwidth timer did not advance")
        rates.append(byte_count * 1_000_000_000 / elapsed)
    rates.sort()
    middle = len(rates) // 2
    median = rates[middle] if len(rates) % 2 else (rates[middle - 1] + rates[middle]) / 2
    return {
        "bytes_per_second": int(median),
        "buffer_bytes": byte_count,
        "repetitions": repetitions,
        "method": "warmed sequential memory-to-memory copy through Python memoryview",
        "limits": (
            "process-local copy only; can be affected by interpreter, allocator, NUMA, "
            "CPU power state and kernel cache pressure; not NUMA-wide STREAM bandwidth"
        ),
    }


def parse_vm_stat(text: str, swap_text: str = "") -> dict[str, Any]:
    """Parse macOS vm_stat counters and sysctl vm.swapusage."""
    page_match = re.search(r"page size of (\d+) bytes", text)
    page_size = int(page_match.group(1)) if page_match else None

    def counter(name: str) -> int | None:
        match = re.search(rf"^{re.escape(name)}:\s*([0-9]+)\.?$", text, flags=re.MULTILINE)
        return int(match.group(1)) if match else None

    swap_used_match = re.search(r"used\s*=\s*([0-9.]+)([KMGTP]?)", swap_text, flags=re.IGNORECASE)
    swap_total_match = re.search(r"total\s*=\s*([0-9.]+)([KMGTP]?)", swap_text, flags=re.IGNORECASE)
    units = {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4, "P": 1024 ** 5}
    result = {
        "page_size_bytes": page_size,
        "pageins": counter("Pageins"),
        "pageouts": counter("Pageouts"),
        "swap_used_bytes": (
            int(float(swap_used_match.group(1)) * units[swap_used_match.group(2).upper()])
            if swap_used_match else None
        ),
        "swap_total_bytes": (
            int(float(swap_total_match.group(1)) * units[swap_total_match.group(2).upper()])
            if swap_total_match else None
        ),
    }
    result["reason"] = None if result["pageins"] is not None and result["pageouts"] is not None else "macOS paging counters unavailable"
    return result


def parse_linux_major_faults(text: str) -> int | None:
    """Parse one whitespace-trimmed process major-fault counter."""
    match = re.fullmatch(r"\s*([0-9]+)\s*", text)
    return int(match.group(1)) if match else None


def paging_delta(start: dict[str, Any], end: dict[str, Any]) -> dict[str, Any]:
    """Subtract two same-host paging snapshots, retaining unknown reasons."""
    result: dict[str, Any] = {"start": dict(start), "end": dict(end)}
    for name in ("pageins", "pageouts", "major_faults", "swap_used_bytes"):
        before, after = start.get(name), end.get(name)
        key = f"{name}_delta"
        result[key] = after - before if isinstance(before, int) and isinstance(after, int) else None
    result["reason"] = None if any(value is not None for key, value in result.items() if key.endswith("_delta")) else "paging deltas unavailable"
    return result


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
    lscpu: str = "",
    numa: str = "",
    virtualization: str | None = None,
    disk_free_bytes: int | None = None,
    memory_bandwidth: dict[str, Any] | None = None,
    rocm_json: str = "",
    vulkan_summary: str = "",
) -> dict[str, Any]:
    """Build a portable record from raw local probe output."""
    if not _PORTABLE_ID.fullmatch(machine_id):
        raise ValueError("machine id must be a portable lowercase identifier")
    devices = _nvidia_devices(nvidia_csv)
    devices.extend(parse_rocm_json(rocm_json))
    devices.extend(_vulkan_devices(vulkan_summary))
    primary = devices[0] if devices else {}
    cuda_match = re.search(r"CUDA Version:\s*([0-9.]+)", nvidia_banner)
    os_name = _os_name(os_release)
    if os_name and os_label:
        os_name = f"{os_name} ({os_label})"
    architecture = _lscpu_value(lscpu, "Architecture") or None
    physical = _int(_lscpu_value(lscpu, "Core(s) per socket"))
    sockets = _int(_lscpu_value(lscpu, "Socket(s)"))
    cores = physical * sockets if physical is not None and sockets is not None else physical
    threads = _int(_lscpu_value(lscpu, "CPU(s)"))
    numa_record = _numa_record(lscpu, numa)
    virtualization_label = virtualization.strip() or None if isinstance(virtualization, str) else virtualization
    record: dict[str, Any] = {
        "schema_version": 2,
        "id": machine_id,
        "evidence": "measured",
        "gpu": primary.get("name"),
        "vram_mib": primary.get("vram_mib"),
        "cpu": _model_name(cpuinfo),
        "cpu_cores": cores,
        "cpu_threads": threads,
        "architecture": architecture,
        "ram_mib": _mem_mib(meminfo),
        "memory_bandwidth": memory_bandwidth,
        "disk_free_bytes": disk_free_bytes,
        "os": os_name,
        "driver": primary.get("driver"),
        "cuda": cuda_match.group(1) if cuda_match else None,
        "llama_cpp_build": _llama_build(llama_version),
        "gpu_devices": devices,
        "numa": numa_record,
        "virtualization": {"type": virtualization_label, "container": None},
        "paging": {"pageins": None, "pageouts": None, "major_faults": None, "swap_used_bytes": None, "reason": "no live server process supplied to the static host probe"},
        "backends": {
            "cuda": {
                "available": bool(devices and cuda_match),
                "version": cuda_match.group(1) if cuda_match else None,
                "reason": None if cuda_match else "CUDA version was not reported",
            },
            "rocm": {
                "available": any(item["backend"] == "rocm" for item in devices),
                "version": next((item.get("driver") for item in devices if item["backend"] == "rocm"), None),
                "reason": None if parse_rocm_json(rocm_json) else "ROCm tools did not report a device",
            },
            "vulkan": {
                "available": bool(_vulkan_devices(vulkan_summary)),
                "version": None,
                "reason": None if _vulkan_devices(vulkan_summary) else "vulkaninfo did not report a device",
            },
            "metal": {"available": False, "version": None, "reason": "not macOS"},
            "mlx": {"available": False, "version": None, "reason": "not probed by the host manifest"},
        },
        "unknown_reasons": {},
    }
    fields = (
        "gpu", "vram_mib", "cpu", "cpu_cores", "cpu_threads", "architecture", "ram_mib",
        "memory_bandwidth", "disk_free_bytes", "os", "driver", "cuda", "llama_cpp_build",
    )
    for field in fields:
        if record[field] is None:
            record["unknown_reasons"][field] = "probe did not report this value"
    if not devices:
        record["unknown_reasons"]["gpu_devices"] = "no supported GPU backend reported a device"
    if numa_record["nodes"] is None:
        record["unknown_reasons"]["numa.nodes"] = numa_record["reason"]
    return record


def _bytes_from_size(value: str) -> int | None:
    match = re.match(r"([0-9]+(?:\.[0-9]+)?)\s*([GT])B", value.strip(), flags=re.IGNORECASE)
    if not match:
        return None
    scale = {"G": 1024 ** 3, "T": 1024 ** 4}[match.group(2).upper()]
    return int(float(match.group(1)) * scale)


def apple_machine_record(
    *,
    machine_id: str,
    hardware_json: str,
    display_json: str,
    sw_vers: str,
    sysctl: str,
    llama_version: str,
    disk_free_bytes: int | None = None,
    virtualization: str | None = None,
    memory_bandwidth: dict[str, Any] | None = None,
    vm_stat: str = "",
    swap_usage: str = "",
) -> dict[str, Any]:
    """Normalize macOS hardware commands without names or network identities."""
    try:
        hardware_document = json.loads(hardware_json)
        hardware_items = hardware_document.get("SPHardwareDataType") or []
        hardware = hardware_items[0] if hardware_items and isinstance(hardware_items[0], dict) else {}
    except (json.JSONDecodeError, TypeError):
        hardware = {}
    try:
        display_document = json.loads(display_json)
        display_items = display_document.get("SPDisplaysDataType") or []
        display = display_items[0] if display_items and isinstance(display_items[0], dict) else {}
    except (json.JSONDecodeError, TypeError):
        display = {}
    sysctl_lines = [line.strip() for line in sysctl.splitlines() if line.strip()]
    architecture = sysctl_lines[0] if sysctl_lines else platform.machine() or None
    threads = _int(sysctl_lines[1]) if len(sysctl_lines) > 1 else None
    cores = _int(sysctl_lines[2]) if len(sysctl_lines) > 2 else threads
    ram_bytes = _int(sysctl_lines[3]) if len(sysctl_lines) > 3 else None
    if ram_bytes is None:
        parsed = _bytes_from_size(str(hardware.get("physical_memory") or ""))
        ram_bytes = parsed
    os_version = re.search(r"^ProductVersion:\s*(.+)$", sw_vers, flags=re.MULTILINE)
    gpu_name = str(display.get("sppci_model") or hardware.get("chip_type") or "Apple GPU")
    gpu = {
        "backend": "metal",
        "name": gpu_name,
        "vram_mib": None,
        "driver": None,
        "clocks_mhz": None,
        "power_limit_w": None,
        "pcie": None,
        "topology": {"source": "system_profiler SPDisplaysDataType"},
    }
    paging = parse_vm_stat(vm_stat, swap_usage)
    unknown: dict[str, str] = {
        "gpu_devices.vram_mib": "unified memory is not a dedicated GPU allocation on this host",
        "memory_bandwidth": "a portable dependency-free bandwidth probe was not measured",
    }
    if memory_bandwidth is not None:
        unknown.pop("memory_bandwidth", None)
    for key, value in (("cpu", hardware.get("chip_type")), ("ram_mib", ram_bytes), ("os", os_version), ("llama_cpp_build", llama_version)):
        if value is None or value == "":
            unknown[key] = "probe did not report this value"
    return {
        "schema_version": 2,
        "id": machine_id,
        "evidence": "measured",
        "gpu": gpu_name,
        "vram_mib": None,
        "cpu": str(hardware.get("chip_type") or "" ) or None,
        "cpu_cores": cores,
        "cpu_threads": threads,
        "architecture": architecture,
        "ram_mib": ram_bytes // 1024 // 1024 if ram_bytes is not None else None,
        "memory_bandwidth": memory_bandwidth,
        "disk_free_bytes": disk_free_bytes,
        "os": f"macOS {os_version.group(1).strip()}" if os_version else None,
        "driver": None,
        "cuda": None,
        "llama_cpp_build": _llama_build(llama_version),
        "gpu_devices": [gpu],
        "numa": {"nodes": 1, "method": "macOS unified memory", "reason": "NUMA is not exposed by the supported probe"},
        "virtualization": {"type": virtualization, "container": None},
        "paging": paging,
        "backends": {
            "cuda": {"available": False, "version": None, "reason": "not macOS Apple Silicon"},
            "rocm": {"available": False, "version": None, "reason": "not reported on Apple Silicon"},
            "vulkan": {"available": False, "version": None, "reason": "not reported on Apple Silicon"},
            "metal": {"available": True, "version": None, "reason": None},
            "mlx": {"available": None, "version": None, "reason": "runtime presence must be probed by the bootstrap step"},
        },
        "unknown_reasons": unknown,
    }


def _run(command: list[str], *, timeout: int = 30) -> str:
    try:
        completed = subprocess.run(command, text=True, input=None, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return completed.stdout if completed.returncode == 0 else ""


def _virtualization() -> str | None:
    release = platform.release().lower()
    if "microsoft" in release:
        return "wsl2"
    if Path("/.dockerenv").exists():
        return "container"
    value = _run(["systemd-detect-virt"]).strip()
    return value if value and value != "none" else "none"


def _local_probe(args: argparse.Namespace) -> dict[str, Any]:
    bandwidth = measure_memory_bandwidth(buffer_mib=args.memory_buffer_mib, repetitions=args.memory_repetitions)
    disk_path = args.disk_path or "/"
    disk_free = shutil.disk_usage(disk_path).free
    llama_version = args.llama_build or _run([args.llama, "--version"])
    if platform.system() == "Darwin":
        return apple_machine_record(
            machine_id=args.id,
            hardware_json=_run(["system_profiler", "SPHardwareDataType", "-json"]),
            display_json=_run(["system_profiler", "SPDisplaysDataType", "-json"]),
            sw_vers=_run(["sw_vers"]),
            sysctl="\n".join([
                _run(["uname", "-m"]),
                _run(["sysctl", "-n", "hw.logicalcpu"]),
                _run(["sysctl", "-n", "hw.physicalcpu"]),
                _run(["sysctl", "-n", "hw.memsize"]),
            ]),
            llama_version=llama_version,
            disk_free_bytes=disk_free,
            virtualization=_virtualization(),
            memory_bandwidth=bandwidth,
            vm_stat=_run(["vm_stat"]),
            swap_usage=_run(["sysctl", "vm.swapusage"]),
        )
    nvidia_smi = args.nvidia_smi
    if not Path(nvidia_smi).exists():
        nvidia_smi = shutil.which("nvidia-smi") or nvidia_smi
    rocm_tool = shutil.which("rocm-smi") or shutil.which("amd-smi")
    rocm_json = _run([rocm_tool, "--showallinfo", "--json"]) if rocm_tool else ""
    return machine_record(
        machine_id=args.id,
        nvidia_csv=_run([nvidia_smi, "--query-gpu=name,memory.total,driver_version,clocks.max.graphics,clocks.max.memory,power.limit,pcie.link.gen.current,pcie.link.width.current,pci.bus_id", "--format=csv,noheader,nounits"]),
        nvidia_banner=_run([nvidia_smi]),
        cpuinfo=Path("/proc/cpuinfo").read_text(errors="replace"),
        meminfo=Path("/proc/meminfo").read_text(errors="replace"),
        os_release=Path("/etc/os-release").read_text(errors="replace"),
        llama_version=llama_version,
        os_label=args.os_label,
        lscpu=_run(["lscpu"]),
        numa=_run(["numactl", "--hardware"]),
        virtualization=_virtualization(),
        disk_free_bytes=disk_free,
        memory_bandwidth=bandwidth,
        rocm_json=rocm_json,
        vulkan_summary=_run(["vulkaninfo", "--summary"], timeout=45),
    )


def build_ssh_argv(
    host_ref: str,
    source: bytes,
    *,
    machine_id: str,
    llama_build: str | None = None,
) -> tuple[list[str], bytes]:
    """Stream the self-contained probe over SSH without shell-interpolating identity."""
    if not isinstance(host_ref, str) or not _HOST_REF.fullmatch(host_ref) or host_ref.startswith("-"):
        raise ValueError("SSH host ref must be one opaque alias")
    if not _PORTABLE_ID.fullmatch(machine_id):
        raise ValueError("machine id must be portable")
    remote_argv = ["python3", "-", "--id", machine_id]
    if llama_build is not None:
        remote_argv.extend(("--llama-build", llama_build))
    command = shlex.join(remote_argv)
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host_ref, command]
    return argv, source


def _remote_probe(args: argparse.Namespace) -> dict[str, Any]:
    source_path = Path(__file__)
    if not source_path.is_file():
        raise RuntimeError("SSH probe requires a file-backed self-contained script")
    argv, source = build_ssh_argv(
        args.ssh_host_ref,
        source_path.read_bytes(),
        machine_id=args.id,
        llama_build=args.llama_build,
    )
    completed = subprocess.run(argv, input=source, capture_output=True, timeout=120, check=False)
    try:
        document = json.loads(completed.stdout.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        if completed.returncode != 0:
            detail = completed.stderr.decode("utf-8", errors="replace").strip().splitlines()
            raise RuntimeError(f"remote probe failed: {' '.join(detail[-1:]) or 'ssh exited nonzero'}") from error
        raise RuntimeError("remote probe returned invalid JSON") from error
    if not isinstance(document, dict) or document.get("schema_version") != 2:
        raise RuntimeError("remote probe returned an invalid manifest")
    if completed.returncode not in {0, 1}:
        raise RuntimeError("remote probe failed after returning a manifest")
    return document


def probe(args: argparse.Namespace) -> dict[str, Any]:
    return _remote_probe(args) if args.ssh_host_ref else _local_probe(args)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--id", required=True, help="Portable stable machine identifier")
    result.add_argument("--nvidia-smi", default="/usr/lib/wsl/lib/nvidia-smi")
    result.add_argument("--llama", default="llama-server")
    result.add_argument("--llama-build", help="Measured build string when the binary cannot report it")
    result.add_argument("--os-label", help="Portable host-layer label, for example 'Windows 11 host; WSL2'")
    result.add_argument("--disk-path", help="Filesystem path whose free bytes represent host capacity")
    result.add_argument("--memory-buffer-mib", type=int, default=32)
    result.add_argument("--memory-repetitions", type=int, default=3)
    result.add_argument("--ssh-host-ref", help="Opaque SSH alias for running the self-contained probe remotely")
    result.add_argument("--output", type=Path)
    return result


def main() -> int:
    args = parser().parse_args()
    try:
        document = probe(args)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"machine probe stopped: {error}", file=sys.stderr)
        return 2
    text = json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text)
    else:
        print(text, end="")
    return 0 if not document.get("unknown_reasons") else 1


if __name__ == "__main__":
    raise SystemExit(main())
